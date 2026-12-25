"""模型请求：HTTP 重试、SSE 流式解析、上下文估算与历史压缩。"""
from __future__ import annotations

import http.client
import json
import random
import re
import time
import urllib.error
import urllib.request

from .tools import tool_specs
from .ui import _log, _MarkdownStream, _ui

DEFAULT_KEEP_TURNS = 2
DEFAULT_SUMMARY_MAX_TOKENS = 2048
DEFAULT_SUMMARY_MESSAGE_CHARS = 1500
DEFAULT_SUMMARY_INPUT_CHARS = 12000
SUMMARY_MARK = "【更早对话摘要】"
SINGLE_TURN_TAIL = 8  # 单次任务模式压缩时保留的最近消息条数
REMINDER_MARK = "【系统提醒】"
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 字符→token 的粗略系数（CJK 字符与其它字符分别计）；仅在服务端未返回
# usage 时用于估算，可在 cfg 上用 approx_cjk_ratio / approx_other_chars_per_token 覆盖。
DEFAULT_CJK_TOKENS_PER_CHAR = 0.9
DEFAULT_OTHER_CHARS_PER_TOKEN = 3.5


def _headers(cfg) -> dict:
    headers = {"Content-Type": "application/json"}
    if getattr(cfg, "api_key", ""):
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    return headers


def _message_text(m, include_tools=True) -> str:
    """把一条消息转成用于估算和摘要的纯文本。"""
    parts = []
    content = m.get("content") or ""
    if not isinstance(content, str):
        content = str(content)
    if content:
        parts.append(content)
    if include_tools:
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            parts.append(f"[调用 {fn.get('name', '')}: {fn.get('arguments', '')}]")
    return "\n".join(parts)


def _approx_tokens(text: str, cfg=None) -> int:
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    cjk_ratio = getattr(cfg, "approx_cjk_ratio", None)
    if not isinstance(cjk_ratio, (int, float)) or cjk_ratio <= 0:
        cjk_ratio = DEFAULT_CJK_TOKENS_PER_CHAR
    other_ratio = getattr(cfg, "approx_other_chars_per_token", None)
    if not isinstance(other_ratio, (int, float)) or other_ratio <= 0:
        other_ratio = DEFAULT_OTHER_CHARS_PER_TOKEN
    return max(1, int(cjk * cjk_ratio + other / other_ratio))


def _format_usage_lines(usage, context, elapsed=None) -> list:
    """把一次请求的用量拆成最多 3 行（/status 展示用）：用量、缓存、上下文。"""
    if not isinstance(usage, dict):
        return []
    p = usage.get("prompt_tokens")
    c = usage.get("completion_tokens")
    t = usage.get("total_tokens")
    if p is None and c is None and t is None:
        return []
    try:
        p = int(p or 0)
        c = int(c or 0)
        t = int(t if t is not None else p + c)
    except (TypeError, ValueError):
        return []
    lines = [f"tokens: in {p:,} + out {c:,} = {t:,}"]
    if elapsed and elapsed > 0 and c > 0:
        lines[0] += f" | {c / elapsed:.1f} t/s"
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached:
        try:
            cached = int(cached)
            cache_text = f"缓存 {cached:,}"
            if p > 0:
                ratio = min(100.0, max(0.0, cached * 100.0 / p))
                cache_text += f" / {ratio:.1f}%"
            lines.append(cache_text)
        except (TypeError, ValueError):
            pass
    if context and context > 0:
        left = max(0, context - t)
        lines.append(
            f"上下文 {context:,}, 剩 {left:,} ({left * 100.0 / context:.1f}%)")
    return lines


