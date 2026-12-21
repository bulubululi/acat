"""对话命令与运行状态辅助：/lessons、/skills、引用展示、变更日志与 lesson 跟踪。

从 cli.py 拆出，cli.py 重新导出这里的全部名字以保持既有导入路径。
"""
from __future__ import annotations

import os
import time

from .llm import REMINDER_MARK, _reset_context_stats
from .memory import append_lesson
from .profile import entries as profile_entries
from .prompts import system_content, turn_context
from .session import _list_auto_sessions, _list_sessions
from .skills import activate_skills_from_messages, reset_active_skills
from .skills._sources import cited_sources, find_source
from .tools import reset_conversation_state

def _show_sources(cfg, content, ui) -> None:
    """答案后显示引用来源；未按页面级规则引用时给出提示。"""
    cited, missing = cited_sources(cfg, content)
    if cited or missing:
        ui.references(cited, missing)
        if (getattr(cfg, "_turn_realtime_web", False)
                and len(cited) < 2):
            ui.warn("新闻/实时类查询建议至少核对两个独立来源；"
                    f"本次只引用了 {len(cited)} 个来源。")
        return
    turn_ids = getattr(cfg, "_turn_source_ids", None) or []
    if turn_ids:
        read_sources = []
        for sid in turn_ids:
            source = find_source(cfg, sid)
            if source is not None:
                read_sources.append(source)
        ui.warn("本次读取了网页来源，但答案没有使用 [S#] 引用。")
        if read_sources:
            ui.references(read_sources)
        return
    if getattr(cfg, "_turn_web_used", False):
        ui.warn("本次使用了联网工具，但没有 web_read 页面来源；"
                "搜索结果只是 R 线索，不能作为引用。")
    if getattr(cfg, "_turn_realtime_web", False):
        ui.warn("新闻/实时类查询建议至少核对两个独立来源；本次没有引用来源。")


_CORRECTION_MARKERS = (
    "不对", "改回", "别动", "重来", "太啰嗦", "我没让你", "谁让你",
    "不是让你", "说过了", "又错", "还是错", "回退", "撤销",
)


class _LessonTracker:
    """排障闭环 + 用户纠错两类高信噪比事件的 candidate 落盘。"""

    def __init__(self):
        self._fail_streak = {}   # (tool, target) -> 连续失败次数
        self._last_turn_had_tools = False

    def note_turn_start(self, had_tools: bool):
        self._last_turn_had_tools = had_tools

    def note_tool_result(self, name: str, fargs: dict, result: str):
        fargs = fargs or {}
        target = str(fargs.get("path") or fargs.get("command")
                     or fargs.get("pattern") or "")[:80]
        key = (name, target)
        failed = result.startswith(("错误", "工具执行失败"))
        if failed:
            self._fail_streak[key] = self._fail_streak.get(key, 0) + 1
        else:
            streak = self._fail_streak.pop(key, 0)
            if streak >= 2:
                self._save_candidate(
                    f"{name} 对 {target or '目标'} 连续失败 {streak} 次后才成功，"
                    f"先检查参数/路径再重试。",
                    trigger=[name])
            if target:
                # 清掉此前无目标(参数为空/失败)留下的同工具计数，避免陈旧残留
                self._fail_streak.pop((name, ""), None)

    def note_user_correction(self, text: str):
        if not self._last_turn_had_tools:
            return
        if not any(m in text for m in _CORRECTION_MARKERS):
            return
        self._save_candidate(
            f"用户纠错（上一轮有工具操作）: {text[:80]}",
            trigger=["user_correction"])

    def _save_candidate(self, rule: str, trigger):
        try:
            append_lesson(rule, scope="", trigger=trigger,
                          status="candidate")
        except (OSError, ValueError):
            pass

def _project_root_for(path, root):
    """改动文件所属的项目根（最近的 .git 或 memory.md 登记路径）。

    找不到项目根时返回 None——不退回启动根，避免在 ~/.Agent/skills 这类
    非项目目录里生成 CHANGELOG.md。
    """
    if not path:
        return None
    full = path if os.path.isabs(path) else os.path.join(root, path)
    full = os.path.realpath(os.path.expanduser(full))
    root_real = os.path.realpath(root)
    candidates = []
    parent = os.path.dirname(full)
    while True:
        if os.path.exists(os.path.join(parent, ".git")):
            candidates.append(parent)
            break
        up = os.path.dirname(parent)
        if up == parent:
            break
        parent = up
    try:
        from .memory import entries
        for entry in entries():
            parts = [p.strip() for p in entry.split(":")]
            if len(parts) < 2:
                continue
            project = os.path.realpath(os.path.expanduser(parts[1]))
            if full == project or full.startswith(project + os.sep):
                candidates.append(project)
    except Exception:
        pass
    inside = full == root_real or full.startswith(root_real + os.sep)
    if not candidates:
        return None
    project = max(candidates, key=len)
    if inside and root_real.startswith(project + os.sep):
        return root_real
    return project


