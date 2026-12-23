"""命令行入口。"""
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
from .cli_chat import run_chat  # noqa: F401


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