def _format_usage(usage, context, elapsed=None) -> str:
    """单行版用量（底栏主段）：tokens 总数 | 速度（缓存%） | 上下文剩余%。"""
    if not isinstance(usage, dict):
        return ""
    p = usage.get("prompt_tokens")
    c = usage.get("completion_tokens")
    t = usage.get("total_tokens")
    if p is None and c is None and t is None:
        return ""
    try:
        p = int(p or 0)
        c = int(c or 0)
        t = int(t if t is not None else p + c)
    except (TypeError, ValueError):
        return ""
    parts = [f"tokens: {t:,}"]
    speed = ""
    if elapsed and elapsed > 0 and c > 0:
        speed = f"{c / elapsed:.1f} t/s"
    cache_ratio = None
    details = usage.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if cached:
        try:
            cached = int(cached)
            if p > 0:
                cache_ratio = min(100.0, max(0.0, cached * 100.0 / p))
        except (TypeError, ValueError):
            pass
    if speed and cache_ratio is not None:
        parts.append(f"{speed}（缓存 {cache_ratio:.1f}%）")
    elif speed:
        parts.append(speed)
    elif cache_ratio is not None:
        parts.append(f"缓存 {cache_ratio:.1f}%")
    if context and context > 0:
        left = max(0, context - t)
        parts.append(f"上下文 {left * 100.0 / context:.1f}%")
    return " | ".join(parts)


def _api_base(url: str) -> str:
    for suffix in ("/chat/completions", "/chat"):
        if url.endswith(suffix):
            return url[:-len(suffix)]
    return ""


def _probe_context(cfg) -> int:
    """尝试从 OpenAI 兼容的 /models 读取上下文长度；失败返回 0。"""
    base = _api_base(cfg.url)
    if not base:
        return 0
    try:
        req = urllib.request.Request(base + "/models", headers=_headers(cfg))
        with urllib.request.urlopen(req, timeout=min(cfg.timeout, 3)) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:
            pass
        _log(cfg, f"上下文探测: /models 返回 HTTP {e.code}，无法得知上下文长度（可用 --context 手动指定）")
        return 0
    except Exception as e:
        _log(cfg, f"上下文探测失败: {type(e).__name__}: {e}（可用 --context 手动指定）")
        return 0
    items = data.get("data") if isinstance(data, dict) else None
    item = {}
    if isinstance(items, list) and items:
        for it in items:
            if isinstance(it, dict) and it.get("id") == cfg.model:
                item = it
                break
        if not item and isinstance(items[0], dict):
            item = items[0]
    value = None
    for source in (item, data if isinstance(data, dict) else {}):
        if not isinstance(source, dict):
            continue
        value = (source.get("context_length") or source.get("max_context_length")
                 or source.get("max_model_len") or source.get("context_window"))
        if value is None and isinstance(source.get("meta"), dict):
            value = source["meta"].get("n_ctx")
        if value:
            break
    try:
        value = int(value)
    except (TypeError, ValueError):
        _log(cfg, "上下文探测: /models 返回里没有可识别的上下文长度字段（可用 --context 手动指定）")
        return 0
    return max(0, value)


def _retry_budget(cfg, current: int, msg: dict) -> int:
    budget = min(current * 2, cfg.max_tokens_cap)
    if getattr(cfg, "context", 0):
        usage = msg.get("_usage") or {}
        try:
            prompt = int(usage.get("prompt_tokens") or 0)
        except (TypeError, ValueError):
            prompt = 0
        if prompt:
            room = cfg.context - prompt - 512
            if room > 0:
                budget = min(budget, room)
    return budget


def _context_estimate(messages, cfg):
    usage = getattr(cfg, "_last_usage", None)
    sent_len = getattr(cfg, "_last_sent_len", None)
    if isinstance(usage, dict) and isinstance(sent_len, int) and sent_len >= 0:
        try:
            prompt = int(usage.get("prompt_tokens") or 0)
            completion = int(usage.get("completion_tokens") or 0)
        except (TypeError, ValueError):
            prompt = completion = 0
        if prompt or completion:
            # 紧跟请求之后的 assistant 已计入 completion_tokens
            start = sent_len + 1
            if start > len(messages):
                return prompt + completion
            extra = sum(_approx_tokens(_message_text(m), cfg) for m in messages[start:])
            return prompt + completion + extra
    cache = getattr(cfg, "_ctx_cache", None)
    if isinstance(cache, dict):
        count = cache.get("count", -1)
        prefix = cache.get("prefix")
        if (isinstance(count, int) and isinstance(prefix, tuple)
                and len(prefix) == count and 0 <= count <= len(messages)
                and all(messages[i] is prefix[i] for i in range(count))):
            total = int(cache.get("tokens", 0))
            for m in messages[count:]:
                total += _approx_tokens(_message_text(m), cfg)
            cfg._ctx_cache = {
                "count": len(messages), "tokens": total,
                "prefix": tuple(messages),
            }
            return total
    total = sum(_approx_tokens(_message_text(m), cfg) for m in messages)
    cfg._ctx_cache = {
        "count": len(messages), "tokens": total,
        "prefix": tuple(messages),
    }
    return total


