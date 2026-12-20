"""工具输出全文索引。

``tools._cap()`` 把超长输出的完整原文落盘到 ``{temp_root}/acat_tool_logs/``，
同时在这里写入 ``tool_index.db``（SQLite FTS5），供 ``search_tool_log`` 技能
按关键词取回片段，避免模型把整份日志读进上下文。
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

INDEX_FILENAME = "tool_index.db"
LOG_DIRNAME = "acat_tool_logs"
MAX_INDEX_CHARS = 4_000_000
SNIPPET_TOKENS = 16
DEFAULT_LIMIT = 5
MAX_LIMIT = 20
# 三字符以下的查询无法用 FTS5 trigram 索引命中，改走 LIKE。
TRIGRAM_MIN_CHARS = 3


def log_dir(cfg) -> str:
    return os.path.join(cfg.temp_root, LOG_DIRNAME)


def index_path(cfg) -> str:
    return os.path.join(log_dir(cfg), INDEX_FILENAME)


def _connect(cfg) -> sqlite3.Connection:
    path = index_path(cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS tool_outputs USING fts5("
        "content, path UNINDEXED, tool UNINDEXED, root UNINDEXED, "
        "created UNINDEXED, tokenize='trigram')"
    )
    return conn


def index_output(cfg, log_path: str, tool: str, text: str) -> bool:
    """把一份落盘的完整输出写入索引；失败返回 False，不影响调用方。"""
    if not text or not log_path:
        return False
    body = text if len(text) <= MAX_INDEX_CHARS else text[:MAX_INDEX_CHARS]
    conn = None
    try:
        conn = _connect(cfg)
        with conn:
            # path 每次落盘都是新文件；先查再删，重复索引同一 path 时才真正删除
            exists = conn.execute(
                "SELECT 1 FROM tool_outputs WHERE path = ? LIMIT 1",
                (log_path,)).fetchone()
            if exists:
                conn.execute("DELETE FROM tool_outputs WHERE path = ?",
                             (log_path,))
            conn.execute(
                "INSERT INTO tool_outputs(content, path, tool, root, created) "
                "VALUES (?, ?, ?, ?, ?)",
                (body, log_path, tool or "", getattr(cfg, "root", "") or "",
                 time.strftime("%Y-%m-%d %H:%M:%S")),
            )
        return True
    except (sqlite3.Error, OSError):
        return False
    finally:
        if conn is not None:
            conn.close()


def _terms(query: str) -> list[str]:
    return [term for term in query.split() if term]


def _fts_query(terms: list[str]) -> str:
    quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
    return " OR ".join(quoted)


def _usable_for_trigram(terms: list[str]) -> bool:
    return bool(terms) and all(
        len(term) >= TRIGRAM_MIN_CHARS for term in terms)


def _first_line(content: str, terms: list[str]) -> int:
    """定位行号：用出现次数最少的词定位，避免 'line' 这种高频词干扰。"""
    lowered = content.lower()
    rarest = None
    rarest_index = -1
    rarest_count = None
    for term in terms:
        index = lowered.find(term.lower())
        if index < 0:
            continue
        count = lowered.count(term.lower())
        if rarest_count is None or count < rarest_count:
            rarest, rarest_index, rarest_count = term, index, count
    if rarest is None:
        return 1
    return content.count("\n", 0, rarest_index) + 1


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _like_snippet(content: str, terms: list[str]) -> str:
    lowered = content.lower()
    best = None
    term = ""
    for candidate in terms:
        index = lowered.find(candidate.lower())
        if index >= 0 and (best is None or index < best):
            best = index
            term = candidate
    if best is None:
        return _compact(content[:240]) + "…"
    start = max(0, best - 120)
    end = min(len(content), best + len(term) + 120)
    head = "…" if start > 0 else ""
    tail = "…" if end < len(content) else ""
    return (_compact(head + content[start:best]) + ">>>" + term + "<<<"
            + _compact(content[best + len(term):end]) + tail)


def search(cfg, query: str, limit: int = DEFAULT_LIMIT,
           path_filter: str = ""):
    """返回 (命中列表, 总数)；每条命中含 path/tool/created/line/snippet。"""
    query = (query or "").strip()
    terms = _terms(query)
    if not terms:
        return [], 0
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    path = index_path(cfg)
    if not os.path.isfile(path):
        return [], 0
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        root = getattr(cfg, "root", "") or ""
        filters = ["root = ?"]
        params: list = [root]
        if path_filter:
            # FTS5 的 UNINDEXED 列上 LIKE 不可用，改用 instr 做子串过滤。
            filters.append("instr(path, ?) > 0")
            params.append(path_filter)
        where = " AND ".join(filters)
        if _usable_for_trigram(terms):
            match = _fts_query(terms)
            total = conn.execute(
                f"SELECT COUNT(*) FROM tool_outputs "
                f"WHERE tool_outputs MATCH ? AND {where}",
                [match, *params]).fetchone()[0]
            rows = conn.execute(
                f"SELECT path, tool, created, content, "
                f"snippet(tool_outputs, 0, '>>>', '<<<', '…', "
                f"{SNIPPET_TOKENS}) FROM tool_outputs "
                f"WHERE tool_outputs MATCH ? AND {where} "
                f"ORDER BY rank LIMIT ?",
                [match, *params, limit]).fetchall()
            results = [{
                "path": row[0], "tool": row[1], "created": row[2],
                "line": _first_line(row[3] or "", terms),
                "snippet": _compact(row[4]),
            } for row in rows]
            return results, total
        like_clause = " OR ".join("content LIKE ?" for _ in terms)
        like_params = [f"%{term}%" for term in terms]
        total = conn.execute(
            f"SELECT COUNT(*) FROM tool_outputs "
            f"WHERE ({like_clause}) AND {where}",
            [*like_params, *params]).fetchone()[0]
        rows = conn.execute(
            f"SELECT path, tool, created, content FROM tool_outputs "
            f"WHERE ({like_clause}) AND {where} "
            f"ORDER BY rowid DESC LIMIT ?",
            [*like_params, *params, limit]).fetchall()
        results = [{
            "path": row[0], "tool": row[1], "created": row[2],
            "line": _first_line(row[3] or "", terms),
            "snippet": _like_snippet(row[3] or "", terms),
        } for row in rows]
        return results, total
    finally:
        conn.close()
