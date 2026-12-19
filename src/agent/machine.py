"""打手模式 (machine mode): 结构化任务输入 + 机器协议输出。

协议: rustacat.machine/1，定义结构化任务输入与机器可读输出。
设计稿: /tmp/python-machine-design.md。

本模块第一阶段只包含纯函数（解析/校验/格式化/协议信息），
运行入口 run_machine 在下一阶段接线。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

PROTOCOL = "rustacat.machine/1"

SYSTEM_PROMPT = (
    "你是机器执行器：只输出任务要求的格式，不寒暄不解释不用代码块，"
    "只调用允许的工具，不编造；失败按约定错误码输出。"
)

FORMATS = ("json", "line", "diff")

ERROR_CODES = (
    "ERR_PARSE", "ERR_SCHEMA", "ERR_SCOPE", "ERR_CTX",
    "ERR_TIMEOUT", "ERR_LLM", "ERR_STEPS", "ERR_INTERNAL",
)

SCHEMA_KEYWORDS = (
    "type", "required", "properties", "items", "enum", "const",
    "additionalProperties",
)

GATES = {
    "no_web": ["web_search", "web_read", "context7_search"],
    "no_shell": ["run_shell", "shell_session", "ssh_exec", "browser_check"],
    "no_vision": ["view_image"],
}

TASK_SCHEMA = {
    "type": "object",
    "required": ["task"],
    "properties": {
        "protocol": {"type": "string", "const": PROTOCOL},
        "task": {"type": "string"},
        "input": {"type": "string"},
        "allowed_files": {"type": "array", "items": {"type": "string"}},
        "allowed_fields": {"type": "array", "items": {"type": "string"}},
        "acceptance": {"type": "string"},
        "tools": {"type": "array", "items": {"type": "string"}},
    },
    "additionalProperties": False,
}


class MachineError(Exception):
    """机器协议错误: 错误码 + 消息。"""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    @property
    def exit_code(self) -> int:
        if self.code in ("ERR_PARSE", "ERR_SCHEMA", "ERR_SCOPE"):
            return 2
        if self.code in ("ERR_CTX", "ERR_TIMEOUT"):
            return 3
        return 1

    # 便捷构造器
    @classmethod
    def parse(cls, msg: str) -> "MachineError":
        return cls("ERR_PARSE", msg)

    @classmethod
    def schema(cls, msg: str) -> "MachineError":
        return cls("ERR_SCHEMA", msg)

    @classmethod
    def scope(cls, msg: str) -> "MachineError":
        return cls("ERR_SCOPE", msg)

    @classmethod
    def context(cls, msg: str) -> "MachineError":
        return cls("ERR_CTX", msg)

    @classmethod
    def timeout(cls, msg: str) -> "MachineError":
        return cls("ERR_TIMEOUT", msg)

    @classmethod
    def llm(cls, msg: str) -> "MachineError":
        return cls("ERR_LLM", msg)

    @classmethod
    def steps(cls, msg: str) -> "MachineError":
        return cls("ERR_STEPS", msg)

    @classmethod
    def internal(cls, msg: str) -> "MachineError":
        return cls("ERR_INTERNAL", msg)


@dataclass
class TaskInput:
    protocol: Optional[str] = None
    task: str = ""
    input: Optional[str] = None
    allowed_files: list = field(default_factory=list)
    allowed_fields: list = field(default_factory=list)
    acceptance: Optional[str] = None
    tools: list = field(default_factory=list)


def _parse_str_array(val: Any, name: str) -> list:
    if not isinstance(val, list):
        raise MachineError.parse(f"{name} 必须是字符串数组")
    out = []
    for item in val:
        if not isinstance(item, str):
            raise MachineError.parse(f"{name} 的元素必须是字符串")
        out.append(item)
    return out


def parse_task(text: str) -> TaskInput:
    """解析任务 JSON 文档（只解析结构，语义校验在 validate_task）。"""
    try:
        val = json.loads(text)
    except Exception as exc:
        raise MachineError.parse(f"任务 JSON 解析失败: {exc}") from exc
    if not isinstance(val, dict):
        raise MachineError.parse("任务文档必须是 JSON 对象")
    task = TaskInput()
    for key, v in val.items():
        if key == "protocol":
            if not isinstance(v, str):
                raise MachineError.parse("protocol 必须是字符串")
            if v != PROTOCOL:
                raise MachineError.parse(
                    f"protocol 不匹配: 期望 {PROTOCOL}, 得到 {v}")
            task.protocol = v
        elif key == "task":
            if not isinstance(v, str):
                raise MachineError.parse("task 必须是字符串")
            if not v.strip():
                raise MachineError.parse("task 不能为空")
            task.task = v
        elif key == "input":
            if not isinstance(v, str):
                raise MachineError.parse("input 必须是字符串")
            task.input = v
        elif key == "allowed_files":
            task.allowed_files = _parse_str_array(v, "allowed_files")
        elif key == "allowed_fields":
            task.allowed_fields = _parse_str_array(v, "allowed_fields")
        elif key == "acceptance":
            if not isinstance(v, str):
                raise MachineError.parse("acceptance 必须是字符串")
            task.acceptance = v
        elif key == "tools":
            task.tools = _parse_str_array(v, "tools")
        else:
            raise MachineError.parse(f"任务文档含未知字段: {key}")
    if not task.task.strip():
        raise MachineError.parse("缺少必填字段 task")
    return task


def validate_task(task: TaskInput) -> None:
    """语义校验: task 非空；写工具需要非空 allowed_files。"""
    if not task.task.strip():
        raise MachineError.parse("task 不能为空")
    if any(t in ("write_file", "edit_file") for t in task.tools) \
            and not task.allowed_files:
        raise MachineError.parse(
            "tools 含 write_file/edit_file 时必须提供非空 allowed_files")


def parse_format(value) -> str:
    """解析输出格式: None/空 -> json；json/line/diff 原样（小写化）。"""
    if value is None:
        return "json"
    if not isinstance(value, str):
        raise MachineError.parse("输出格式必须是字符串")
    v = value.strip().lower()
    if v in ("", "json"):
        return "json"
    if v in ("line", "diff"):
        return v
    raise MachineError.parse(f"未知输出格式: {value} (可选 json/line/diff)")


def build_user_prompt(task: TaskInput, fmt: str, schema=None) -> str:
    """组装用户消息（固定段落，不注入记忆/技能/时间）。"""
    parts = [f"TASK: {task.task.strip()}"]
    if task.input and task.input.strip():
        parts.append("INPUT:\n" + task.input.rstrip())
    if task.allowed_files or task.allowed_fields:
        scope = "SCOPE:"
        if task.allowed_files:
            scope += " allowed_files=" + ",".join(task.allowed_files)
        if task.allowed_fields:
            scope += " allowed_fields=" + ",".join(task.allowed_fields)
        parts.append(scope)
    if task.acceptance and task.acceptance.strip():
        parts.append("ACCEPT: " + task.acceptance.strip())
    parts.append(f"OUTPUT: {fmt}")
    if fmt == "json":
        parts.append("格式要求: 只输出一个合法 JSON 值, 不要代码块, 不要多余文字。")
    elif fmt == "line":
        parts.append("格式要求: 只输出一行纯文本, 不含换行。")
    else:
        parts.append("格式要求: 只输出 unified diff, 含 --- /+++ /@@ 行, 不要代码块和解释。")
    if schema is not None:
        import json as _json
        parts.append("SCHEMA: " + _json.dumps(
            schema, ensure_ascii=False, separators=(",", ":")))
    if task.allowed_fields:
        parts.append("JSON 顶层对象（或顶层数组里的对象）只允许 SCOPE 里的字段")
    if task.allowed_files:
        parts.append("只允许修改 SCOPE 里的文件")
    return "\n".join(parts) + "\n"


def _strip_code_fence(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        rest = t[3:]
        for lang in ("json", "diff"):
            if rest.startswith(lang):
                rest = rest[len(lang):]
                break
        if rest.startswith("\n"):
            rest = rest[1:]
        end = rest.rfind("```")
        if end != -1:
            rest = rest[:end]
        return rest.strip()
    return t


def _escape_line(s: str) -> str:
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        else:
            out.append(ch)
    return "".join(out)


def _type_ok(value, t: str) -> bool:
    if t == "string":
        return isinstance(value, str)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "boolean":
        return isinstance(value, bool)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    if t == "null":
        return value is None
    return True


def validate_schema(value, schema, path: str = "$") -> None:
    """子集 schema 校验: type/required/properties/items/enum/const/additionalProperties。"""
    if not isinstance(schema, dict):
        return
    t = schema.get("type")
    if t is not None:
        types = [t] if isinstance(t, str) else (
            [x for x in t if isinstance(x, str)] if isinstance(t, list) else [])
        if types and not any(_type_ok(value, x) for x in types):
            raise MachineError.schema(f"{path}: 类型不符, 期望 {types}")
    if "enum" in schema and isinstance(schema["enum"], list):
        if not any(schema["enum"].__contains__(value) for _ in (0,)):
            if value not in schema["enum"]:
                raise MachineError.schema(f"{path}: 值不在 enum 内: {value!r}")
    if "const" in schema and schema["const"] != value:
        raise MachineError.schema(f"{path}: 值不等于 const: {schema['const']!r}")
    if isinstance(value, dict):
        req = schema.get("required")
        if isinstance(req, list):
            for r in req:
                if isinstance(r, str) and r not in value:
                    raise MachineError.schema(f"{path}: 缺少必填字段 {r}")
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, sub in props.items():
                if key in value:
                    validate_schema(value[key], sub, f"{path}.{key}")
        if schema.get("additionalProperties") is False:
            if isinstance(props, dict):
                for key in value:
                    if key not in props:
                        raise MachineError.schema(f"{path}: 不允许的额外字段 {key}")
            elif value:
                key = next(iter(value))
                raise MachineError.schema(f"{path}: 不允许的额外字段 {key}")
    elif isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                validate_schema(item, items, f"{path}[{i}]")


def _check_allowed_fields(value, allowed_fields) -> None:
    if not allowed_fields:
        return

    def check(obj):
        for key in obj:
            if key not in allowed_fields:
                raise MachineError.scope(
                    f"输出字段越权: {key} (不在 allowed_fields 内)")

    if isinstance(value, dict):
        check(value)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                check(item)


def format_success(text: str, fmt: str, schema=None,
                   allowed_fields=None, allowed_files=None) -> str:
    """校验并规范化成功输出；返回最终 stdout 内容。"""
    text = _strip_code_fence(text)
    if fmt == "json":
        try:
            val = json.loads(text.strip())
        except Exception as exc:
            raise MachineError.parse(f"模型输出不是合法 JSON: {exc}") from exc
        if schema is not None:
            validate_schema(val, schema)
        _check_allowed_fields(val, allowed_fields or [])
        return json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    if fmt == "line":
        line = text.strip()
        if not line:
            raise MachineError.parse("line 格式要求非空单行输出")
        return "OK\t" + _escape_line(line)
    # diff
    if "\n--- " not in text and not text.startswith("--- "):
        raise MachineError.parse("diff 格式缺少 --- 文件头")
    if "\n+++ " not in text and not text.startswith("+++ "):
        raise MachineError.parse("diff 格式缺少 +++ 文件头")
    if "@@ " not in text:
        raise MachineError.parse("diff 格式缺少 @@ 块头")
    allowed = allowed_files or []
    for path in _diff_paths(text):
        if not _path_allowed(path, allowed):
            raise MachineError.scope(
                f"diff 路径越权: {path} (不在 allowed_files 内)")
    return text


def format_error(err: "MachineError", fmt: str) -> str:
    """失败输出协议。"""
    if fmt == "json":
        return json.dumps({"ok": False, "error": err.code,
                           "message": err.message},
                          ensure_ascii=False, separators=(",", ":"))
    return f"FAIL\t{err.code}\t{_escape_line(err.message)}"


def classify_run_error(message: str) -> "MachineError":
    """运行错误分类。"""
    lower = message.lower()
    if "err_scope" in lower or "scope" in lower:
        return MachineError.scope(message)
    if "超时" in message or "timeout" in lower or "timed out" in lower:
        return MachineError.timeout(message)
    if "context" in lower or "上下文" in message or "ctx" in lower:
        return MachineError.context(message)
    if "最大步数" in message or "max steps" in lower or "steps" in lower:
        return MachineError.steps(message)
    return MachineError.llm(message)


def _diff_paths(text: str):
    out = []
    for line in text.splitlines():
        if line.startswith("--- ") or line.startswith("+++ "):
            rest = line[4:]
            path = rest.split("\t", 1)[0].strip()
            for prefix in ("a/", "b/"):
                if path.startswith(prefix):
                    path = path[len(prefix):]
            if path and path != "/dev/null":
                out.append(path)
    return out


def _normalize_path(p: str) -> str:
    parts = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
        else:
            parts.append(seg)
    joined = "/".join(parts)
    return "/" + joined if p.startswith("/") else joined


def _path_allowed(path: str, allowed_files) -> bool:
    if not allowed_files:
        return True
    norm = _normalize_path(path)
    for a in allowed_files:
        a = _normalize_path(a)
        if norm == a or norm.startswith(a.rstrip("/") + "/"):
            return True
    return False


def protocol_info() -> dict:
    """协议信息（供 --protocol 输出）。"""
    from .version import VERSION as ACAT_VERSION
    from . import tools as _tools
    from .skills import all_skill_specs
    names = [t["function"]["name"] for t in _tools.BASE_TOOLS]
    names += [t["function"]["name"] for t in all_skill_specs()]
    return {
        "protocol": PROTOCOL,
        "acat": ACAT_VERSION,
        "implementation": "acat-py",
        "formats": list(FORMATS),
        "task_schema": TASK_SCHEMA,
        "tools": names,
        "tools_note": "tools 缺省为空数组；含 write_file/edit_file 时 allowed_files 不能为空",
        "gates": GATES,
        "schema_keywords": list(SCHEMA_KEYWORDS),
        "errors": list(ERROR_CODES),
        "exit_codes": {
            "0": "success",
            "1": "ERR_LLM/ERR_STEPS/ERR_INTERNAL",
            "2": "ERR_PARSE/ERR_SCHEMA/ERR_SCOPE",
            "3": "ERR_CTX/ERR_TIMEOUT",
        },
        "output": {
            "json": "紧凑单行 JSON; 失败 {\"ok\":false,\"error\":...,\"message\":...}",
            "line": "OK\\t<text> / FAIL\\tERR_...\\t<message>",
            "diff": "unified diff 原样输出 / FAIL 行",
        },
        "system_prompt": SYSTEM_PROMPT,
        "constrained_output": "--constrained 用 response_format 约束 JSON 输出（需模型服务支持，仅 format=json）",
    }


def protocol_info_json() -> str:
    return json.dumps(protocol_info(), ensure_ascii=False,
                      separators=(",", ":"))


def _parse_tool_arguments(raw):
    """容错解析小模型产出的工具参数; 解析失败返回 None。

    与 cli.py 的同名函数逻辑一致（独立实现，避免 import cli 造成循环）。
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
    import ast
    for candidate in candidates:
        try:
            value = ast.literal_eval(candidate)
        except (ValueError, SyntaxError, TypeError, MemoryError):
            continue
        if isinstance(value, dict):
            return {str(k): v for k, v in value.items()}
    return None


