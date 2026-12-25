"""命令行入口。"""
from __future__ import annotations

import os
import sys
import time

from .llm import _probe_context
from .memory import recall_lessons, recall_skills
from .prompts import system_content, turn_context
from .skills import activate_skills, reset_active_skills
from . import machine
from .config import Config
from .cli_args import (
    DEFAULT_MODEL,  # noqa: F401 测试通过 agent.DEFAULT_MODEL 读取
    _attach_ui,
    _models_path,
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
from .cli_commands import _append_changelog, _append_turn_context, _show_sources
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
    profiles_cfg = load_profiles()
    if args.profile or profiles_cfg["profiles"]:
        profile, err = resolve_profile(args.profile)
        if profile is None:
            ap.error(err)
        apply_profile(args, profile)
        args.profile_name = args.profile or profiles_cfg["default"]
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
