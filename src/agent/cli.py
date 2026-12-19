"""命令行入口：参数解析、交互模式、单次任务与模型/工具调度。"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from .input import _auto_dir, _project_dir, _resolve_dir
from .llm import (
    DEFAULT_KEEP_TURNS,
    REMINDER_MARK,
    SUMMARY_MARK,
    _compact_history,
    _fit_max_tokens,
    _format_usage,
    _handoff_summary,
    _needs_compaction,
    _probe_context,
    _reset_context_stats,
    _retry_budget,
    _retry_delay,
    chat,
)
from .memory import append_lesson, recall_lessons, recall_skills
from .profile import append_global
from .profile import entries as profile_entries
from .prompts import DEFAULT_TEMP_ROOT, system_content, turn_context
from .session import (
    _auto_session_dir,
    _list_auto_sessions,
    _list_sessions,
    _load_session_any,
    _new_session_id,
    _prune_auto_sessions,
    _save_auto_session,
    _save_session,
    _session_dir,
    _session_path,
)
from .skills import (
    activate_skills,
    activate_skills_from_messages,
    reset_active_skills,
)
from .skills._sources import cited_sources, find_source, register_source
from .skills.vision import DEFAULT_VISION_MODEL, DEFAULT_VISION_URL
from .tools import (
    DEFAULT_CAP_KEEP,
    execute,
    is_error_result,
    reset_conversation_state,
    reset_tool_guard,
)
from . import machine
from .ui import Terminal, _input, _ui
from .version import VERSION

DEFAULT_URL = "http://192.168.31.221:8080/v1/chat/completions"
DEFAULT_SEARXNG_URL = "http://127.0.0.1:8888"
DEFAULT_MODEL = "qwen4-35b-a3b-abliterated-ud-iq4_xs"
DEFAULT_REASONING = "low"
DEFAULT_MAX_STEPS = 60
NARRATE_EVERY = 5  # 连续 N 步工具调用零播报, 注入一次系统提醒
DEFAULT_MAX_TOKENS = 8192
DEFAULT_MAX_TOKENS_CAP = 32768
DEFAULT_TIMEOUT = 600
DEFAULT_RETRIES = 2
DEFAULT_SHELL_TIMEOUT = 120
DEFAULT_SHELL_YIELD_MS = 10000
DEFAULT_READ_LINES = 200
DEFAULT_MAX_CHARS = 20000
DEFAULT_MAX_OUTPUT = 8000
DEFAULT_CONTEXT = 0
DEFAULT_COMPACT_RATIO = 0.7


def _models_path():
    return os.path.expanduser(os.environ.get("ACAT_MODELS")
                              or "~/.Agent/models.json")


def load_profiles():
    """读取 ~/.Agent/models.json; 文件不存在或损坏时返回空配置。"""
    path = _models_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"default": "", "profiles": {}}
    if not isinstance(data, dict):
        return {"default": "", "profiles": {}}
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        profiles = {}
    default = data.get("default") or ""
    return {"default": default, "profiles": profiles}


def resolve_profile(name):
    """按名字取 profile; 名字为空时用 default。返回 (profile, 错误信息)。"""
    cfg = load_profiles()
    profiles = cfg["profiles"]
    if not profiles:
        return None, f"没有配置 {os.path.relpath(_models_path())}"
    name = (name or cfg["default"] or "").strip()
    if not name:
        return None, "未指定 profile 且 models.json 没有 default"
    if name.isdigit():
        names = list(profiles)
        idx = int(name) - 1
        if 0 <= idx < len(names):
            name = names[idx]
    profile = profiles.get(name)
    if not isinstance(profile, dict):
        return None, f"models.json 里没有 profile: {name}"
    return profile, ""


def apply_profile(args, profile, keep_explicit=True):
    """把 profile 字段写入 args; 命令行/环境变量显式给出的值优先。

    keep_explicit=False 用于 /model 切换 profile，必须全量覆盖。
    """
    explicit = set()
    if keep_explicit:
        explicit = set(getattr(args, "_explicit", ()) or ())
        for env_name, field in (("AGENT_MODEL", "model"),
                                ("AGENT_URL", "url"),
                                ("AGENT_REASONING", "reasoning"),
                                ("AGENT_API_KEY", "api_key")):
            if os.environ.get(env_name):
                explicit.add(field)
    if profile.get("model") and "model" not in explicit:
        args.model = profile["model"]
    if profile.get("url") and "url" not in explicit:
        args.url = profile["url"]
    key = profile.get("api_key") or (
        os.environ.get(profile["api_key_env"], "")
        if profile.get("api_key_env") else "")
    if "api_key" not in explicit:
        # /model 全量切换时，新 profile 没配 key 也必须清掉旧认证信息，
        # 避免把上一个服务的 API key 发给新接口。启动时命令行/环境变量
        # 显式给出的 key 在上面的 explicit 集合里，不受影响。
        if key or not keep_explicit:
            args.api_key = key
    if profile.get("context") and "context" not in explicit:
        args.context = int(profile["context"])
    if (profile.get("reasoning") is not None
            and "reasoning" not in explicit):
        args.reasoning = str(profile["reasoning"])
    return args


def _parse_tool_arguments(raw):
    """尽量解析小模型产出的工具参数; 解析失败返回 None。

    小模型常见问题: 参数被 ```json 包裹、用 Python 单引号字典、在 JSON 后
    追加说明文字。这里按 JSON → 括号内子串 → Python 字面量 的顺序尝试，
    少一次“参数不合法”的往返。
    """
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return {}
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    for candidate in candidates:
        try:
            value = ast.literal_eval(candidate)
        except (ValueError, SyntaxError, TypeError, MemoryError):
            continue
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
    return None


MULTI_READ_TOOLS = frozenset({
    "read_file", "grep", "list_dir", "glob",
    "web_search", "web_read",
})
MAX_MULTI_READ_CALLS = 4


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
        self._last_target = {}   # tool -> 最近一次目标文件/命令
        self._last_turn_had_tools = False

    def note_turn_start(self, had_tools: bool):
        self._last_turn_had_tools = had_tools

    def note_tool_result(self, name: str, fargs: dict, result: str):
        target = str(fargs.get("path") or fargs.get("command")
                     or fargs.get("pattern") or "")[:80]
        key = (name, target)
        failed = result.startswith(("错误", "工具执行失败"))
        if failed:
            self._fail_streak[key] = self._fail_streak.get(key, 0) + 1
            self._last_target[name] = target
        else:
            streak = self._fail_streak.pop(key, 0)
            if streak >= 2:
                self._save_candidate(
                    f"{name} 对 {target or '目标'} 连续失败 {streak} 次后才成功，"
                    f"先检查参数/路径再重试。",
                    trigger=[name])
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
    """改动文件所属的项目根（最近的 .git 或 memory.md 路径）；找不到时退回启动根。"""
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
    if candidates:
        project = max(candidates, key=len)
        if inside and root_real.startswith(project + os.sep):
            return root_real
        return project
    return root_real if inside else None


def _append_changelog(cfg, files, summary) -> None:
    """任务结束时把本轮改动追加到各自项目的 CHANGELOG.md（草稿式，不提交）。

    改动文件不在启动根（cfg.root）下时，写到文件所在项目的 .git / memory.md 根，
    避免在启动目录里留下另一个项目的变更记录。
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


import re as _re

_SID_RE = _re.compile(r"\[(S\d+)\]")


def _adopt_sources(cfg, text, sub):
    """把并行子 cfg 登记的来源按原调用顺序重新登记到 cfg，并修正文本里的 S 编号。"""
    mapping = {}
    for src in getattr(sub, "_sources", None) or []:
        old = str(src.get("id") or "")
        new = register_source(cfg, src.get("url", ""), src.get("title", ""),
                              src.get("text", ""), src.get("published", ""))
        if old and new:
            mapping[old] = new
    if mapping:
        text = _SID_RE.sub(
            lambda m: "[" + mapping.get(m.group(1), m.group(1)) + "]", text)
    return text


def _merge_parallel_state(cfg, sub) -> None:
    """把并行子 cfg 的只读状态合并回主 cfg。

    本地只读工具也可能更新“已读取文件”记录和重复失败计数；这些状态必须按
    原调用顺序回写，后续 edit_file 才能通过读取校验。
    """
    states = getattr(sub, "_file_states", None)
    if isinstance(states, dict):
        target = getattr(cfg, "_file_states", None)
        if not isinstance(target, dict):
            target = {}
            cfg._file_states = target
        target.update(states)
    guard = getattr(sub, "_tool_guard", None)
    if isinstance(guard, dict):
        target = getattr(cfg, "_tool_guard", None)
        if not isinstance(target, dict):
            target = {}
            cfg._tool_guard = target
        target.update(guard)


def _run_multi_read_calls(calls, messages, cfg, ui, step, brief):
    """同轮多个只读工具并行执行，按原调用顺序回填结果。"""
    parsed = []
    for c in calls:
        fn = c.get("function") or {}
        name = fn.get("name", "")
        raw_args = fn.get("arguments") or "{}"
        fargs = _parse_tool_arguments(raw_args)
        parsed.append((c, name, fargs, raw_args))

    def _exec(item):
        _, name, fargs, raw_args = item
        if fargs is None:
            return (f"错误: 工具参数不是合法的 JSON 对象; "
                    f"请只发送 JSON, 原文: {str(raw_args)[:160]}", None, None)
        sub = copy.copy(cfg)
        sub._sources = []
        sub._turn_source_ids = []
        # 每个线程用独立副本，避免并发写共享字典；结果在回填阶段按顺序合并。
        states = getattr(cfg, "_file_states", None)
        sub._file_states = dict(states) if isinstance(states, dict) else {}
        guard = getattr(cfg, "_tool_guard", None)
        sub._tool_guard = dict(guard) if isinstance(guard, dict) else {}
        edits = getattr(cfg, "_edit_history", None)
        sub._edit_history = list(edits) if isinstance(edits, list) else []
        try:
            if name == "web_search":
                from .skills import web_search as _ws
                _ws.take_last_items()  # 清掉线程旧值
                result = execute(name, fargs, sub)
                return result, _ws.take_last_items(), sub
            return execute(name, fargs, sub), None, sub
        except Exception as e:
            return f"工具执行失败: {e}", None, sub

    with ThreadPoolExecutor(max_workers=len(parsed)) as pool:
        executed = list(pool.map(_exec, parsed))

    tracker = getattr(cfg, "_lesson_tracker", None)
    for (c, name, fargs, raw_args), (result, items, sub) in zip(parsed, executed):
        if sub is not None:
            result = _adopt_sources(cfg, result, sub)
            # 子 cfg 是浅拷贝：web 工具写在这两个属性上的状态要回写主 cfg
            if getattr(sub, "_turn_web_used", False):
                cfg._turn_web_used = True
            if getattr(sub, "_turn_realtime_web", False):
                cfg._turn_realtime_web = True
            _merge_parallel_state(cfg, sub)
            if name == "read_file" and not is_error_result(result):
                last_read = getattr(sub, "_last_read_path", None)
                if last_read:
                    cfg._last_read_path = last_read
        if fargs is None:
            ui.tool_call(step, name, {"_error": "工具参数不是合法 JSON",
                                      "raw": str(raw_args)[:120]},
                         brief=brief)
        else:
            ui.tool_call(step, name, fargs, brief=brief)
        ui.tool_result(result, temp_root=cfg.temp_root, brief=brief)
        if tracker is not None and fargs is not None:
            tracker.note_tool_result(name, fargs, result)
        if (name == "web_search"
                and getattr(cfg, "show_search_details", True)):
            ui.search_details(items)
        messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                         "content": result})


def run_turn(messages, cfg) -> bool:
    ui = _ui(cfg)
    reset_tool_guard(cfg)
    cfg._turn_source_ids = []
    cfg._turn_web_used = False
    cfg._turn_realtime_web = False
    changed_files = []
    tracker = getattr(cfg, "_lesson_tracker", None)
    if tracker is not None:
        tracker.note_turn_start(False)
    used_tools = False
    compact_failed = False
    silent_steps = 0
    for step in range(1, cfg.max_steps + 1):
        if not compact_failed and _needs_compaction(messages, cfg):
            ok, info = _compact_history(messages, cfg,
                                        getattr(cfg, "keep_turns", DEFAULT_KEEP_TURNS))
            if ok:
                ui.warn(info)
                _autosave(cfg)
            else:
                compact_failed = True
                if info:
                    ui.warn(info)

        budget = cfg.max_tokens
        attempt = 0
        empty_retries = 0
        while True:
            sent_len = len(messages)
            step_budget = _fit_max_tokens(messages, cfg, budget)
            try:
                msg = chat(messages, cfg, step=step, max_tokens=step_budget,
                           show_header=used_tools)
            except RuntimeError as e:
                ui.error(f"模型请求失败: {e}")
                return False
            cfg._last_usage = msg.get("_usage")
            cfg._last_sent_len = sent_len
            finish = msg.get("_finish_reason")
            if (attempt == 0 and getattr(cfg, "auto_retry", True)
                    and finish == "length" and not msg.get("_streamed")):
                new_budget = _retry_budget(cfg, step_budget, msg)
                if new_budget > step_budget:
                    ui.warn(f"回复被截断（max_tokens={step_budget}），"
                            f"自动提高额度重试（max_tokens={new_budget}）...")
                    budget = new_budget
                    attempt += 1
                    continue
            # 模型偶尔会返回 finish_reason=stop 但 content 和 tool_calls
            # 都为空；不立刻终止整轮，先按 --retries 次数重试。
            if (finish != "length"
                    and not (msg.get("tool_calls") or [])
                    and not (msg.get("content") or "").strip()
                    and empty_retries < getattr(cfg, "retries", 0)):
                empty_retries += 1
                delay = _retry_delay(empty_retries - 1)
                ui.warn(f"模型返回了空响应（finish_reason={finish or '未知'}），"
                        f"{delay:.1f}s 后重试（{empty_retries}/"
                        f"{getattr(cfg, 'retries', 0)}）...")
                time.sleep(delay)
                continue
            break

        finish = msg.get("_finish_reason")
        calls = msg.get("tool_calls") or []
        if finish == "length" and calls:
            ui.warn("模型输出达到 max_tokens 上限，工具调用不完整，未执行。"
                    "请提高 --max-tokens 或降低推理强度后重试。")
            return False

        if not calls:
            content = (msg.get("content") or "").strip()
            if not content:
                if finish == "length":
                    ui.warn(f"模型没有生成正文: 达到 max_tokens={budget} 上限"
                            "（只产生了推理内容）。请用 --max-tokens 调大后重试。")
                else:
                    retried = (f"，已重试 {empty_retries} 次"
                               if empty_retries else "")
                    ui.warn(f"模型返回了空响应"
                            f"（finish_reason={finish or '未知'}）{retried}。")
                return False
            messages.append({"role": "assistant", "content": content})
            _autosave(cfg)
            if not msg.get("_streamed"):
                # 流式已在 chat 内实时打印; 非流式在这里统一排版输出
                ui.answer(step, content, show_header=used_tools,
                          elapsed=msg.get("_elapsed"))
            # token 统计固定显示在回答下方（工具调用步骤不显示）
            usage_line = _format_usage(msg.get("_usage"),
                                       getattr(cfg, "context", 0),
                                       msg.get("_elapsed"))
            if usage_line:
                ui.usage(usage_line)
            if finish == "length":
                ui.warn("注意: 本次回答达到 max_tokens 上限, 可能被截断; 可用 --max-tokens 调大。")
            _show_sources(cfg, content, ui)
            if changed_files and getattr(cfg, "changelog", True):
                _append_changelog(cfg, changed_files, content[:200])
            if tracker is not None:
                tracker.note_turn_start(used_tools)
            return True

        used_tools = True
        brief = not getattr(cfg, "show_tools", False)
        content_note = (msg.get("content") or "").strip()
        if content_note and not msg.get("_streamed"):
            # 非流式: 正文随工具调用一起返回(进展播报), 不显示就等于没说
            ui.note(step, content_note)
        messages.append({"role": "assistant", "content": msg.get("content") or "",
                         "tool_calls": calls})
        call_names = [((c.get("function") or {}).get("name") or "")
                      for c in calls]
        allow_multi_read = (
            len(calls) > 1
            and len(calls) <= MAX_MULTI_READ_CALLS
            and all(name in MULTI_READ_TOOLS for name in call_names)
        )
        if allow_multi_read:
            _run_multi_read_calls(calls, messages, cfg, ui, step, brief)
        for idx, c in enumerate(() if allow_multi_read else calls):
            if idx > 0 and not allow_multi_read:
                # 写操作或混合调用时，仍只执行第一个，强制基于结果重新规划。
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": "错误: 本轮有多个工具调用，但只有只读工具（"
                                 + "/".join(sorted(MULTI_READ_TOOLS))
                                 + "）可以成组执行（最多"
                                 f" {MAX_MULTI_READ_CALLS} 个）；本调用已跳过。"
                                 "请基于上一个工具的结果继续。"})
                continue
            fn = c.get("function") or {}
            name = fn.get("name", "")
            raw_args = fn.get("arguments") or "{}"
            fargs = _parse_tool_arguments(raw_args)
            if fargs is None:
                ui.tool_call(step, name, {"_error": "工具参数不是合法 JSON",
                                          "raw": str(raw_args)[:120]},
                             brief=brief)
                result = (f"错误: 工具参数不是合法的 JSON 对象; "
                          f"请只发送 JSON, 原文: {str(raw_args)[:160]}")
            else:
                ui.tool_call(step, name, fargs, brief=brief)
                if name == "web_search":
                    cfg._last_search_items = []
                try:
                    result = execute(name, fargs, cfg)
                except Exception as e:
                    result = f"工具执行失败: {e}"
                if (name == "remember" and messages
                        and messages[0].get("role") == "system"):
                    # 让新写入的长期偏好从下一次请求起立即生效
                    messages[0] = {"role": "system",
                                   "content": system_content(cfg)}
                if (name in ("write_file", "edit_file")
                        and not is_error_result(result)
                        and isinstance(fargs, dict) and fargs.get("path")):
                    rel = str(fargs["path"])
                    if rel not in changed_files:
                        changed_files.append(rel)
            ui.tool_result(result, temp_root=cfg.temp_root, brief=brief)
            tracker = getattr(cfg, "_lesson_tracker", None)
            if tracker is not None:
                tracker.note_tool_result(name, fargs, result)
            if (name == "web_search"
                    and getattr(cfg, "show_search_details", True)):
                ui.search_details(getattr(cfg, "_last_search_items", None))
            image = getattr(cfg, "_pending_image", None)
            cfg._pending_image = None
            if image:
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": [
                                     {"type": "text", "text": result},
                                     {"type": "image_url",
                                      "image_url": {"url": image}}]})
            else:
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": result})
        # 一轮工具执行结束（所有 tool 结果已配对），此时保存不会留下悬空 tool_calls
        _autosave(cfg)
        if content_note:
            silent_steps = 0
        else:
            silent_steps += 1
            if silent_steps % NARRATE_EVERY == 0:
                messages.append({"role": "user", "content":
                                 REMINDER_MARK + "已连续多步只发工具调用, 没有播报进展。"
                                 "下一轮请先用一两行文字说明: 现在在做什么、"
                                 "下一步打算做什么, 再发工具调用。"})
                _autosave(cfg)
    ui.warn(f"达到最大步数({cfg.max_steps})，停止。可发送“继续”，或重启时用 --max-steps 调大。")
    if tracker is not None:
        tracker.note_turn_start(used_tools)
    return False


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


def run_chat(cfg) -> None:
    ui = _ui(cfg)
    cfg._lesson_tracker = _LessonTracker()
    messages = [{"role": "system", "content": system_content(cfg)}]
    ui.startup(cfg)
    try:
        from .memory import list_lessons
        pending = list_lessons("candidate")
        if pending:
            print(ui.paint(f"有 {len(pending)} 条待确认经验，输入 /lessons 查看",
                           ui.DIM))
    except Exception:
        pass
    inp = _input(cfg)
    ui.status_bar = bool(getattr(inp, "pt", None))
    session = {
        "id": _new_session_id(cfg),
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "started": False,
        "error_shown": False,
    }

    def _persist_session():
        if not getattr(cfg, "auto_save", True) or not session["started"]:
            return
        try:
            _save_auto_session(cfg, messages, session["id"],
                               session["created_at"])
        except Exception as e:  # 保存失败不能打断对话
            if not session.get("error_shown"):
                session["error_shown"] = True
                ui.warn(f"会话自动保存失败: {e}")

    def _start_new_session():
        session["id"] = _new_session_id(cfg)
        session["created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        session["started"] = False
        session["error_shown"] = False
        if getattr(cfg, "auto_save", True):
            try:
                _prune_auto_sessions()
            except OSError:
                pass

    cfg._auto_save = _persist_session
    if getattr(cfg, "auto_save", True):
        try:
            _prune_auto_sessions()
        except OSError:
            pass
    ctrl_c = _CtrlCTracker()
    while True:
        try:
            text = inp.prompt(cfg.root)
        except KeyboardInterrupt:
            if ctrl_c.should_exit():
                _persist_session()
                print()
                print(ui.paint("已退出。", ui.DIM))
                break
            print(ui.paint("已取消输入（再按一次 Ctrl+C 退出）。", ui.YELLOW))
            continue
        if text is None:
            _persist_session()
            print()
            break
        ctrl_c.reset()
        if not text:
            continue
        inp.add_history(text)
        if text in ("/exit", "/quit"):
            _persist_session()
            break
        if text == "/new":
            _persist_session()
            _reset_runtime(cfg)
            messages = [{"role": "system", "content": system_content(cfg)}]
            _start_new_session()
            print(ui.paint("已开始新对话", ui.DIM))
            continue
        if text == "/n":
            summary = None
            if len(messages) > 1:
                ui.log("正在生成交接摘要...")
                summary, err = _handoff_summary(messages, cfg)
                if err:
                    # 交接失败时不要清空当前对话，避免小模型空响应导致上下文丢失
                    ui.warn(f"生成交接报告失败: {err}")
                    print(ui.paint("当前对话保持不变；可重试 /n，或用 /new 直接开新对话。",
                                   ui.DIM))
                    continue
                if summary:
                    ui.log(f"交接摘要已生成（{len(summary)} 字），"
                           "正在备份并清空当前会话...")
            else:
                ui.log("没有可交接的历史，直接开始新对话")
            _persist_session()
            _save_session(cfg, messages)  # 交接前备份原会话
            _reset_runtime(cfg, reset_skills=False)
            if summary and getattr(cfg, "auto_tools", False):
                activate_skills(cfg, summary)
            messages = [{"role": "system", "content": system_content(cfg)}]
            _start_new_session()
            report_path = None
            if summary:
                report_path = os.path.join(
                    cfg.temp_root, f"handoff-{time.strftime('%Y%m%d-%H%M%S')}.md")
                try:
                    os.makedirs(cfg.temp_root, exist_ok=True)
                    with open(report_path, "w", encoding="utf-8") as f:
                        f.write(summary + "\n")
                except OSError as e:
                    report_path = None
                    ui.warn(f"交接报告保存失败: {e}（摘要仍会带入新对话）")
                ui.log("正在把交接摘要注入新对话...")
                messages.append({"role": "user", "content":
                                 SUMMARY_MARK + "\n" + summary
                                 + "\n\n请基于以上交接报告继续未完成的任务。"})
                session["started"] = True
                _persist_session()
                ui.log(f"交接摘要已注入新对话（{len(summary)} 字）")
            if summary:
                if report_path:
                    print(ui.paint(f"已交接并开始新对话; 报告: {report_path}", ui.DIM))
                else:
                    print(ui.paint("已交接并开始新对话", ui.DIM))
            else:
                print(ui.paint("没有可交接的历史, 已直接开始新对话", ui.DIM))
            continue
        if text in ("/help", "?"):
            ui.help()
            continue
        if text == "/model" or text.startswith("/model "):
            arg = text[6:].strip()
            profiles = load_profiles()["profiles"]
            names = list(profiles)
            if not arg:
                if not profiles:
                    print(ui.paint(f"没有配置 {_models_path()}", ui.DIM))
                else:
                    print(ui.paint("可用 profile（* 为当前）", ui.BOLD))
                    for i, name in enumerate(names, 1):
                        mark = "*" if name == getattr(cfg, "profile_name", "") else " "
                        p = profiles[name]
                        vendor = p.get("vendor", "")
                        model = p.get("model", "")
                        line = f"  {i} {mark} {name}"
                        if vendor and model:
                            line += f": {vendor}: {model}"
                        elif model:
                            line += f": {model}"
                        print(line)
                    print(ui.paint("用法: /model <序号或名字>（下一轮生效）", ui.DIM))
                continue
            if arg.isdigit():
                idx = int(arg) - 1
                if not (0 <= idx < len(names)):
                    ui.error(f"序号超出范围: {arg}")
                    continue
                arg = names[idx]
            profile, err = resolve_profile(arg)
            if profile is None:
                ui.error(err)
                continue
            apply_profile(cfg, profile, keep_explicit=False)
            cfg.profile_name = arg
            # 切换 profile 后必须重置目标 profile 的上下文上限, 否则沿用上一个 profile 的值
            cfg.context = int(profile["context"]) if profile.get("context") else 0
            if not cfg.context:
                cfg.context = _probe_context(cfg)
            _reset_runtime(cfg)
            _refresh_system(messages, cfg)
            _persist_session()
            print(ui.paint(f"已切换 profile: {arg}（{cfg.model}）", ui.DIM))
            continue
        if text == "/status":
            ui.status(cfg)
            continue
        if text == "/jobs":
            print(execute("shell_session", {"action": "list"}, cfg))
            continue
        if text.startswith("/jobs kill "):
            sid = text[len("/jobs kill "):].strip()
            if not sid:
                print(ui.paint("用法: /jobs 或 /jobs kill <session_id>", ui.DIM))
                continue
            print(execute("shell_session", {
                "action": "kill", "session_id": sid}, cfg))
            continue
        if text == "/me":
            _show_profile(ui, cfg)
            continue
        if text == "/remember" or text.startswith(("/me ", "/remember ")):
            if text.startswith("/remember"):
                content = text[len("/remember"):].strip()
            else:
                content = text[len("/me"):].strip()
            if not content:
                print(ui.paint("用法: /me <要长期记住的偏好、配置或习惯>", ui.DIM))
                continue
            try:
                path = append_global(content)
            except (OSError, ValueError) as e:
                ui.error(f"记住失败: {e}")
                continue
            messages[0] = {"role": "system", "content": system_content(cfg)}
            _persist_session()
            print(ui.paint(f"已记住（{path}）", ui.DIM))
            continue
        if text == "/lessons" or text.startswith("/lessons "):
            _handle_lessons(text, ui)
            continue
        if text == "/skills" or text.startswith("/skills "):
            _handle_skills(text, ui)
            continue
        if text == "/compact":
            ok, info = _compact_history(messages, cfg, 1)
            if info:
                ui.warn(info)
            elif not ok:
                ui.warn("没有可压缩的历史")
            if ok:
                _persist_session()
            continue
        if text == "/save":
            name = _save_session(cfg, messages)
            ui.warn(f"已保存会话: {_session_path(name)}")
            continue
        if text == "/resume":
            sessions = _list_auto_sessions()
            if not sessions:
                ui.warn(f"没有自动保存的会话（{_auto_session_dir()}）")
                continue
            name, data, error = next(
                ((n, d, e) for n, d, e in sessions if d is not None),
                sessions[0])
            if data is None:
                ui.error(f"加载失败: {error}")
                continue
            messages = _apply_loaded_session(
                cfg, ui, name, data["messages"], data, True)
            session["id"] = name[:-5] if name.endswith(".json") else name
            session["created_at"] = (
                data.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S"))
            session["started"] = True
            session["error_shown"] = False
            _persist_session()
            continue
        if text == "/load" or text.startswith("/load "):
            arg = text[5:].strip()
            if not arg:
                sessions = _all_sessions()
                if not sessions:
                    ui.warn(f"没有已保存的会话（{_session_dir()}）")
                else:
                    print(ui.paint("已保存的会话", ui.BOLD))
                    for i, (name, data, error, is_auto) in enumerate(
                            sessions[:10], 1):
                        tag = " [自动]" if is_auto else ""
                        if data is None:
                            print(f"  {i}. {name}{tag}  （读取失败: {error}）")
                        else:
                            print(f"  {i}. {name}{tag}  root={data.get('root', '?')}"
                                  f" · {len(data.get('messages', []))} 条消息")
                    print(ui.paint("用法: /load <序号或文件名> · "
                                   "/resume 继续最近自动会话", ui.DIM))
                continue
            try:
                if arg.isdigit():
                    sessions = _all_sessions()
                    idx = int(arg) - 1
                    if not (0 <= idx < len(sessions)):
                        raise FileNotFoundError(f"序号超出范围: {arg}")
                    name, data, error, is_auto = sessions[idx]
                    if data is None:
                        raise ValueError(f"会话读取失败: {error}")
                    messages = data["messages"]
                else:
                    name = arg if arg.endswith(".json") else arg + ".json"
                    messages, data, is_auto = _load_session_any(name)
            except (OSError, ValueError, json.JSONDecodeError) as e:
                ui.error(f"加载失败: {e}")
                continue
            messages = _apply_loaded_session(
                cfg, ui, name, messages, data, is_auto)
            if is_auto and name.endswith(".json"):
                session["id"] = name[:-5]
                session["created_at"] = (
                    data.get("created_at") or time.strftime(
                        "%Y-%m-%d %H:%M:%S"))
            else:
                _start_new_session()
            session["started"] = True
            session["error_shown"] = False
            _persist_session()
            continue
        if text == "/cd" or text.startswith("/cd "):
            arg = text[3:].strip()
            if not arg:
                print(ui.paint(f"当前根目录: {cfg.root}", ui.DIM))
                print(ui.paint("用法: /cd <目录或 memory.md 里记录的项目名>", ui.DIM))
                continue
            new_root = _resolve_dir(arg, cfg.root)
            if not new_root or not os.path.isdir(new_root):
                new_root = _project_dir(arg)
            if not new_root or not os.path.isdir(new_root):
                ui.error(f"切换失败: 不是目录, 也不是 memory.md 里的项目: {arg}")
                continue
            if new_root == cfg.root:
                print(ui.paint(f"已经在该目录: {cfg.root}", ui.DIM))
                continue
            cfg.root = new_root
            _reset_runtime(cfg)
            _refresh_system(messages, cfg)
            _persist_session()
            print(ui.paint(f"已切换根目录: {cfg.root}（保留对话）", ui.DIM))
            continue
        new_root = _auto_dir(text)
        if new_root is not None:
            if new_root == cfg.root:
                print(ui.paint(f"已经在该目录: {cfg.root}", ui.DIM))
                continue
            cfg.root = new_root
            _reset_runtime(cfg)
            _refresh_system(messages, cfg)
            _persist_session()
            print(ui.paint(f"已切换根目录: {cfg.root}（保留对话）", ui.DIM))
            continue
        if getattr(cfg, "auto_tools", False):
            activate_skills(cfg, text)
        cfg._recalled_lessons = recall_lessons(cfg, text)
        tracker = getattr(cfg, "_lesson_tracker", None)
        if tracker is not None:
            tracker.note_user_correction(text)
        _refresh_system(messages, cfg)
        mark = len(messages)
        messages.append({"role": "user", "content": text})
        _append_turn_context(messages, cfg)
        session["started"] = True
        _persist_session()
        try:
            run_turn(messages, cfg)
        except KeyboardInterrupt:
            # 保留用户消息，删掉助手的半截回复，并补一条中断标记，
            # 让模型下一轮知道上下文断在哪里。
            del messages[mark + 1:]
            messages.append({"role": "user", "content": "[系统] 上一条请求的回答被用户 Ctrl+C 中断，未完成。"})
            _reset_context_stats(cfg)
            _persist_session()
            if ctrl_c.should_exit():
                print(ui.paint("\n已中断本轮，退出。", ui.YELLOW))
                break
            print(ui.paint("\n已中断本轮, 回到对话（再按一次 Ctrl+C 退出）。",
                           ui.YELLOW))
        else:
            _persist_session()


class _RootAction(argparse.Action):
    """记录 --root 是否被显式传入。"""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.root_explicit = True


class _ExplicitAction(argparse.Action):
    """记录选项是否被命令行显式传入，供 apply_profile 判断优先级。"""

    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        explicit = getattr(namespace, "_explicit", None)
        if explicit is None:
            explicit = set()
            namespace._explicit = explicit
        explicit.add(self.dest)


def _timeout_seconds(value):
    """接受 600 或 15s 形式, 返回正整数秒。"""
    text = str(value).strip().lower()
    if text.endswith("s"):
        text = text[:-1]
    try:
        seconds = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--timeout 必须是正整数秒或如 15s: {value}")
    if seconds <= 0:
        raise argparse.ArgumentTypeError("--timeout 必须为正整数秒")
    return seconds


def build_parser():
    ap = argparse.ArgumentParser(
        prog="acat",
        description="acat 本地编程助手 (OpenAI tools 协议; 核心仅需标准库, "
                    "prompt_toolkit/rich 为可选增强)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=("示例:\n"
                "  acat -r /tmp/proj \"创建 hello.py 并运行\"\n"
                "  acat -r . \"跑测试并修复失败项\"\n"
                "  acat -r . --no-shell \"只读写文件\"\n"
                "  acat -r .            # 交互模式"))
    ap.add_argument("task", nargs="?", help="一次性任务; 省略则进入交互模式")
    ap.add_argument("-f", "--machine", action="store_true",
                    help="打手模式: 结构化任务输入 + 机器协议输出 (rustacat.machine/1)")
    ap.add_argument("--protocol", action="store_true",
                    help="输出机器协议信息 JSON 后退出")
    ap.add_argument("--format", default=None,
                    help="打手模式输出格式 json/line/diff (默认 json; 仅 -f 有效)")
    ap.add_argument("--schema", default=None,
                    help="打手模式 JSON schema 文件路径 (仅 -f 且 format=json)")
    ap.add_argument("--constrained", action="store_true",
                    help="打手模式用 response_format 约束 JSON 输出 (仅 -f 且 format=json)")
    ap.add_argument("-r", "--root", default=".", action=_RootAction,
                    help="文件操作根目录；省略时使用启动时所在目录")
    ap.add_argument("--temp-root", default=DEFAULT_TEMP_ROOT,
                    help="临时文件目录 (默认 /tmp)")
    shell_group = ap.add_mutually_exclusive_group()
    shell_group.add_argument("--allow-shell", dest="allow_shell",
                             action="store_true",
                             help="允许 run_shell 执行命令（默认已开启，保留兼容）")
    shell_group.add_argument("--no-shell", dest="allow_shell", action="store_false",
                             help="禁用 run_shell，禁止执行 shell 命令")
    ap.set_defaults(allow_shell=True)
    ap.add_argument("--max-steps", type=int, default=DEFAULT_MAX_STEPS,
                    help=f"单次任务最大步数 (默认 {DEFAULT_MAX_STEPS})")
    ap.add_argument("--shell-timeout", type=int, default=DEFAULT_SHELL_TIMEOUT,
                    help=f"shell 命令硬超时秒数；若早于自动后台时间则到点终止 "
                         f"(默认 {DEFAULT_SHELL_TIMEOUT})")
    ap.add_argument("--shell-yield-ms", type=int,
                    default=DEFAULT_SHELL_YIELD_MS,
                    help="前台等待多少毫秒后自动转后台并返回 session_id "
                         f"(默认 {DEFAULT_SHELL_YIELD_MS})")
    ap.add_argument("--read-lines", type=int, default=DEFAULT_READ_LINES,
                    help=f"read_file 每次默认读取行数 (默认 {DEFAULT_READ_LINES}, 上限 200)")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS,
                    help=f"read_file 单次最多返回字符数 (默认 {DEFAULT_MAX_CHARS})")
    ap.add_argument("--max-output", type=int, default=DEFAULT_MAX_OUTPUT,
                    help=f"run_shell 最多返回字符数 (默认 {DEFAULT_MAX_OUTPUT})")
    ap.add_argument("--cap-keep", type=int, default=DEFAULT_CAP_KEEP,
                    help="工具输出被截断时上下文里仍保留的首尾字符总数；其余部分"
                         f"写入索引供 search_tool_log 检索 (默认 {DEFAULT_CAP_KEEP})")
    ap.add_argument("-m", "--profile", default="",
                    help="模型 profile 名 (models.json); 省略时用 default")
    ap.add_argument("-lm", "--list-profiles", action="store_true",
                    help="列出 models.json 里的 profile 后退出")
    ap.add_argument("--model", action=_ExplicitAction,
                    default=os.environ.get("AGENT_MODEL", DEFAULT_MODEL))
    ap.add_argument("--url", action=_ExplicitAction,
                    default=os.environ.get("AGENT_URL", DEFAULT_URL))
    ap.add_argument("--reasoning", action=_ExplicitAction,
                    default=os.environ.get("AGENT_REASONING", DEFAULT_REASONING),
                    help="推理强度; 传空字符串则不发送该字段")
    ap.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS,
                    help=f"单次回复最大 token 数 (默认 {DEFAULT_MAX_TOKENS})")
    ap.add_argument("--max-tokens-cap", type=int, default=DEFAULT_MAX_TOKENS_CAP,
                    help=f"finish_reason=length 自动重试时的 token 上限 (默认 {DEFAULT_MAX_TOKENS_CAP})")
    ap.add_argument("--no-auto-retry", dest="auto_retry", action="store_false",
                    help="finish_reason=length 时不自动提高额度重试")
    ap.set_defaults(auto_retry=True)
    ap.add_argument("--no-changelog", dest="changelog", action="store_false",
                    help="任务结束时不自动把改动追加到项目 CHANGELOG.md")
    ap.set_defaults(changelog=True)
    ap.add_argument("--no-auto-save", dest="auto_save", action="store_false",
                    help="交互会话不自动保存到 ~/.Agent/sessions/auto/")
    ap.set_defaults(auto_save=True)
    ap.add_argument("--context", type=int, action=_ExplicitAction,
                    default=DEFAULT_CONTEXT,
                    help="上下文 token 数; 0 表示自动探测 /models, 探测失败则不显示剩余额度")
    ap.add_argument("--compact-ratio", type=float, default=DEFAULT_COMPACT_RATIO,
                    help=f"上下文占用比例超过该值时自动压缩 (默认 {DEFAULT_COMPACT_RATIO})")
    ap.add_argument("--keep-turns", type=int, default=DEFAULT_KEEP_TURNS,
                    help=f"压缩时保留最近多少轮对话 (默认 {DEFAULT_KEEP_TURNS})")
    ap.add_argument("--no-auto-compact", dest="auto_compact", action="store_false",
                    help="不在上下文接近上限时自动压缩（仍可用 /compact）")
    ap.set_defaults(auto_compact=True)
    ap.add_argument("--timeout", type=_timeout_seconds, default=DEFAULT_TIMEOUT,
                    help="单次模型请求超时秒数")
    ap.add_argument("--retries", type=int, default=DEFAULT_RETRIES,
                    help="HTTP 请求失败后的重试次数")
    ap.add_argument("--api-key", action=_ExplicitAction,
                    default=os.environ.get("AGENT_API_KEY", ""),
                    help="可选 Bearer token (默认读取 AGENT_API_KEY)")
    ap.add_argument("--anysearch-api-key", default=os.environ.get(
                        "ANYSEARCH_API_KEY", ""),
                    help="AnySearch API key（可选；不填也能用，但按 IP 每天 20 次）")
    ap.add_argument("--no-web", dest="web", action="store_false",
                    help="禁用 web_search/web_read/context7_search 联网技能")
    ap.set_defaults(web=True)
    ap.add_argument("--searxng-url", default=(
                        os.environ.get("AGENT_SEARXNG_URL")
                        or os.environ.get("SEARXNG_URL")
                        or DEFAULT_SEARXNG_URL),
                    help="SearXNG 地址；默认 http://127.0.0.1:8888，"
                         "不可用时 web_search 自动回退 AnySearch")
    ap.add_argument("--no-searxng", dest="searxng_url", action="store_const",
                    const="", help="禁用 SearXNG，web_search 只走 AnySearch")
    ap.add_argument("--searxng-engines", default=os.environ.get(
                        "SEARXNG_ENGINES", ""),
                    help="SearXNG 引擎列表（如 baidu,bing）；留空用实例默认")
    ap.add_argument("--searxng-language", default=os.environ.get(
                        "SEARXNG_LANGUAGE", ""),
                    help="SearXNG 语言；留空按查询自动选 zh-CN/en-US")
    ap.add_argument("--search-read-top", type=int, default=0,
                    help="搜索后自动读取前 N 条页面作为兜底；默认 0（模型自己决定读哪些）")
    ap.add_argument("--no-search-details", dest="show_search_details",
                    action="store_false",
                    help="不显示搜索结果标题/日期详情")
    ap.set_defaults(show_search_details=True)
    ap.add_argument("--context7-api-key", default=os.environ.get(
                        "CONTEXT7_API_KEY", ""),
                    help="Context7 API key（可选；不填也能用，但限额较低）")
    ap.add_argument("--firecrawl-api-key", default=os.environ.get(
                        "FIRECRAWL_API_KEY", ""),
                    help="Firecrawl API key（可选；用于 Firecrawl 搜索，也可用于 web_read 抓页）")
    ap.add_argument("--tavily-api-key", default=os.environ.get(
                        "TAVILY_API_KEY", ""),
                    help="Tavily API key（可选；与 SearXNG/AnySearch 并行搜索）")
    ap.add_argument("--vision-url", default=os.environ.get(
                        "AGENT_VISION_URL", DEFAULT_VISION_URL),
                    help="视觉模型 Chat Completions 地址（默认 Gemini OpenAI 兼容端点）")
    ap.add_argument("--vision-model", default=os.environ.get(
                        "AGENT_VISION_MODEL", DEFAULT_VISION_MODEL),
                    help="视觉模型名（默认 gemini-3.5-flash-lite）")
    ap.add_argument("--vision-api-key", default=os.environ.get(
                        "AGENT_VISION_API_KEY", ""),
                    help="视觉模型 API key（未提供时读取环境变量 GEMINI_API_KEY）")
    ap.add_argument("--no-vision", dest="vision", action="store_false",
                    help="禁用 view_image 看图技能")
    ap.set_defaults(vision=True)
    ap.add_argument("--native-vision", dest="native_vision",
                    action="store_true",
                    help="主模型能看图时直接附给主模型, 不调用免费 Gemini")
    ap.set_defaults(native_vision=False)
    ap.add_argument("--all-tools", action="store_true",
                    help="把联网/浏览器/SSH/看图等技能全部暴露给模型"
                         "（默认按当前请求按需启用，减少 token 和误选）")
    ap.add_argument("--no-color", action="store_true",
                    help="禁用彩色输出 (也遵循 NO_COLOR 环境变量)")
    ap.add_argument("--no-spinner", action="store_true", help="禁用等待动画")
    ap.add_argument("--no-stream", dest="stream", action="store_false",
                    help="禁用流式输出, 等完整响应后一次性显示")
    ap.set_defaults(stream=True)
    ap.add_argument("--show-reasoning", dest="show_reasoning", action="store_true",
                    help="显示推理正文（默认隐藏，只显示“推理中”等待提示）")
    ap.set_defaults(show_reasoning=False)
    ap.add_argument("--show-tools", dest="show_tools", action="store_true",
                    help="工具调用显示完整参数与结果（默认只显示成功/失败）")
    ap.set_defaults(show_tools=False)
    ap.add_argument("-c", "--chat", action="store_true", help="进入交互对话模式")
    ap.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    return ap


def _attach_ui(args):
    args.ui = Terminal(no_color=getattr(args, "no_color", False),
                       no_spinner=getattr(args, "no_spinner", False))
    return args


def parse_args(argv=None):
    return _attach_ui(build_parser().parse_args(argv))


def _resolve_vision_key(args) -> str:
    if not getattr(args, "vision", True):
        return getattr(args, "vision_api_key", "")
    if getattr(args, "vision_api_key", ""):
        return args.vision_api_key
    for name in ("AGENT_VISION_API_KEY", "GEMINI_API_KEY"):
        value = os.environ.get(name, "")
        if value:
            return value
    return ""


def _resolve_anysearch_key(args) -> str:
    if getattr(args, "anysearch_api_key", ""):
        return args.anysearch_api_key
    return os.environ.get("ANYSEARCH_API_KEY", "")


def _resolve_context7_key(args) -> str:
    if getattr(args, "context7_api_key", ""):
        return args.context7_api_key
    return os.environ.get("CONTEXT7_API_KEY", "")


def _resolve_firecrawl_key(args) -> str:
    if getattr(args, "firecrawl_api_key", ""):
        return args.firecrawl_api_key
    return os.environ.get("FIRECRAWL_API_KEY", "")


def _resolve_tavily_key(args) -> str:
    if getattr(args, "tavily_api_key", ""):
        return args.tavily_api_key
    return os.environ.get("TAVILY_API_KEY", "")


def main(argv=None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.protocol:
        print(machine.protocol_info_json())
        return 0
    if not args.machine and (args.format is not None or args.schema
                             or args.constrained):
        ap.error("--format/--schema/--constrained 只能与 -f/--machine 一起使用")
    if args.list_profiles:
        profiles = load_profiles()["profiles"]
        if not profiles:
            print(f"没有配置 {_models_path()}")
        else:
            print("可用 profile（* 为当前）")
            for i, name in enumerate(profiles, 1):
                p = profiles[name]
                vendor = p.get("vendor", "")
                model = p.get("model", "")
                line = f"  {i} {name}"
                if vendor and model:
                    line += f": {vendor}: {model}"
                elif model:
                    line += f": {model}"
                print(line)
        return 0
    for attr in ("max_steps", "shell_timeout", "read_lines", "max_chars",
                 "max_output", "cap_keep", "max_tokens", "max_tokens_cap",
                 "keep_turns", "timeout"):
        if getattr(args, attr) <= 0:
            ap.error(f"--{attr.replace('_', '-')} 必须为正整数")
    if args.retries < 0:
        ap.error("--retries 不能为负数")
    if args.context < 0:
        ap.error("--context 不能为负数")
    if args.shell_yield_ms < 0:
        ap.error("--shell-yield-ms 不能为负数")
    if not (0 < args.compact_ratio < 1):
        ap.error("--compact-ratio 必须在 0 和 1 之间")
    temp_root = os.path.realpath(os.path.expanduser(args.temp_root))
    if os.path.exists(temp_root) and not os.path.isdir(temp_root):
        ap.error(f"--temp-root 不是目录: {args.temp_root}")
    try:
        os.makedirs(temp_root, exist_ok=True)
    except OSError as e:
        ap.error(f"--temp-root 无法创建: {e}")
    args.temp_root = temp_root
    root = os.path.realpath(args.root)
    if not os.path.isdir(root):
        ap.error(f"--root 不是目录: {args.root}")
    args.root = root
    if args.profile or load_profiles()["profiles"]:
        profile, err = resolve_profile(args.profile)
        if profile is None:
            ap.error(err)
        apply_profile(args, profile)
        args.profile_name = args.profile or load_profiles()["default"]
    else:
        args.profile_name = ""
    if args.machine:
        args.no_spinner = True
        args.no_color = True
        args.stream = False
    _attach_ui(args)
    args.vision_api_key = _resolve_vision_key(args)
    args.context7_api_key = _resolve_context7_key(args)
    args.anysearch_api_key = _resolve_anysearch_key(args)
    args.firecrawl_api_key = _resolve_firecrawl_key(args)
    args.tavily_api_key = _resolve_tavily_key(args)
    if args.machine:
        return machine.run_machine(args)
    args.auto_tools = not args.all_tools
    if args.auto_tools:
        reset_active_skills(args)
        if args.task:
            activate_skills(args, args.task)
    else:
        args._active_skills = None
    args._recalled_lessons = recall_lessons(args, args.task or "")
    args._recalled_skills = ("" if os.environ.get("ACAT_DEPTH")
                             else recall_skills(args.task or ""))
    if not args.context:
        args.context = _probe_context(args)

    if args.chat or not args.task:
        run_chat(args)
        return 0
    messages = [{"role": "system", "content": system_content(args)},
                {"role": "user", "content": args.task}]
    _append_turn_context(messages, args)
    return 0 if run_turn(messages, args) else 1


if __name__ == "__main__":
    sys.exit(main())
