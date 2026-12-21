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





MULTI_READ_TOOLS = frozenset({
    "read_file", "grep", "list_dir", "glob",
    "web_search", "web_read",
})
MAX_MULTI_READ_CALLS = 4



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
    # 子 cfg 是浅拷贝：web 工具写在这两个标志上的状态要回写主 cfg
    if getattr(sub, "_turn_web_used", False):
        cfg._turn_web_used = True
    if getattr(sub, "_turn_realtime_web", False):
        cfg._turn_realtime_web = True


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
        ui.tool_result(result, temp_root=cfg.temp_root, brief=brief,
                       name=name)
        if tracker is not None and fargs is not None:
            tracker.note_tool_result(name, fargs, result)
        if (name == "web_search"
                and getattr(cfg, "show_search_details", True)):
            ui.search_details(items)
        messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                         "content": result})


def _drain_interjections(messages, cfg, ui) -> int:
    """把任务执行期间用户输入的插话追加为新的用户消息，返回条数。"""
    interjector = getattr(cfg, "_interjector", None)
    if interjector is None:
        return 0
    texts = interjector.take()
    for text in texts:
        messages.append({"role": "user", "content": text})
        ui.interject(text)
    return len(texts)


def _run_turn_with_interject(messages, cfg) -> bool:
    """跑一轮任务；执行中收到的插话在步骤间隙/本轮结束后追加并继续。"""
    ui = _ui(cfg)
    interj = Interjector()
    cfg._interjector = interj
    try:
        while True:
            interj.start()
            try:
                ok = run_turn(messages, cfg)
            finally:
                interj.stop()
            extra = interj.take()
            if not extra:
                return ok
            for text in extra:
                messages.append({"role": "user", "content": text})
                ui.interject(text)
            _autosave(cfg)
            if not ok:
                # 本轮失败/达到最大步数时不再自动续跑，用户消息留在上下文中
                return ok
    finally:
        cfg._interjector = None


BLOCKED_REMIND_AT = 3   # 连续被拦截调用达到此次数，插入强提醒
BLOCKED_ABORT_AT = 5    # 连续被拦截调用达到此次数，中止本轮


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
    blocked_streak = 0
    blocked_reminded = False
    for step in range(1, cfg.max_steps + 1):
        if _drain_interjections(messages, cfg, ui):
            _autosave(cfg)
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
            cfg._last_elapsed = msg.get("_elapsed")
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
            # token 统计固定显示在底部状态栏（工具调用步骤不显示）
            usage_line = _format_usage(msg.get("_usage"),
                                       getattr(cfg, "context", 0),
                                       msg.get("_elapsed"))
            if usage_line:
                ui.usage(usage_line)
            if finish == "length":
                ui.warn("注意: 本次回答达到 max_tokens 上限, 可能被截断; 可用 --max-tokens 调大。")
            _show_sources(cfg, content, ui)
            if changed_files and getattr(cfg, "changelog", True):
                # 不传对话摘要：自动追加只记时间与改动文件，正文由模型在
                # “记录”时手写；否则口语回复（含问句）会被原样塞进 CHANGELOG。
                _append_changelog(cfg, changed_files, "")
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
        blocked_in_step = 0
        if allow_multi_read:
            _run_multi_read_calls(calls, messages, cfg, ui, step, brief)
            for m in messages[-len(calls):]:
                c = m.get("content")
                if isinstance(c, str) and is_blocked_result(c):
                    blocked_in_step += 1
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
            ui.tool_result(result, temp_root=cfg.temp_root, brief=brief,
                       name=name)
            if is_blocked_result(result):
                blocked_in_step += 1
            tracker = getattr(cfg, "_lesson_tracker", None)
            if tracker is not None and fargs is not None:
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
        # 熔断：同一调用反复撞墙时，弱模型拿到"已跳过"也会继续重试，不能只靠文案。
        if blocked_in_step:
            blocked_streak += blocked_in_step
        else:
            blocked_streak = 0
            blocked_reminded = False
        if blocked_streak >= BLOCKED_ABORT_AT:
            ui.warn("模型连续多次重复调用且都被拦截，已中止本轮；"
                    "可换模型或换种说法重试。")
            if tracker is not None:
                tracker.note_turn_start(used_tools)
            return False
        if blocked_streak >= BLOCKED_REMIND_AT and not blocked_reminded:
            blocked_reminded = True
            messages.append({"role": "user", "content":
                             REMINDER_MARK + "你之前的调用已多次被拦截（相同参数"
                             "重复调用不会成功）。不要再重复同一个调用，"
                             "请换一种方法，或直接告诉用户为什么失败。"})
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



def main(argv=None) -> int:
    ap = build_parser()
    args = Config.from_namespace(ap.parse_args(argv))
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
    return 0 if _run_turn_with_interject(messages, args) else 1


if __name__ == "__main__":
    sys.exit(main())
