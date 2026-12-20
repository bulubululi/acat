"""搜索后端公共 HTTP 层：重试、退避、Retry-After、响应大小和错误解析。"""
from __future__ import annotations

import http.client
import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

TIMEOUT = 15  # 单次请求超时（秒）：各搜索后端实测响应 8~22s，8s 太紧
MAX_BYTES = 2 * 1024 * 1024
MAX_ATTEMPTS = 2
RETRY_DELAYS = (0.5,)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER = 10.0


def error_detail(data, limit: int = 300) -> str:
    """从错误 JSON/文本中提取简短说明。"""
    if isinstance(data, (bytes, bytearray)):
        try:
            data = json.loads(data.decode("utf-8", "replace"))
        except (json.JSONDecodeError, TypeError):
            return data.decode("utf-8", "replace")[:limit]
    if isinstance(data, dict):
        detail = (data.get("message") or data.get("error") or data.get("detail")
                  or data.get("error_code") or "")
        if isinstance(detail, dict):
            detail = detail.get("message") or detail
        return str(detail)[:limit]
    return str(data)[:limit]


def _retry_after(headers) -> float:
    if not headers:
        return 0.0
    value = headers.get("Retry-After")
    if not value:
        return 0.0
    text = str(value).strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0.0
    if math.isnan(seconds):
        return 0.0
    return max(0.0, min(float(seconds), MAX_RETRY_AFTER))


def _backoff(attempt: int) -> float:
    return RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]


def request_json(
    url: str,
    payload=None,
    headers=None,
    provider: str = "",
    *,
    method: str = "POST",
    timeout: float = TIMEOUT,
    max_bytes: int = MAX_BYTES,
    error_messages=None,
    error_prefix: str = "",
    request_id_header: str = "",
):
    """返回 (raw_bytes, error)。对 429/5xx/网络异常做有限重试。"""
    method = method.upper()
    request_headers = dict(headers or {})
    data = None
    if method == "POST":
        data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    messages = error_messages or {}
    last_error = ""

    for attempt in range(MAX_ATTEMPTS):
        req = urllib.request.Request(
            url, data=data, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(max_bytes), None
        except urllib.error.HTTPError as e:
            body = b""
            try:
                body = e.read(2000)
            except Exception:
                pass
            detail = error_detail(body)
            request_id = ""
            if request_id_header and e.headers:
                request_id = str(e.headers.get(request_id_header) or "")
            retryable = e.code in RETRY_STATUSES
            if retryable and attempt + 1 < MAX_ATTEMPTS:
                time.sleep(_retry_after(e.headers) or _backoff(attempt))
                continue
            message = messages.get(e.code)
            if message is None:
                message = f"{error_prefix}{provider} HTTP {e.code}"
                if detail:
                    message += f": {detail}"
            if request_id:
                message += f"（request_id={request_id}）"
            last_error = message
            return None, message
        except (urllib.error.URLError, TimeoutError, OSError,
                http.client.HTTPException) as e:
            last_error = f"{error_prefix}{provider} 连接失败: {type(e).__name__}: {e}"
            if attempt + 1 < MAX_ATTEMPTS:
                time.sleep(_backoff(attempt))
                continue
            return None, last_error
    return None, last_error