def available_tool_names(cfg) -> set:
    """当前配置下可用的工具名集合（按 web/shell/vision 开关裁剪）。"""
    from . import tools as _tools
    saved = getattr(cfg, "_active_skills", None)
    saved_allowlist = getattr(cfg, "_tool_allowlist", None)
    try:
        cfg._active_skills = None
        cfg._tool_allowlist = None
        names = {spec["function"]["name"] for spec in _tools.tool_specs(cfg)}
    finally:
        cfg._active_skills = saved
        cfg._tool_allowlist = saved_allowlist
    if not getattr(cfg, "web", True):
        names -= {"web_search", "web_read", "context7_search"}
    if not getattr(cfg, "allow_shell", True):
        names -= {"run_shell", "shell_session", "ssh_exec", "browser_check"}
    if not getattr(cfg, "vision", True):
        names -= {"view_image"}
    return names


def resolve_tool_allowlist(task, cfg) -> set:
    """task.tools 为空返回空集合；否则校验每个名字都可用。"""
    tools = getattr(task, "tools", None) or []
    if not tools:
        return set()
    available = available_tool_names(cfg)
    for name in tools:
        if name not in available:
            raise MachineError.parse(
                f"未知工具: {name} (可用: {', '.join(sorted(available))})")
    return set(tools)