def _append_changelog(cfg, files, summary) -> None:
    """任务结束时把本轮改动追加到各自项目的 CHANGELOG.md（草稿式，不提交）。

    只写项目根（最近的 .git 或 memory.md 登记的路径）；不属于任何项目的
    改动（如 ~/.Agent/skills 下的技能文件、/tmp 普通目录）不写 CHANGELOG。
    """
    if not files:
        return
    root = getattr(cfg, "root", None)
    if not root:
        return
    groups = {}
    for f in files:
        project = _project_root_for(f, root)
        if project:
            groups.setdefault(project, []).append(f)
    stamp = time.strftime("%Y-%m-%d %H:%M")
    for project, project_files in groups.items():
        path = os.path.join(project, "CHANGELOG.md")
        lines = [f"\n## {stamp}\n"]
        for f in project_files:
            lines.append(f"- {f}")
        if summary:
            lines.append(f"\n{summary}\n")
        try:
            header = ""
            if not os.path.exists(path):
                header = "# CHANGELOG\n"
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(header + "\n".join(lines) + "\n")
        except OSError:
            pass

CTRL_C_EXIT_WINDOW = 2.0


class _CtrlCTracker:
    """区分“一次取消”和“连按两次退出”。"""

    def __init__(self, window=CTRL_C_EXIT_WINDOW):
        self.window = window
        self._last = 0.0

    def reset(self):
        self._last = 0.0

    def should_exit(self):
        now = time.monotonic()
        if self._last and now - self._last <= self.window:
            self._last = 0.0
            return True
        self._last = now
        return False


def _show_profile(ui, cfg) -> None:
    """打印用户画像/项目约定文件的加载状态。"""
    for item in profile_entries(cfg):
        if not item["path"]:
            print(ui.paint(f"{item['label']}: 已禁用", ui.DIM))
        elif not item["exists"]:
            print(ui.paint(f"{item['label']}: {item['path']}（未创建）", ui.DIM))
        else:
            suffix = "，已截断" if item["truncated"] else ""
            print(ui.paint(
                f"{item['label']}: {item['path']}（{len(item['text'])} 字符"
                f"{suffix}）", ui.DIM))
    print(ui.paint("直接编辑这些文件；或用 /me <内容> 追加到用户画像。", ui.DIM))


