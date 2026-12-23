"""交互式聊天循环。"""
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
    is_blocked_result,
    is_error_result,
    reset_conversation_state,
    reset_tool_guard,
)
from . import machine, snapshots
from .interject import Interjector
from .ui import Terminal, _input, _ui
from .config import Config
from .cli_args import (
    DEFAULT_COMPACT_RATIO,
    DEFAULT_CONTEXT,
    DEFAULT_MAX_CHARS,
    DEFAULT_MAX_OUTPUT,
    DEFAULT_MAX_STEPS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MAX_TOKENS_CAP,
    DEFAULT_MODEL,
    DEFAULT_READ_LINES,
    DEFAULT_REASONING,
    DEFAULT_RETRIES,
    DEFAULT_SEARXNG_URL,
    DEFAULT_SHELL_TIMEOUT,
    DEFAULT_SHELL_YIELD_MS,
    DEFAULT_TIMEOUT,
    DEFAULT_URL,
    NARRATE_EVERY,
    _attach_ui,
    _models_path,
    _parse_tool_arguments,
    _resolve_anysearch_key,
    _resolve_context7_key,
    _resolve_firecrawl_key,
    _resolve_tavily_key,
    _resolve_vision_key,
    apply_profile,
    build_parser,
    load_profiles,
    parse_args,
    resolve_profile,
)
from .cli_commands import (
    CTRL_C_EXIT_WINDOW,
    _CORRECTION_MARKERS,
    _CtrlCTracker,
    _LessonTracker,
    _all_sessions,
    _append_changelog,
    _append_turn_context,
    _apply_loaded_session,
    _autosave,
    _handle_lessons,
    _handle_skills,
    _project_root_for,
    _refresh_system,
    _reset_runtime,
    _show_profile,
    _show_sources,
)
from .version import VERSION





from .cli_turn import _run_turn_with_interject, run_turn  # noqa: F401
from .cli_turn import run_turn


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
        if text == "/max" or text.startswith("/max "):
            arg = text[4:].strip()
            if not arg:
                print(ui.paint(f"当前最大步数: {cfg.max_steps}"
                               "（用法: /max <正整数>）", ui.DIM))
                continue
            try:
                value = int(arg)
            except ValueError:
                value = 0
            if value <= 0:
                ui.error(f"/max 需要正整数: {arg}")
                continue
            if value > 1000:
                ui.warn("最大步数过大，已截到上限 1000（避免一次消耗过多 token）")
                value = 1000
            cfg.max_steps = value
            _persist_session()
            print(ui.paint(f"已设置最大步数: {cfg.max_steps}", ui.DIM))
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
        if text == "/undo" or text.startswith("/undo "):
            arg = text[len("/undo"):].strip()
            try:
                count = int(arg) if arg else 1
            except ValueError:
                count = 0
            if count <= 0:
                print(ui.paint("用法: /undo 或 /undo <次数>", ui.DIM))
                continue
            for line in snapshots.undo(cfg, count):
                ui.log(line)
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
            _run_turn_with_interject(messages, cfg)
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