def tool_scope_ok(root, tool_name: str, tool_args, allowed_files) -> bool:
    """write_file/edit_file 的路径必须在 allowed_files 内。"""
    if tool_name not in ("write_file", "edit_file"):
        return True
    from . import tools as _tools
    args = _tools._normalize_args(tool_name, tool_args)
    if not isinstance(args, dict):
        return True
    path = args.get("path")
    if not path:
        return True  # 让工具自己报缺参
    try:
        resolved = _tools.safe_path(root, path)
    except ValueError:
        return False
    if not allowed_files:
        return False
    for allowed in allowed_files:
        try:
            a = _tools.safe_path(root, allowed)
        except ValueError:
            continue
        if resolved == a or resolved.startswith(a.rstrip("/") + "/"):
            return True
    return False


def run_machine(args) -> int:
    """打手模式运行入口: 在已 resolve profile/keys 的 args 上运行。"""
    import sys

    from . import llm
    from . import tools as _tools

    fmt = "json"
    schema = None
    task = None
    try:
        fmt = parse_format(args.format)
        # schema 文件
        if getattr(args, "schema", None):
            if fmt != "json":
                raise MachineError.parse("--schema 仅支持 format=json")
            try:
                with open(args.schema, "r", encoding="utf-8") as fh:
                    schema = json.load(fh)
            except MachineError:
                raise
            except Exception as exc:
                raise MachineError.parse(f"读取 schema 文件失败: {exc}") from exc
            if not isinstance(schema, dict):
                raise MachineError.parse("schema 必须是 JSON 对象")
        # constrained
        if getattr(args, "constrained", False):
            if fmt != "json":
                raise MachineError.parse("--constrained 仅支持 format=json")
            if schema is not None:
                args._response_format = {
                    "type": "json_schema",
                    "json_schema": {"name": "acat_output", "schema": schema},
                }
            else:
                args._response_format = {"type": "json_object"}
        # 任务
        if getattr(args, "task", None) is not None:
            task = TaskInput(task=args.task)
        else:
            text = sys.stdin.read()
            if not text.strip():
                raise MachineError.parse("任务为空: 请提供任务参数或 stdin 输入")
            task = parse_task(text)
        validate_task(task)
        # allowlist
        allowlist = resolve_tool_allowlist(task, args)
        args._tool_allowlist = allowlist
        args._active_skills = None
        args.auto_tools = False
        args._recalled_lessons = ""
        args._recalled_skills = ""
        args.stream = False
        if "reasoning" not in (getattr(args, "_explicit", None) or ()):
            args.reasoning = ""
        _tools.reset_conversation_state(args)
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(task, fmt, schema)},
        ]
        for step in range(1, args.max_steps + 1):
            try:
                msg = llm.chat(messages, args, step=step,
                               max_tokens=args.max_tokens,
                               tools=bool(allowlist), stream=False,
                               label=f"打手模式 · 第 {step} 步")
            except RuntimeError as exc:
                raise classify_run_error(str(exc)) from exc
            content = msg.get("content") or ""
            calls = msg.get("tool_calls") or []
            if not calls:
                out = format_success(content, fmt, schema,
                                     task.allowed_fields, task.allowed_files)
                print(out)
                return 0
            messages.append({"role": "assistant", "content": content,
                             "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                name = fn.get("name", "")
                raw_args = fn.get("arguments") or "{}"
                if getattr(args, "show_tools", False):
                    print(f"[tool] {name} {str(raw_args)[:120]}",
                          file=sys.stderr)
                fargs = _parse_tool_arguments(raw_args)
                if fargs is None:
                    messages.append({"role": "tool",
                                     "tool_call_id": c.get("id", ""),
                                     "content": "错误: 工具参数不是合法 JSON 对象; "
                                                f"请只发送 JSON, 原文: {str(raw_args)[:160]}"})
                    continue
                if name not in allowlist:
                    raise MachineError.scope(
                        f"工具 {name} 不在允许列表内 (允许: "
                        f"{', '.join(sorted(allowlist)) or '无'})")
                if name in ("write_file", "edit_file") and not tool_scope_ok(
                        args.root, name, fargs, task.allowed_files):
                    raise MachineError.scope(
                        f"工具 {name} 的路径越权 (allowed_files: "
                        f"{', '.join(task.allowed_files)})")
                try:
                    result = _tools.execute(name, fargs, args)
                except Exception as exc:  # noqa: BLE001
                    result = f"工具执行失败: {exc}"
                messages.append({"role": "tool",
                                 "tool_call_id": c.get("id", ""),
                                 "content": result})
        raise MachineError.steps("达到最大步数上限")
    except MachineError as err:
        print(format_error(err, fmt))
        print(f"[machine] {err.code}: {err.message}", file=sys.stderr)
        return err.exit_code
    except Exception as exc:  # noqa: BLE001
        err = MachineError.internal(str(exc))
        print(format_error(err, fmt))
        print(f"[machine] {err.code}: {err.message}", file=sys.stderr)
        return err.exit_code