def _handle_lessons(text: str, ui) -> None:
    """/lessons [list|promote <id>|discard <id>|decay] 处理踩坑经验。"""
    from .memory import list_lessons
    parts = text.split(None, 1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if not arg or arg in ("list", "all"):
        from .memory import load_lessons
        items = load_lessons()
        if not items:
            print(ui.paint("没有任何经验", ui.DIM))
            return
        groups = [("转正", "active", ui.GREEN),
                  ("待确认", "candidate", ui.YELLOW)]
        for title, key, color in groups:
            group = [it for it in items if it.get("status", "active") == key]
            if not group:
                continue
            print(ui.paint(f"{title}：", color))
            for item in group:
                rule = " ".join(item["rule"].split())
                if len(rule) > 60:
                    rule = rule[:60] + "..."
                hits = item.get("hits", 0)
                hits_cell = (ui.paint(f"×{hits}", ui.CYAN) if hits >= 10
                             else f"×{hits}" if hits > 0
                             else ui.paint("—", ui.DIM))
                print(f"  {item['id']}  {hits_cell}  {rule}")
        print()
        print(ui.paint("  /lessons <id> 查看详情 · promote <id> 转正 · discard <id> 删除 · skill <id> 生成技能草稿",
                       ui.DIM))
        return
    action, _, lesson_id = arg.partition(" ")
    lesson_id = lesson_id.strip()
    if action and not lesson_id and action not in ("promote", "discard", "skill"):
        from .memory import load_lessons
        for item in load_lessons():
            if item.get("id") == action:
                status = {"active": "已转正", "candidate": "待确认"}.get(
                              item.get("status", "active"), "未知")
                print(f"{item['id']}  [{status}]  命中 {item.get('hits', 0)} 次"
                      f"  更新 {item.get('updated_at', '')}")
                print(f"  {item['rule']}")
                if item.get("trigger"):
                    print(f"  触发: {item['trigger']}")
                return
        print(f"未找到 {action}")
        return
    if action == "promote" and lesson_id:
        from .memory import promote_lesson
        msg_map = {"promoted": "已转正", "duplicate": "与已有规则重复，已标记",
                   "skipped_secret": "含密钥，跳过", "not_found": "未找到",
                   "already_active": "已是 active"}
        ids = lesson_id.split()
        if len(ids) == 1:
            result = promote_lesson(ids[0])
            print(msg_map.get(result, result))
            return
        for lid in ids:
            print(f"{lid}: {msg_map.get(promote_lesson(lid), '未知结果')}")
        return
    if action == "discard" and lesson_id:
        from .memory import discard_lesson
        msg_map = {"deleted": "已删除", "not_found": "未找到"}
        ids = lesson_id.split()
        if len(ids) == 1:
            print(msg_map.get(discard_lesson(ids[0]), "未知结果"))
            return
        for lid in ids:
            print(f"{lid}: {msg_map.get(discard_lesson(lid), '未知结果')}")
        return
    if action == "decay":
        from .memory import decay_lessons
        print(f"删除了 {decay_lessons()} 条过期经验")
        return
    if action == "skill" and lesson_id:
        from .memory import make_skill_draft
        result = make_skill_draft(lesson_id)
        if result.startswith("/"):
            print(f"已生成草稿: {result}")
        else:
            print({"not_found": "未找到", "not_ready": "需已转正或命中>=3次",
                   "exists": "草稿已存在", "empty_rule": "规则为空"}.get(
                       result, result))
        return
    print(ui.paint("用法: /lessons [list|all|promote <id>|discard <id>|decay|skill <id>]",
                   ui.DIM))


def _handle_skills(text: str, ui) -> None:
    """/skills [list|delete <name>] 管理用户技能库。"""
    from .memory import delete_skill, list_skills
    parts = text.split(None, 1)
    arg = parts[1].strip() if len(parts) > 1 else ""
    if not arg or arg == "list":
        items = list_skills()
        if not items:
            print(ui.paint("技能库为空（对话里说“保存为技能”即可添加）", ui.DIM))
            return
        print(ui.paint("技能库（/skills delete <name> 删除）", ui.DIM))
        for _path, meta, _body in items:
            state = "" if meta.get("enabled", True) else "（已停用）"
            print(f"  {meta.get('name')}: "
                  f"{'、'.join(meta.get('trigger') or []) or '（无触发词）'}{state}")
        return
    action, _, name = arg.partition(" ")
    name = name.strip()
    if action == "delete" and name:
        print("已删除技能" if delete_skill(name) else f"未找到技能: {name}")
        return
    print(ui.paint("用法: /skills [list|delete <name>]", ui.DIM))


def _reset_runtime(cfg, reset_skills: bool = True) -> None:
    """清空一段对话的运行状态；开始/切换/加载会话时使用。"""
    _reset_context_stats(cfg)
    reset_conversation_state(cfg)
    if reset_skills and getattr(cfg, "auto_tools", False):
        reset_active_skills(cfg)
    # 全局底部状态栏的 token 行是界面侧缓存，换会话时一并清掉
    ui = getattr(cfg, "ui", None)
    if ui is not None and hasattr(ui, "usage_text"):
        ui.usage_text = ""


def _refresh_system(messages, cfg) -> None:
    """配置变化后只替换 system 消息，不重建整个会话。"""
    if not messages or messages[0].get("role") != "system":
        return
    content = system_content(cfg)
    if messages[0].get("content") != content:
        messages[0] = {"role": "system", "content": content}


def _append_turn_context(messages, cfg) -> None:
    """把当前时间、本轮召回的踩坑经验附在用户消息之后。

    这些内容每轮都会变；放进 system 会让后面整段历史的前缀缓存失效，
    因此用「系统提醒」消息承载，历史消息本身保持不变。
    """
    context = turn_context(cfg)
    if context:
        messages.append({"role": "user",
                         "content": REMINDER_MARK + "\n" + context})


def _autosave(cfg) -> None:
    """调用 run_chat 安装的自动保存回调（没有回调时为空操作）。"""
    callback = getattr(cfg, "_auto_save", None)
    if callable(callback):
        callback()


def _all_sessions():
    """自动会话在前、手动会话在后，供 /load 统一列出。"""
    entries = []
    for name, data, error in _list_auto_sessions():
        entries.append((name, data, error, True))
    for name, data, error in _list_sessions():
        entries.append((name, data, error, False))
    return entries


def _apply_loaded_session(cfg, ui, name, messages, data, is_auto):
    cfg.root = data.get("root") or cfg.root
    _reset_runtime(cfg)
    if getattr(cfg, "auto_tools", False):
        activate_skills_from_messages(cfg, messages)
    if messages:
        messages[0] = {"role": "system", "content": system_content(cfg)}
    else:
        messages = [{"role": "system", "content": system_content(cfg)}]
    label = "自动会话" if is_auto else "会话"
    print(ui.paint(f"已加载{label}: {name}（{len(messages)} 条消息，"
                   f"根目录 {cfg.root}）", ui.DIM))
    return messages
