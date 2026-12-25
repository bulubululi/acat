"""命令行参数与 profile 配置：argparse 定义、models.json 读写、工具参数解析。

从 cli.py 拆出，cli.py 重新导出这里的全部名字以保持既有导入路径。
"""
from __future__ import annotations

import argparse
import ast
import json
import os

from .config import Config
from .llm import DEFAULT_KEEP_TURNS
from .prompts import DEFAULT_TEMP_ROOT
from .skills.vision import DEFAULT_VISION_MODEL, DEFAULT_VISION_URL
from .tools import DEFAULT_CAP_KEEP
from .ui import Terminal
from .version import VERSION

DEFAULT_URL = "http://192.168.31.221:8080/v1/chat/completions"
DEFAULT_SEARXNG_URL = "http://127.0.0.1:8888"
DEFAULT_MODEL = "qwen4-35b-a3b-abliterated-ud-iq4_xs"
DEFAULT_REASONING = "low"
DEFAULT_MAX_STEPS = 3000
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
                    help="显示推理正文（默认隐藏，显示时输出前清除、不进入历史）")
    ap.add_argument("--hide-reasoning", dest="show_reasoning", action="store_false",
                    help="隐藏推理正文，只显示“推理中”等待提示")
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
    return _attach_ui(Config.from_namespace(build_parser().parse_args(argv)))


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
