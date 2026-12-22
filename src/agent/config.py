"""运行配置：把原来挂在 argparse.Namespace 上的字段显式声明为 dataclass。

字段分两类：
- 选项字段：由 cli_args.build_parser() 定义、parse_args() 填入；
- 运行状态字段：会话过程中写入，下划线开头，默认值见下。
未列出的动态属性仍可 setattr，保持兼容。
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Optional


@dataclass
class Config:
    # ---- 选项字段（默认值与 build_parser 一致）----
    task: Optional[str] = None
    machine: bool = False
    protocol: bool = False
    format: Optional[str] = None
    schema: Optional[str] = None
    constrained: bool = False
    root: str = "."
    root_explicit: bool = False
    temp_root: str = "/tmp"
    allow_shell: bool = True
    max_steps: int = 3000
    shell_timeout: int = 120
    shell_yield_ms: int = 10000
    read_lines: int = 200
    max_chars: int = 20000
    max_output: int = 8000
    cap_keep: int = 1600
    profile: str = ""
    list_profiles: bool = False
    model: str = ""
    url: str = ""
    api_key: str = ""
    reasoning: str = "low"
    max_tokens: int = 8192
    max_tokens_cap: int = 32768
    auto_retry: bool = True
    changelog: bool = True
    auto_save: bool = True
    context: int = 0
    compact_ratio: float = 0.7
    keep_turns: int = 2
    auto_compact: bool = True
    timeout: int = 600
    retries: int = 2
    searxng_url: str = ""
    searxng_engines: str = ""
    searxng_language: str = ""
    searxng_time_range: str = ""
    search_read_top: int = 0
    web: bool = True
    anysearch_api_key: str = ""
    context7_api_key: str = ""
    firecrawl_api_key: str = ""
    tavily_api_key: str = ""
    native_vision: bool = False
    vision: bool = True
    vision_url: str = ""
    vision_model: str = ""
    vision_api_key: str = ""
    show_reasoning: bool = False
    show_tools: bool = False
    show_search_details: bool = True
    stream: bool = True
    no_color: bool = False
    no_spinner: bool = False
    all_tools: bool = False
    auto_tools: bool = True
    chat: bool = False
    profile_name: str = ""

    # ---- 运行状态字段（会话期间写入）----
    ui: Any = None
    input: Any = None
    _explicit: Any = None
    _active_skills: Any = None
    _recalled_lessons: str = ""
    _recalled_skills: str = ""
    _sources: Any = None
    _search_index: Any = None
    _turn_source_ids: Any = None
    _turn_web_used: bool = False
    _turn_realtime_web: bool = False
    _web_cache: Any = None
    _file_states: Any = None
    _tool_guard: Any = None
    _loop_window: Any = None
    _edit_history: Any = None
    _last_read_path: Any = None
    _last_usage: Any = None
    _last_elapsed: Any = None
    _last_sent_len: Any = None
    _ctx_cache: Any = None
    _lesson_tracker: Any = None
    _shell_sessions: Any = None
    _shell_session_seq: int = 0
    _pending_image: Any = None
    _last_search_items: Any = None
    _auto_save: Any = None

    @classmethod
    def from_namespace(cls, ns) -> "Config":
        """从 argparse.Namespace（或任意带 __dict__ 的对象）构造 Config。"""
        data = dict(vars(ns)) if not isinstance(ns, dict) else dict(ns)
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        for key, value in data.items():
            if key not in known:
                setattr(cfg, key, value)
        return cfg