def _reset_context_stats(cfg) -> None:
    cfg._last_usage = None
    cfg._last_sent_len = None
    cfg._last_elapsed = None
    cfg._ctx_cache = None


def _needs_compaction(messages, cfg) -> bool:
    ctx = getattr(cfg, "context", 0) or 0
    if not ctx or not getattr(cfg, "auto_compact", True):
        return False
    est = _context_estimate(messages, cfg)
    return est + cfg.max_tokens > ctx * cfg.compact_ratio


def _fit_max_tokens(messages, cfg, budget: int) -> int:
    """按已探测到的上下文上限收窄本次 max_tokens，避免小上下文模型直接报超限。"""
    ctx = getattr(cfg, "context", 0) or 0
    if ctx <= 0:
        return budget
    est = _context_estimate(messages, cfg)
    room = ctx - est - 512
    if room <= 0:
        return budget
    return min(budget, max(256, room))


SUMMARY_SYSTEM = "你负责压缩本地编程助手的对话历史，输出可继续工作的中文摘要。"
SUMMARY_INSTRUCTION = (
    "请把下面的对话历史压缩成一段简洁摘要，直接输出摘要正文，不要加标题或前缀。\n"
    "必须保留: 用户目标和约束、用户明确说过的偏好/习惯/环境配置（语言、风格、工具、"
    "包管理器、运行和测试命令、目录约定、禁止事项等长期有效的信息）、已修改或创建的"
    "文件路径、关键决定、未完成任务和下一步。\n"
    "与当前任务无关但长期有效的用户偏好也要保留，不能因为看起来不重要就省略。\n"
    "最近 2~3 次工具报错必须逐字保留原文(错误消息和失败命令), 不要改写或省略, "
    "后续工作要绕开这些坑。\n"
    "代码只保留必要片段，不要复述冗长工具输出，不要编造。\n\n"
)


def _is_summary_message(m) -> bool:
    return (m.get("role") == "user"
            and isinstance(m.get("content"), str)
            and m["content"].startswith(SUMMARY_MARK))


def _is_reminder_message(m) -> bool:
    """运行中注入的系统提醒不是真实用户轮次，压缩时不能算进 keep_turns。"""
    return (m.get("role") == "user"
            and isinstance(m.get("content"), str)
            and m["content"].startswith(REMINDER_MARK))


HANDOFF_SYSTEM = "你负责为本地编程助手生成交接报告，让新会话能独立继续未完成的工作。"
HANDOFF_INSTRUCTION = (
    "请把下面的对话历史写成一份交接报告，直接输出正文，不要加开场白。\n"
    "必须包含: 1) 用户目标与约束; 2) 用户偏好/习惯/环境配置(语言、风格、工具、"
    "包管理器、运行和测试命令、目录约定、禁止操作等，长期有效的要原样保留); "
    "3) 已完成的事(含改动文件路径与提交号); 4) 未完成的任务与下一步; "
    "5) 关键坑/注意事项。\n"
    "与当前任务无关但长期有效的用户偏好也要保留，不能因为看起来不重要就省略。\n"
    "代码只保留必要片段，不要复述冗长工具输出，不要编造。\n\n"
)


def _handoff_summary(messages, cfg):
    """生成整个会话的交接报告，返回 (summary, error)。"""
    body = [m for m in messages[1:] if not _is_summary_message(m)]
    if not body:
        return None, None
    summary_tokens = _summary_max_tokens(cfg)
    budget = _summary_input_budget(cfg, summary_tokens)
    transcript = _build_summary_transcript(body, budget)
    if not transcript.strip():
        return None, None
    payload_messages = [
        {"role": "system", "content": HANDOFF_SYSTEM},
        {"role": "user", "content": HANDOFF_INSTRUCTION + transcript},
    ]
    try:
        msg = chat(payload_messages, cfg, max_tokens=summary_tokens, tools=False,
                   stream=False, label="生成交接报告",
                   reasoning="none" if getattr(cfg, "reasoning", "") else "")
        summary = (msg.get("content") or "").strip()
    except RuntimeError as e:
        return None, str(e)
    if not summary:
        finish = msg.get("_finish_reason")
        return None, f"交接报告为空（finish_reason={finish or '未知'}）"
    return summary, None


def _summary_max_tokens(cfg) -> int:
    limit = DEFAULT_SUMMARY_MAX_TOKENS
    ctx = getattr(cfg, "context", 0) or 0
    if ctx:
        limit = min(limit, max(256, ctx // 4))
    return limit


def _summary_input_budget(cfg, summary_tokens: int) -> int:
    ctx = getattr(cfg, "context", 0) or 0
    budget = int((ctx - summary_tokens) * 0.7) if ctx else DEFAULT_SUMMARY_INPUT_CHARS
    budget = max(1500, min(24000, budget))
    return max(800, budget - len(SUMMARY_INSTRUCTION))


def _summary_block(m) -> str:
    role = m.get("role", "")
    label = {"user": "用户", "assistant": "助手", "tool": "工具结果"}.get(role, role)
    if _is_summary_message(m):
        label = "此前摘要"
    text = _message_text(m)
    if len(text) > DEFAULT_SUMMARY_MESSAGE_CHARS:
        text = text[:DEFAULT_SUMMARY_MESSAGE_CHARS] + "…(截断)"
    return f"[{label}] {text}"


def _build_summary_transcript(older, budget: int) -> str:
    previous = [m for m in older if _is_summary_message(m)]
    others = [m for m in older if not _is_summary_message(m)]
    chosen = []
    used = 0
    for m in previous:
        block = _summary_block(m)
        if used + len(block) > budget:
            block = block[:max(0, budget - used)]
        chosen.append(block)
        used += len(block)
        if used >= budget:
            break
    # 第一条用户消息常含语言/风格/工具等长期偏好，即使历史很长也优先保留，
    # 避免它被“只取最近消息”的规则挤掉。
    first_user = next((m for m in others if m.get("role") == "user"), None)
    if first_user is not None and used < budget:
        remaining = budget - used
        block = _summary_block(first_user)
        allow = max(200, remaining // 2)
        if len(block) > allow:
            block = block[:allow] + "\n…(首条消息因长度截断)"
        chosen.append(block)
        used += len(block)
    tail = []
    skipped = 0
    for m in reversed(others):
        if m is first_user:
            continue
        remaining = budget - used
        if remaining <= 100:
            skipped += 1
            continue
        block = _summary_block(m)
        if len(block) > remaining:
            tail.append(block[:remaining] + "\n…(更早内容因长度省略)")
            skipped += 1
            break
        tail.append(block)
        used += len(block)
    head = "\n".join(reversed(tail))
    parts = chosen + ([head] if head else [])
    if skipped:
        parts.append(f"[另有 {skipped} 条更早消息因长度未纳入]")
    return "\n".join(parts)


def _compact_history(messages, cfg, keep_turns: int):
    """把较早的完整轮次折叠成摘要；就地修改 messages。

    真实用户轮次不到 keep_turns 时，若存在 /n 注入的交接摘要且它相对上下文
    占比过高，也允许先压缩摘要本身（保留全部真实轮次），避免小上下文模型
    在头几轮里“轮次不够就放弃压缩”。
    """
    if not messages:
        return False, None
    user_idxs = [i for i, m in enumerate(messages)
                 if i > 0 and m.get("role") == "user"
                 and not _is_summary_message(m)
                 and not _is_reminder_message(m)]
    summary_only = False
    # 批处理/单次任务模式：整段只有 1 条用户消息（任务本身），
    # 按轮次保留永远等于“全保留”，必须按“保留头尾、压缩中间”处理。
    batch_mode = (len(user_idxs) <= 1 and (not user_idxs or user_idxs[0] == 1))
    if batch_mode:
        # 保留 system + 任务消息，压缩 messages[2:] 中除最近 tail 条之外的部分
        cut = max(2, len(messages) - SINGLE_TURN_TAIL)
        # 摘要消息角色是 user，切点不能落在 tool 结果上（tool 必须以 assistant tool_calls 开头）
        while cut < len(messages) and messages[cut].get("role") == "tool":
            cut += 1
        older = messages[2:cut]
        if not older:
            return False, None
    elif len(user_idxs) <= keep_turns:
        summary_idxs = [i for i in range(1, len(messages))
                        if _is_summary_message(messages[i])]
        if not summary_idxs:
            return False, None
        cut = user_idxs[0] if user_idxs else len(messages)
        older = messages[1:cut]
        if not older:
            return False, None
        if not any(_is_summary_message(m) for m in older):
            return False, None
        summary_only = True
    else:
        cut = user_idxs[-keep_turns]
        older = messages[1:cut]
        if not older:
            return False, None
    if summary_only:
        current_tokens = sum(_approx_tokens(_message_text(m), cfg) for m in older)
        ctx = getattr(cfg, "context", 0) or 0
        if ctx:
            # 摘要超过上下文 12% 才值得再压一次；压到 8% 以下后停止，避免每步重复调用模型
            if current_tokens <= max(384, int(ctx * 0.12)):
                return False, None
            summary_tokens = min(_summary_max_tokens(cfg),
                                 max(192, int(ctx * 0.08)))
        else:
            summary_tokens = min(_summary_max_tokens(cfg),
                                 max(192, current_tokens // 2))
        if summary_tokens >= current_tokens:
            return False, None
        instruction = (SUMMARY_INSTRUCTION
                       + "这次输入本身已经是摘要，请输出更短的版本。\n\n")
    else:
        instruction = SUMMARY_INSTRUCTION
        summary_tokens = _summary_max_tokens(cfg)
    budget = _summary_input_budget(cfg, summary_tokens)
    transcript = _build_summary_transcript(older, budget)
    if not transcript.strip():
        return False, None
    payload_messages = [
        {"role": "system", "content": SUMMARY_SYSTEM},
        {"role": "user", "content": instruction + transcript},
    ]
    try:
        msg = chat(payload_messages, cfg, max_tokens=summary_tokens, tools=False,
                   stream=False, label="压缩上下文",
                   reasoning="none" if getattr(cfg, "reasoning", "") else "")
        summary = (msg.get("content") or "").strip()
    except RuntimeError as e:
        return False, f"压缩失败: {e}"
    if not summary:
        finish = msg.get("_finish_reason")
        return False, f"压缩失败: 摘要为空（finish_reason={finish or '未知'}）"
    if batch_mode:
        # 保留 system 和首条任务消息，摘要插在其后
        messages[:] = ([messages[0], messages[1],
                        {"role": "user", "content": SUMMARY_MARK + "\n" + summary}]
                       + messages[cut:])
    else:
        messages[:] = ([messages[0],
                        {"role": "user", "content": SUMMARY_MARK + "\n" + summary}]
                       + messages[cut:])
    _reset_context_stats(cfg)
    if summary_only:
        before = sum(len(m.get("content") or "") for m in older)
        return True, (f"已压缩交接摘要（{before}→{len(summary)} 字符），"
                      f"保留 {len(user_idxs)} 轮对话")
    return True, (f"已压缩 {len(older)} 条旧消息为摘要（{len(summary)} 字符），"
                  f"保留最近 {keep_turns} 轮")

def _retry_delay(attempt: int) -> float:
    return min(2 ** attempt, 8) * random.uniform(0.7, 1.3)


def _request_with_retry(cfg, attempt, state=None):
    """执行一次模型 HTTP 请求；按同一策略重试并返回 attempt() 的结果。"""
    attempts = max(0, cfg.retries) + 1
    last_err = "未知错误"
    for i in range(attempts):
        try:
            return attempt()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:500]
            try:
                e.close()
            except Exception:
                pass
            last_err = f"HTTP {e.code}: {detail}"
            if e.code not in (408, 409, 425, 429) and e.code < 500:
                break
        except ValueError as e:
            last_err = f"{type(e).__name__}: {e}"
            # JSON 截断可能由网络中断造成，可重试；其余 ValueError 多为参数/代码问题，重试无意义
            if not isinstance(e, json.JSONDecodeError):
                break
        except (urllib.error.URLError, TimeoutError, OSError,
                http.client.HTTPException) as e:
            last_err = f"{type(e).__name__}: {e}"
        except RuntimeError as e:
            last_err = str(e)
            if state is not None and state.get("printed"):
                break
        if state is not None and state.get("printed"):
            break
        if i + 1 < attempts:
            delay = _retry_delay(i)
            _log(cfg, f"[重试] 模型请求失败 ({last_err}), {delay:.1f}s 后重试...")
            time.sleep(delay)
    raise RuntimeError(last_err)


def _post_json(payload: dict, cfg) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = _headers(cfg)

    def attempt():
        req = urllib.request.Request(cfg.url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=cfg.timeout) as r:
            return json.load(r)

    return _request_with_retry(cfg, attempt)


def _message_from_response(data: dict) -> dict:
    """从非流式响应 JSON 中提取 assistant 消息。"""
    try:
        choice = data["choices"][0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise TypeError("message 不是对象")
    except (KeyError, IndexError, TypeError):
        raise RuntimeError(
            f"模型响应格式异常: {json.dumps(data, ensure_ascii=False)[:300]}")
    message = dict(message)
    message["_finish_reason"] = choice.get("finish_reason")
    message["_usage"] = data.get("usage")
    return message


def _iter_sse_data(resp):
    """按 SSE 规范把事件累积成 data 字符串；支持一个事件多行 data:。"""
    data_lines = []
    for raw in resp:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line.strip():                      # 空行分隔事件
            if data_lines:
                yield "\n".join(data_lines)
                data_lines = []
            continue
        if line.startswith(":"):                  # keep-alive 注释
            continue
        if not line.startswith("data:"):
            continue
        value = line[5:]
        value = value.removeprefix(" ")
        data_lines.append(value)
    if data_lines:
        yield "\n".join(data_lines)


def _parse_sse(resp, cfg, label: str, state=None, step=None,
               show_header=False) -> dict:
    """解析 SSE 流式响应, 返回 assistant 消息。

    TTY 下边收边按行做 Markdown 排版输出, 非 TTY 下只累积, 由 run_turn 正常输出。
    TTY 下推理内容直接显示在当前屏幕, 内容/工具调用开始前按行清除;
    非 TTY 或用 --hide-reasoning 隐藏时只更新等待动画文字。
    state["printed"] 记录是否已经向屏幕输出过内容, 用于避免中断后重试重复输出。
    """
    ui = _ui(cfg)
    content_parts = []
    reasoning_chars = 0
    tool_calls = {}          # index -> 累积中的 tool_call
    finish = None
    usage = None
    shown = False            # 是否已经看到过正文
    printed = False          # 是否已实时打印过正文
    reasoning_active = False
    reasoning_tried = False
    output_started = False
    renderer = None
    prefix_printed = False
    ends_newline = True
    sp = ui.thinking(label)
    sp.__enter__()
    spinner_stopped = False

    def stop_spinner():
        nonlocal spinner_stopped
        if not spinner_stopped:
            spinner_stopped = True
            sp.__exit__(None, None, None)

    def stop_reasoning():
        nonlocal reasoning_active
        if reasoning_active:
            reasoning_active = False
            ui.reasoning_end()

    def show_reasoning(text):
        nonlocal reasoning_active, reasoning_tried
        if output_started or not getattr(cfg, "show_reasoning", False):
            return False
        if not reasoning_tried:
            reasoning_tried = True
            if ui.reasoning_capable():
                stop_spinner()
                if ui.reasoning_begin():
                    reasoning_active = True
        if reasoning_active:
            ui.reasoning_write(text)
            return True
        return False

    try:
        for data_str in _iter_sse_data(resp):
            if data_str.strip() == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("usage"):
                usage = chunk["usage"]
            choices = chunk.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            if choice.get("finish_reason"):
                finish = choice["finish_reason"]
            delta = choice.get("delta") or {}
            rc = delta.get("reasoning_content") or delta.get("reasoning")
            if rc and not output_started:
                prev = reasoning_chars
                reasoning_chars += len(rc)
                if not show_reasoning(rc):
                    if prev == 0:
                        sp.label = "推理中"
                    elif prev // 200 != reasoning_chars // 200:
                        sp.label = f"推理中 · 已 {reasoning_chars} 字"
            c = delta.get("content")
            if c:
                if not output_started:
                    output_started = True
                    stop_reasoning()
                if not shown:
                    stop_spinner()
                    shown = True
                if ui.rich:
                    if renderer is None:
                        renderer = _MarkdownStream(ui)
                        # rich 按块渲染时，首个块可能还在缓冲中；只要收到
                        # 正文就视为已经开始输出，避免中途失败后重试造成重复。
                        if state is not None:
                            state["printed"] = True
                    out = renderer.feed(c)
                    if out:
                        if not prefix_printed:
                            prefix_printed = True
                            ui.print_rule()
                            if show_header and step is not None:
                                print(ui.paint(f"✻ 完成 [{step}]", ui.BOLD,
                                               ui.GREEN), flush=True)
                        print(out, end="", flush=True)
                        ends_newline = out.endswith("\n")
                        printed = True
                        if state is not None:
                            state["printed"] = True
                content_parts.append(c)
            for tc in delta.get("tool_calls") or []:
                if not output_started:
                    output_started = True
                    stop_reasoning()
                idx = tc.get("index")
                if idx is None:
                    idx = len(tool_calls)
                slot = tool_calls.setdefault(idx, {
                    "id": "", "type": "function",
                    "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
    finally:
        stop_reasoning()
        if renderer is not None:
            tail = renderer.finish()
            if tail:
                if not prefix_printed:
                    prefix_printed = True
                    ui.print_rule()
                    if show_header and step is not None:
                        print(ui.paint(f"✻ 完成 [{step}]", ui.BOLD,
                                       ui.GREEN), flush=True)
                print(tail, end="", flush=True)
                ends_newline = tail.endswith("\n")
                printed = True
                if state is not None:
                    state["printed"] = True
        if printed:
            if not ends_newline:
                print()
            ui.print_rule()
        stop_spinner()

    if not content_parts and not tool_calls and finish is None:
        raise RuntimeError("流式响应中断: 未收到任何内容")
    message = {"content": "".join(content_parts),
               "_finish_reason": finish,
               "_streamed": printed,
               "_usage": usage}
    if tool_calls:
        message["tool_calls"] = [tool_calls[i] for i in sorted(tool_calls)]
    return message


def chat(messages, cfg, step=None, max_tokens=None, tools=True, stream=None,
         label=None, reasoning=None, show_header=False) -> dict:
    budget = cfg.max_tokens if max_tokens is None else max_tokens
    payload = {
        "model": cfg.model,
        "messages": messages,
        "max_tokens": budget,
        "temperature": 0.2,
    }
    if tools:
        specs = tool_specs(cfg)
        if specs:
            payload["tools"] = specs
            payload["tool_choice"] = "auto"
    response_format = getattr(cfg, "_response_format", None)
    if response_format is not None:
        payload["response_format"] = response_format
    reasoning_value = cfg.reasoning if reasoning is None else reasoning
    if reasoning_value:
        payload["reasoning_effort"] = reasoning_value
    stream_flag = bool(getattr(cfg, "stream", True)) if stream is None else bool(stream)
    payload["stream"] = stream_flag
    if stream_flag:
        payload["stream_options"] = {"include_usage": True}
    if label is None:
        label = f"等待模型响应 · 第 {step} 步" if step else "等待模型响应"
    started = time.monotonic()

    if not stream_flag:
        with _ui(cfg).thinking(label):
            data = _post_json(payload, cfg)
        message = _message_from_response(data)
        message["_elapsed"] = time.monotonic() - started
        return message

    # 流式: 正文一旦开始显示就不能重试(会重复输出), 只在收到内容前重试
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = _headers(cfg)
    state = {"printed": False}

    def attempt():
        req = urllib.request.Request(cfg.url, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=cfg.timeout) as resp:
            if resp.headers.get_content_type() == "text/event-stream":
                return _parse_sse(resp, cfg, label, state=state, step=step,
                                  show_header=show_header)
            data = json.load(resp)
        return _message_from_response(data)

    message = _request_with_retry(cfg, attempt, state=state)
    message["_elapsed"] = time.monotonic() - started
    return message
