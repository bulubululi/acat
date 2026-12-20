#!/usr/bin/env python3
"""acat 自测：只用标准库，用 mock HTTP 服务，不访问真实模型。

运行:
  python3 test_agent.py
"""
import contextlib
import http.client
import io
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AGENT_PATH = os.path.join(BASE_DIR, "acat")
if not os.path.exists(AGENT_PATH):
    AGENT_PATH = os.path.join(BASE_DIR, "agent")
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from agent import cli as _cli, input as _input_mod, llm as _llm, session as _session, tools as _tools, ui as _ui  # noqa: E402
from agent import skills as _skills  # noqa: E402
from agent import machine as _machine  # noqa: E402
from agent import profile as _profile  # noqa: E402
from agent import memory as _memory  # noqa: E402
from agent import tool_index as _tool_index  # noqa: E402
from agent.skills import browser_check as _browser  # noqa: E402
from agent.skills import context7 as _context7  # noqa: E402
from agent.skills import ssh_exec as _ssh  # noqa: E402
from agent.skills import web_read as _web_read, web_search as _web_search  # noqa: E402
from agent.skills import _firecrawl_search as _fc_search  # noqa: E402
from agent.skills import _http_search  # noqa: E402
from agent.skills import _source_quality  # noqa: E402
from agent.skills import _tavily_search as _tav_search  # noqa: E402


class _AgentModules:
    """测试沿用 agent.<name> 写法，按需转发到拆包后的四个模块。"""

    def __getattr__(self, name):
        for module in (_cli, _input_mod, _llm, _session, _tools, _ui):
            if hasattr(module, name):
                return getattr(module, name)
        raise AttributeError(name)


agent = _AgentModules()


class SSE:
    """mock 服务端返回的原始 SSE 响应。"""

    def __init__(self, text):
        self.text = text

    def data(self) -> bytes:
        if isinstance(self.text, bytes):
            return self.text
        return self.text.encode("utf-8")


class MockModelServer:
    """记录请求并按队列返回响应的本地 HTTP 服务。"""

    def __init__(self, responses=(), models=None):
        self.responses = list(responses)
        self.models = models
        self.requests = []
        self.request_headers = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, data, content_type):
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path.endswith("/models") and outer.models is not None:
                    data = json.dumps(outer.models, ensure_ascii=False).encode("utf-8")
                    self._send(200, data, "application/json")
                else:
                    self._send(404, b'{"error":"not found"}', "application/json")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    body = {"_raw": raw.decode("utf-8", "replace")}
                with outer._lock:
                    outer.requests.append(body)
                    outer.request_headers.append(
                        {k.lower(): v for k, v in self.headers.items()})
                    if outer.responses:
                        item = outer.responses.pop(0)
                    else:
                        item = (500, {"error": "no more responses"})
                if isinstance(item, tuple):
                    status, payload = item
                else:
                    status, payload = 200, item
                if isinstance(payload, SSE):
                    self._send(status, payload.data(), "text/event-stream")
                elif isinstance(payload, bytes):
                    self._send(status, payload, "application/json")
                else:
                    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self._send(status, data, "application/json")

            def log_message(self, fmt, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1/chat/completions"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


class MockWebServer:
    """极简网页 mock；responder(method, path, body) 返回 (status, headers, data)。"""

    def __init__(self, responder):
        self.requests = []
        self.responder = responder
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append({
                    "method": self.command, "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body})
                status, headers, data = outer.responder(
                    self.command, self.path, body)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _handle
            do_POST = _handle

            def log_message(self, fmt, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)


def make_usage(prompt_tokens, completion_tokens, cached_tokens=None):
    data = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }
    if cached_tokens is not None:
        data["prompt_tokens_details"] = {"cached_tokens": cached_tokens}
    return data


def completion(message, finish="stop", usage_obj=None):
    payload = {"choices": [{"message": message, "finish_reason": finish}]}
    if usage_obj is not None:
        payload["usage"] = usage_obj
    return payload


def final(content, finish="stop", usage_obj=None):
    return completion({"role": "assistant", "content": content}, finish, usage_obj)


def tool_response(*specs, finish="tool_calls"):
    calls = []
    for index, (name, arguments) in enumerate(specs, 1):
        raw = arguments if isinstance(arguments, str) else json.dumps(
            arguments, ensure_ascii=False)
        calls.append({"id": f"call_{index}", "type": "function",
                      "function": {"name": name, "arguments": raw}})
    return completion({"role": "assistant", "content": "", "tool_calls": calls},
                      finish)


def sse_events(*events):
    parts = []
    for event in events:
        if event == "[DONE]":
            parts.append("data: [DONE]\n\n")
        else:
            parts.append("data: " + json.dumps(event, ensure_ascii=False) + "\n\n")
    return SSE("".join(parts))


def sse_text(content, finish="stop", usage_obj=None, split=3):
    events = []
    for i in range(0, len(content), split):
        events.append({"choices": [{"delta": {"content": content[i:i + split]},
                                    "finish_reason": None}]})
    events.append({"choices": [{"delta": {}, "finish_reason": finish}]})
    if usage_obj is not None:
        events.append({"choices": [], "usage": usage_obj})
    events.append("[DONE]")
    return sse_events(*events)


def sse_reasoning_content(reasoning, content, finish="stop", usage_obj=None):
    events = []
    for i in range(0, len(reasoning), 4):
        events.append({"choices": [{"delta": {"reasoning_content": reasoning[i:i + 4]},
                                    "finish_reason": None}]})
    for i in range(0, len(content), 3):
        events.append({"choices": [{"delta": {"content": content[i:i + 3]},
                                    "finish_reason": None}]})
    events.append({"choices": [{"delta": {}, "finish_reason": finish}]})
    if usage_obj is not None:
        events.append({"choices": [], "usage": usage_obj})
    events.append("[DONE]")
    return sse_events(*events)


def sse_tool_calls(specs, finish="tool_calls", usage_obj=None):
    first = []
    second = []
    for index, spec in enumerate(specs):
        if len(spec) == 3:
            name, arguments, call_id = spec
        else:
            name, arguments = spec
            call_id = f"call_{index + 1}"
        raw = arguments if isinstance(arguments, str) else json.dumps(
            arguments, ensure_ascii=False)
        first.append({"index": index, "id": call_id, "type": "function",
                      "function": {"name": name, "arguments": ""}})
        second.append({"index": index, "function": {"arguments": raw}})
    events = [
        {"choices": [{"delta": {"tool_calls": first}, "finish_reason": None}]},
        {"choices": [{"delta": {"tool_calls": second}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": finish}]},
    ]
    if usage_obj is not None:
        events.append({"choices": [], "usage": usage_obj})
    events.append("[DONE]")
    return sse_events(*events)


@contextlib.contextmanager
def captured():
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(self.root)
        self.temp_root = os.path.join(self.tmp, "temp")
        os.makedirs(self.temp_root)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        # 测试默认不读取真实的 ~/.Agent/profile.md，避免用户画像影响断言
        old_profile = os.environ.get("ACAT_PROFILE")
        os.environ["ACAT_PROFILE"] = os.path.join(self.tmp, "profile.md")

        def restore_profile():
            if old_profile is None:
                os.environ.pop("ACAT_PROFILE", None)
            else:
                os.environ["ACAT_PROFILE"] = old_profile

        self.addCleanup(restore_profile)
        # 测试同样隔离 memory.md（项目导航）
        old_memory = os.environ.get("ACAT_MEMORY")
        os.environ["ACAT_MEMORY"] = os.path.join(self.tmp, "memory.md")

        def restore_memory():
            if old_memory is None:
                os.environ.pop("ACAT_MEMORY", None)
            else:
                os.environ["ACAT_MEMORY"] = old_memory

        self.addCleanup(restore_memory)

    def cfg(self, url="http://127.0.0.1:9/v1/chat/completions", stream=False,
            **overrides):
        argv = ["-r", self.root, "--url", url, "--retries", "0",
                "--no-color", "--no-spinner", "--no-searxng",
                "--search-read-top", "0", "--tavily-api-key", "",
                "--firecrawl-api-key", ""]
        if not stream:
            argv.append("--no-stream")
        args = agent.parse_args(argv)
        args.root = os.path.realpath(self.root)
        args.temp_root = os.path.realpath(self.temp_root)
        for key, value in overrides.items():
            setattr(args, key, value)
        if "auto_save" not in overrides:
            args.auto_save = False
        # 避免测试运行在真实终端时，Markdown/流式行为随环境变化
        args.ui.rich = False
        return args

    def server(self, *responses, models=None):
        srv = MockModelServer(responses, models=models)
        self.addCleanup(srv.close)
        return srv

    def web_server(self, responder):
        srv = MockWebServer(responder)
        self.addCleanup(srv.close)
        return srv

    def run_cli(self, *args, input_text=None, env=None, timeout=30):
        return subprocess.run(
            [sys.executable, AGENT_PATH, *args], input=input_text, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            env=env)


class FileToolTests(AgentTestCase):
    def test_safe_path(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "secret.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        os.symlink(outside, os.path.join(self.root, "escape"))
        sibling = os.path.join(self.tmp, "root2")
        os.makedirs(sibling)
        with open(os.path.join(sibling, "file.txt"), "w", encoding="utf-8") as f:
            f.write("x")

        self.assertEqual(agent.safe_path(self.root, "."),
                         os.path.realpath(self.root))
        with self.assertRaises(ValueError):
            agent.safe_path(self.root, "escape/secret.txt")
        with self.assertRaises(ValueError):
            agent.safe_path(self.root, "../outside/secret.txt")
        with self.assertRaises(ValueError):
            agent.safe_path(self.root, "../root2/file.txt")
        self.assertEqual(
            agent.safe_path(self.root, os.path.join(self.temp_root, "x.txt"),
                            (self.temp_root,)),
            os.path.realpath(os.path.join(self.temp_root, "x.txt")))
        # root=/ 时不应因为拼接出 // 而误判越界
        agent.safe_path("/", "etc/hosts")

    def test_read_file(self):
        with open(os.path.join(self.root, "lines.txt"), "w", encoding="utf-8") as f:
            f.write("L1\nL2\nL3\nL4\n")
        with open(os.path.join(self.root, "bin.dat"), "wb") as f:
            f.write(b"a\x00b")
        open(os.path.join(self.root, "empty.txt"), "w").close()
        os.makedirs(os.path.join(self.root, "subdir"))
        cfg = self.cfg()

        out = agent.execute("read_file", {"path": "lines.txt", "offset": 2,
                                         "limit": 2}, cfg)
        self.assertTrue(out.startswith("L2\nL3\n"))
        self.assertIn("共 4 行", out)
        self.assertIn("offset=4", out)

        out = agent.execute("read_file", {"path": "lines.txt", "offset": 3,
                                         "limit": 2}, cfg)
        self.assertEqual(out, "L3\nL4\n")
        out = agent.execute("read_file", {"path": "lines.txt", "offset": 5}, cfg)
        self.assertIn("超出文件行数", out)
        out = agent.execute("read_file", {"path": "bin.dat"}, cfg)
        self.assertIn("二进制", out)
        out = agent.execute("read_file", {"path": "empty.txt"}, cfg)
        self.assertEqual(out, "(空文件)")
        out = agent.execute("read_file", {"path": "subdir"}, cfg)
        self.assertIn("不是文件", out)
        out = agent.execute("read_file", {}, cfg)
        self.assertIn("缺少 path", out)

        with open(os.path.join(self.root, "wide.txt"), "w", encoding="utf-8") as f:
            f.write("abcdef\nnext\n")
        cfg.max_chars = 5
        out = agent.execute("read_file", {"path": "wide.txt", "limit": 1}, cfg)
        self.assertIn("第 1 行超过字符上限", out)
        self.assertTrue(out.startswith("abcde"))

    def test_tool_argument_aliases(self):
        with open(os.path.join(self.root, "aliases.txt"), "w",
                  encoding="utf-8") as f:
            f.write("hello\n")
        cfg = self.cfg()
        out = agent.execute("read_file", {"file_path": "aliases.txt"}, cfg)
        self.assertIn("hello", out)
        out = agent.execute("edit_file", {"file": "aliases.txt", "old": "hello",
                                         "new": "world"}, cfg)
        self.assertIn("已替换 1 处", out)
        out = agent.execute("write_file", {"filename": "aliases2.txt",
                                           "content": "x"}, cfg)
        self.assertIn("已写入", out)
        # 标准参数已经给出时, 不会被别名覆盖
        out = agent.execute("read_file", {"path": "aliases.txt",
                                          "file_path": "missing.txt"}, cfg)
        self.assertIn("world", out)

    def test_string_booleans_are_parsed(self):
        with open(os.path.join(self.root, "b.txt"), "w", encoding="utf-8") as f:
            f.write("alpha\nalpha\nAlpha\n")
        cfg = self.cfg()
        out = agent.execute("grep", {"pattern": "alpha", "path": ".",
                                    "ignore_case": "false"}, cfg)
        self.assertNotIn("Alpha", out)
        out = agent.execute("grep", {"pattern": "alpha", "path": ".",
                                    "ignore_case": "true"}, cfg)
        self.assertIn("Alpha", out)
        agent.execute("read_file", {"path": "b.txt"}, cfg)
        out = agent.execute("edit_file", {"path": "b.txt", "old_string": "alpha",
                                         "new_string": "x",
                                         "replace_all": "false"}, cfg)
        self.assertIn("匹配到", out)

    def test_reset_conversation_state(self):
        cfg = self.cfg()
        cfg._last_read_path = "a.txt"
        cfg._edit_history = [("a",)]
        cfg._tool_guard = {"x": {"failed": 1}}
        cfg._sources = [{"id": "S1"}]
        cfg._search_index = {"https://example.com": {"title": "x"}}
        cfg._turn_source_ids = ["S1"]
        cfg._turn_web_used = True
        agent.reset_conversation_state(cfg)
        self.assertIsNone(cfg._last_read_path)
        self.assertIsNone(cfg._edit_history)
        self.assertIsNone(cfg._tool_guard)
        self.assertEqual(cfg._sources, [])
        self.assertEqual(cfg._search_index, {})
        self.assertEqual(cfg._turn_source_ids, [])
        self.assertFalse(cfg._turn_web_used)

    def test_loop_guard_repeated_and_alternating(self):
        cfg = self.cfg()
        agent.execute("list_dir", {"path": "."}, cfg)
        agent.execute("list_dir", {"path": "."}, cfg)
        out = agent.execute("list_dir", {"path": "."}, cfg)
        self.assertIn("检测到连续重复调用", out)

        agent.reset_tool_guard(cfg)
        agent.execute("list_dir", {"path": "."}, cfg)
        agent.execute("grep", {"pattern": "x", "path": "."}, cfg)
        agent.execute("list_dir", {"path": "."}, cfg)
        out = agent.execute("grep", {"pattern": "x", "path": "."}, cfg)
        self.assertIn("检测到循环调用", out)

    def test_write_file(self):
        cfg = self.cfg()
        out = agent.execute("write_file", {"path": "d/e/f.txt", "content": "hi"}, cfg)
        self.assertIn("已写入", out)
        with open(os.path.join(self.root, "d/e/f.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "hi")
        agent.execute("write_file", {"path": "d/e/f.txt", "content": "x"}, cfg)
        with open(os.path.join(self.root, "d/e/f.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "x")
        out = agent.execute("write_file", {"path": ".", "content": "x"}, cfg)
        self.assertIn("不能写入根目录", out)
        os.makedirs(os.path.join(self.root, "dir"))
        out = agent.execute("write_file", {"path": "dir", "content": "x"}, cfg)
        self.assertIn("目标是目录", out)
        target = os.path.join(self.temp_root, "note.txt")
        out = agent.execute("write_file", {"path": target, "content": "tmp"}, cfg)
        self.assertIn("已写入", out)
        outside = os.path.join(self.tmp, "outside.txt")
        out = agent.execute("write_file", {"path": outside, "content": "x"}, cfg)
        self.assertIn("已写入", out)
        with open(outside, encoding="utf-8") as f:
            self.assertEqual(f.read(), "x")

    def test_edit_file(self):
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as f:
            f.write("alpha\nbeta\nbeta\n")
        cfg = self.cfg()
        agent.execute("read_file", {"path": "a.txt"}, cfg)

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "alpha",
                                         "new_string": "ALPHA"}, cfg)
        self.assertIn("已替换 1 处", out)
        with open(os.path.join(self.root, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "ALPHA\nbeta\nbeta\n")

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "beta",
                                         "new_string": "B"}, cfg)
        self.assertIn("匹配到 2 处", out)
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("x\n")
        out = agent.execute("edit_file",
                            {"path": outside,
                             "old_string": "x", "new_string": "y"}, cfg)
        self.assertIn("先 read_file", out)

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "beta",
                                         "new_string": "B", "replace_all": True}, cfg)
        self.assertIn("已替换 2 处", out)
        with open(os.path.join(self.root, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "ALPHA\nB\nB\n")

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "missing",
                                         "new_string": "x"}, cfg)
        self.assertIn("未找到", out)
        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "",
                                         "new_string": "x"}, cfg)
        self.assertIn("非空字符串", out)
        out = agent.execute("edit_file", {"path": "nope.txt", "old_string": "x",
                                         "new_string": "y"}, cfg)
        self.assertIn("不是文件", out)
        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "ALPHA",
                                         "new_string": ""}, cfg)
        self.assertIn("已替换", out)

        with open(os.path.join(self.root, "crlf.txt"), "wb") as f:
            f.write(b"a\r\nb\r\n")
        agent.execute("read_file", {"path": "crlf.txt"}, cfg)
        agent.execute("edit_file", {"path": "crlf.txt", "old_string": "a",
                                   "new_string": "A"}, cfg)
        with open(os.path.join(self.root, "crlf.txt"), "rb") as f:
            self.assertEqual(f.read(), b"A\r\nb\r\n")

        with open(os.path.join(self.root, "bin.dat"), "wb") as f:
            f.write(b"a\x00b")
        out = agent.execute("edit_file", {"path": "bin.dat", "old_string": "a",
                                         "new_string": "z"}, cfg)
        self.assertIn("二进制", out)

    def test_edit_file_idempotent_and_hints(self):
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as f:
            f.write("alpha\nbeta\nbeta\n")
        cfg = self.cfg()
        agent.execute("read_file", {"path": "a.txt"}, cfg)
        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "alpha",
                                         "new_string": "ALPHA"}, cfg)
        self.assertIn("已替换 1 处", out)

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "alpha",
                                         "new_string": "ALPHA"}, cfg)
        self.assertIn("已应用过", out)
        self.assertNotIn("错误", out)

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "missing",
                                         "new_string": "ALPHA"}, cfg)
        self.assertIn("new_string 已存在", out)
        self.assertNotIn("错误", out)

        out = agent.execute("edit_file", {"path": "a.txt", "old_string": "beta",
                                         "new_string": "B"}, cfg)
        self.assertIn("匹配到 2 处", out)
        self.assertIn("行 2", out)

        out = agent.execute("edit_file", {"path": "a.txt",
                                         "old_string": "ALPHA\nbeta\nbeta\nbeta",
                                         "new_string": "x"}, cfg)
        self.assertIn("未找到", out)
        self.assertIn("共 3 行", out)
        self.assertIn("最接近现有内容", out)

        agent.execute("read_file", {"path": "a.txt"}, cfg)
        out = agent.execute("edit_file", {"old_string": "ALPHA", "new_string": "A"}, cfg)
        self.assertIn("缺少 path", out)
        self.assertIn("最近读取的文件: a.txt", out)
        self.assertIn('"old_string"', out)

    def test_read_before_edit_guard(self):
        with open(os.path.join(self.root, "guard.txt"), "w",
                  encoding="utf-8") as f:
            f.write("alpha\n")
        cfg = self.cfg()
        out = agent.execute("edit_file", {"path": "guard.txt",
                                         "old_string": "alpha",
                                         "new_string": "beta"}, cfg)
        self.assertIn("先 read_file", out)
        with open(os.path.join(self.root, "guard.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "alpha\n")
        agent.execute("read_file", {"path": "guard.txt"}, cfg)
        out = agent.execute("edit_file", {"path": "guard.txt",
                                         "old_string": "alpha",
                                         "new_string": "beta"}, cfg)
        self.assertIn("已替换", out)

        with open(os.path.join(self.root, "over.txt"), "w",
                  encoding="utf-8") as f:
            f.write("old\n")
        out = agent.execute("write_file", {"path": "over.txt",
                                          "content": "new\n"}, cfg)
        self.assertIn("先 read_file", out)
        agent.execute("read_file", {"path": "over.txt"}, cfg)
        out = agent.execute("write_file", {"path": "over.txt",
                                          "content": "new\n"}, cfg)
        self.assertIn("已写入", out)
        out = agent.execute("write_file", {"path": "brand-new.txt",
                                          "content": "x"}, cfg)
        self.assertIn("已写入", out)

    def test_edit_stale_detection(self):
        with open(os.path.join(self.root, "stale.txt"), "w",
                  encoding="utf-8") as f:
            f.write("hello\n")
        cfg = self.cfg()
        agent.execute("read_file", {"path": "stale.txt"}, cfg)
        with open(os.path.join(self.root, "stale.txt"), "w",
                  encoding="utf-8") as f:
            f.write("hello\nworld\n")
        out = agent.execute("edit_file", {"path": "stale.txt",
                                         "old_string": "hello",
                                         "new_string": "hi"}, cfg)
        self.assertIn("读取后已被修改", out)
        with open(os.path.join(self.root, "stale.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "hello\nworld\n")
        agent.execute("read_file", {"path": "stale.txt"}, cfg)
        out = agent.execute("edit_file", {"path": "stale.txt",
                                         "old_string": "hello",
                                         "new_string": "hi"}, cfg)
        self.assertIn("已替换", out)

    def test_batch_edit(self):
        with open(os.path.join(self.root, "batch.txt"), "w",
                  encoding="utf-8") as f:
            f.write("a\nb\nb\nc\n")
        cfg = self.cfg()
        agent.execute("read_file", {"path": "batch.txt"}, cfg)
        edits = [
            {"old_string": "a", "new_string": "A"},
            {"old_string": "b", "new_string": "B", "replace_all": True},
        ]
        out = agent.execute("edit_file", {"path": "batch.txt",
                                         "edits": edits}, cfg)
        self.assertIn("已应用 2 个编辑", out)
        with open(os.path.join(self.root, "batch.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "A\nB\nB\nc\n")

        # 批量编辑全部校验成功才写入
        edits = [
            {"old_string": "c", "new_string": "C"},
            {"old_string": "missing", "new_string": "X"},
        ]
        out = agent.execute("edit_file", {"path": "batch.txt",
                                         "edits": edits}, cfg)
        self.assertIn("第 2 个 edit 失败", out)
        with open(os.path.join(self.root, "batch.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "A\nB\nB\nc\n")

    def test_edit_file_rejects_non_utf8(self):
        raw = b"\xff\xfeabc\n"
        with open(os.path.join(self.root, "gbk.dat"), "wb") as f:
            f.write(raw)
        cfg = self.cfg()
        out = agent.execute("edit_file", {"path": "gbk.dat", "old_string": "abc",
                                         "new_string": "x"}, cfg)
        self.assertIn("不是 UTF-8", out)
        with open(os.path.join(self.root, "gbk.dat"), "rb") as f:
            self.assertEqual(f.read(), raw)

    def test_write_is_atomic_and_preserves_mode(self):
        cfg = self.cfg()
        target = os.path.join(self.root, "script.sh")
        with open(target, "w", encoding="utf-8") as f:
            f.write("echo old\n")
        os.chmod(target, 0o755)
        agent.execute("read_file", {"path": "script.sh"}, cfg)
        out = agent.execute("edit_file", {"path": "script.sh", "old_string": "old",
                                         "new_string": "new"}, cfg)
        self.assertIn("已替换", out)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o755)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "echo new\n")
        leftovers = [n for n in os.listdir(self.root)
                     if n.startswith(".agent-write-")]
        self.assertEqual(leftovers, [])

        with open(target, "w", encoding="utf-8") as f:
            f.write("keep\n")
        agent.execute("read_file", {"path": "script.sh"}, cfg)
        import unittest.mock as mock
        with mock.patch.object(_tools.os, "replace", side_effect=OSError("disk full")):
            out = agent.execute("write_file", {"path": "script.sh",
                                               "content": "broken\n"}, cfg)
        self.assertIn("写入失败", out)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), "keep\n")
        leftovers = [n for n in os.listdir(self.root)
                     if n.startswith(".agent-write-")]
        self.assertEqual(leftovers, [])

    def test_grep(self):
        os.makedirs(os.path.join(self.root, "src"))
        with open(os.path.join(self.root, "src", "a.py"), "w",
                  encoding="utf-8") as f:
            f.write("Alpha\nneedle one\nneedle two\n")
        with open(os.path.join(self.root, "src", "b.txt"), "w",
                  encoding="utf-8") as f:
            f.write("needle in txt\n")
        with open(os.path.join(self.root, "src", "bin.dat"), "wb") as f:
            f.write(b"needle\x00tail")
        os.makedirs(os.path.join(self.root, ".git"))
        with open(os.path.join(self.root, ".git", "config"), "w",
                  encoding="utf-8") as f:
            f.write("needle in git\n")
        cfg = self.cfg()

        out = agent.execute("grep", {"pattern": "needle", "include": "*.py"}, cfg)
        self.assertIn("src/a.py:2:needle one", out)
        self.assertIn("src/a.py:3:needle two", out)
        self.assertNotIn("b.txt", out)
        self.assertNotIn("bin.dat", out)
        self.assertNotIn(".git", out)

        out = agent.execute("grep", {"pattern": "NEEDLE", "path": "src",
                                    "ignore_case": True}, cfg)
        self.assertIn("needle one", out)
        self.assertIn("needle in txt", out)

        out = agent.execute("grep", {"pattern": "["}, cfg)
        self.assertIn("正则表达式无效", out)
        self.assertEqual(agent.execute("grep", {"pattern": "absent-xyz"}, cfg),
                         "无匹配结果")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "o.txt"), "w", encoding="utf-8") as f:
            f.write("needle outside\n")
        out = agent.execute("grep", {"pattern": "needle", "path": "../outside"}, cfg)
        self.assertIn("needle outside", out)

    def test_grep_context(self):
        os.makedirs(os.path.join(self.root, "src"))
        with open(os.path.join(self.root, "src", "a.py"), "w",
                  encoding="utf-8") as f:
            f.write("l1\nl2\nneedle here\nl4\nl5\n")
        cfg = self.cfg()
        out = agent.execute("grep", {"pattern": "needle", "context": 1}, cfg)
        self.assertIn("上下文模式", out)
        self.assertIn("src/a.py-2-l2", out)
        self.assertIn("src/a.py:3:needle here", out)
        self.assertIn("src/a.py-4-l4", out)
        out = agent.execute("grep", {"pattern": "needle"}, cfg)
        self.assertIn("src/a.py:3:needle here", out)
        self.assertNotIn("上下文模式", out)
        import unittest.mock as mock
        with mock.patch.object(_tools, "GREP_TIME_LIMIT", 0):
            out = agent.execute("grep", {"pattern": "needle"}, cfg)
        self.assertIn("搜索上限", out)

    def test_glob(self):
        for rel in ("src/a.py", "src/sub/b.py", "src/c.txt",
                    "node_modules/x.py"):
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("x")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "o.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        cfg = self.cfg()
        out = agent.execute("glob", {"pattern": "**/*.py"}, cfg)
        self.assertIn("src/a.py", out)
        self.assertIn("src/sub/b.py", out)
        self.assertNotIn("node_modules", out)
        self.assertNotIn("src/c.txt", out)
        self.assertEqual(
            agent.execute("glob", {"pattern": "**/*.rs"}, cfg), "无匹配文件")
        out = agent.execute("glob", {"pattern": "../outside/*.txt"}, cfg)
        self.assertIn("o.txt", out)
        import unittest.mock as mock
        with mock.patch.object(_tools, "GLOB_TIME_LIMIT", 0):
            out = agent.execute("glob", {"pattern": "**/*"}, cfg)
        self.assertIn("搜索上限", out)

    def test_duplicate_failure_guard(self):
        cfg = self.cfg()
        for _ in range(2):
            out = agent.execute("read_file", {"path": "missing.txt"}, cfg)
            self.assertIn("不是文件", out)
        out = agent.execute("read_file", {"path": "missing.txt"}, cfg)
        self.assertIn("已跳过执行", out)
        self.assertNotIn("不是文件", out)

        out = agent.execute("read_file", {"path": "other.txt"}, cfg)
        self.assertIn("不是文件", out)

        # 成功调用会把该 key 的失败计数清零
        for _ in range(2):
            out = agent.execute("write_file", {"path": "ok.txt", "content": "x"}, cfg)
            self.assertIn("已写入", out)

        # 非连续失败也累计: 失败→其他失败→回到同一失败
        for _ in range(2):
            out = agent.execute("read_file", {"path": "missing2.txt"}, cfg)
            self.assertIn("不是文件", out)
        out = agent.execute("write_file", {"path": "ok2.txt", "content": "x"}, cfg)
        self.assertIn("已写入", out)
        out = agent.execute("read_file", {"path": "missing2.txt"}, cfg)
        self.assertIn("已跳过执行", out)

    def test_list_dir(self):
        cfg = self.cfg()
        with open(os.path.join(self.root, "a.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        os.makedirs(os.path.join(self.root, "sub"))
        out = agent.execute("list_dir", {}, cfg)
        self.assertIn("a.txt", out)
        self.assertIn("sub/", out)
        os.makedirs(os.path.join(self.root, "empty"))
        out = agent.execute("list_dir", {"path": "empty"}, cfg)
        self.assertEqual(out, "(空目录)")
        out = agent.execute("list_dir", {"path": "a.txt"}, cfg)
        self.assertIn("不是目录", out)
        many = os.path.join(self.root, "many")
        os.makedirs(many)
        for i in range(205):
            open(os.path.join(many, f"f{i:03d}"), "w").close()
        out = agent.execute("list_dir", {"path": "many"}, cfg)
        self.assertIn("共 205 项", out)
        self.assertIn("仅显示前 200 项", out)

    def test_tools_and_system(self):
        cfg = self.cfg()
        names = [tool["function"]["name"] for tool in agent.tool_specs(cfg)]
        expected = ["list_dir", "read_file", "grep", "glob", "write_file",
                    "edit_file", "run_shell", "shell_session"]
        if _browser.available(cfg):
            expected.append("browser_check")
        expected += ["context7_search", "learn", "remember", "save_skill",
                     "search_tool_log", "ssh_exec", "web_read", "web_search"]
        self.assertEqual(names, expected)
        self.assertNotIn("view_image", names)
        self.assertIn("view_image",
                      [tool["function"]["name"] for tool in agent.TOOLS])
        text = agent.system_content(cfg)
        self.assertIn(cfg.root, text)
        self.assertIn(cfg.temp_root, text)
        self.assertIn("edit_file", text)
        self.assertIn("grep", text)
        self.assertIn("web_search", text)
        self.assertIn("据实报所改、已验与未验", text)
        self.assertIn("唯触所命", text)
        self.assertIn("acat", text)
        # system 跨轮稳定：当前时间和召回的踩坑经验由 turn_context 随用户消息注入
        self.assertNotIn("当前时间: ", text)
        cfg._recalled_lessons = "经验：改代码前先读文件"
        context = _cli.turn_context(cfg)
        self.assertIn("经验：改代码前先读文件", context)
        self.assertIn("当前时间: " + time.strftime("%Y-%m-%d %H:%M"), context)
        self.assertIn("未知工具: missing_tool",
                      agent.execute("missing_tool", {}, cfg))
        self.assertIn("可用工具", agent.execute("missing_tool", {}, cfg))
        self.assertIn("是否想调用 read_file",
                      agent.execute("read_files", {"path": "."}, cfg))


    def test_path_error_hints(self):
        cfg = self.cfg()
        os.makedirs(os.path.join(self.root, "src"))
        with open(os.path.join(self.root, "src", "app.py"), "w",
                  encoding="utf-8") as f:
            f.write("x")
        out = agent.execute("read_file", {"path": "src/foo/bar.py"}, cfg)
        self.assertIn("不是文件", out)
        self.assertIn(cfg.root, out)
        self.assertIn("src/里有: app.py", out)
        out = agent.execute("read_file", {"path": "src"}, cfg)
        self.assertIn("是目录", out)
        out = agent.execute("list_dir", {"path": "src/app.py"}, cfg)
        self.assertIn("不是目录", out)
        self.assertIn("是文件", out)
        for tool, args in (("grep", {"pattern": "x", "path": "nope"}),
                           ("glob", {"pattern": "*", "path": "nope"})):
            out = agent.execute(tool, args, cfg)
            self.assertIn("路径不存在", out)
            self.assertIn(cfg.root, out)
            self.assertIn("src/", out)

    def test_dangerous_command_reject(self):
        cfg = self.cfg(allow_shell=True)
        blocked = agent.execute("run_shell", {"cmd": "mkfs.ext4 /dev/sda1"}, cfg)
        self.assertIn("拒绝执行高危命令", blocked)
        blocked = agent.execute("run_shell", {"cmd": "rm -rf /Users/user/stuff"}, cfg)
        self.assertIn("拒绝递归删除", blocked)
        blocked = agent.execute("run_shell", {"cmd": "rm -r -f /Users/user/stuff"}, cfg)
        self.assertIn("拒绝递归删除", blocked)
        blocked = agent.execute("run_shell", {
            "cmd": "rm --recursive --force /Users/user/stuff"}, cfg)
        self.assertIn("拒绝递归删除", blocked)
        # 项目内相对路径与普通命令放行
        ok = agent.execute("run_shell", {"cmd": "echo hi > out.txt"}, cfg)
        self.assertTrue(ok.startswith("exit="))
        ok = agent.execute("run_shell", {"cmd": "rm -rf ./build"}, cfg)
        self.assertNotIn("拒绝递归删除", ok)

    def test_shell(self):
        cfg = self.cfg()
        out = agent.execute("run_shell", {"cmd": "printf 'out'; printf 'err' >&2"}, cfg)
        self.assertIn("exit=0", out)
        self.assertIn("out", out)
        self.assertIn("err", out)
        out = agent.execute("run_shell", {"cmd": "exit 3"}, cfg)
        self.assertTrue(out.startswith("exit=3"))

        cfg.allow_shell = False
        out = agent.execute("run_shell", {"cmd": "echo hi"}, cfg)
        self.assertIn("未启用 shell", out)
        cfg.allow_shell = True
        out = agent.execute("run_shell", {}, cfg)
        self.assertIn("缺少 cmd", out)

        cfg.max_output = 10
        out = agent.execute("run_shell", {"cmd": "printf '0123456789ABCDEF'"}, cfg)
        self.assertIn("已省略中间", out)

        cfg.shell_timeout = 1
        started = time.monotonic()
        out = agent.execute("run_shell", {"cmd": "sleep 10"}, cfg)
        self.assertIn("命令超时(1s)", out)
        self.assertLess(time.monotonic() - started, 6)

    def test_shell_background(self):
        cfg = self.cfg()
        out = agent.execute("run_shell", {
            "cmd": "printf bg-ok; sleep 0.05", "background": True}, cfg)
        self.assertIn("已后台启动 PID=", out)
        marker = "；日志: "
        start = out.index(marker) + len(marker)
        log_path = out[start:].split("\n", 1)[0].strip()
        self.assertIn("acat_bg_logs", log_path)
        deadline = time.time() + 3
        content = ""
        while time.time() < deadline:
            if os.path.exists(log_path):
                with open(log_path, encoding="utf-8", errors="replace") as f:
                    content = f.read()
                if "bg-ok" in content:
                    break
            time.sleep(0.05)
        self.assertIn("bg-ok", content)

        out = agent.execute("run_shell", {
            "cmd": "mkfs.ext4 /dev/sda1", "background": True}, cfg)
        self.assertIn("拒绝执行高危命令", out)
        out = agent.execute("run_shell", {
            "cmd": "gh auth refresh -h github.com -s delete_repo",
            "background": True}, cfg)
        self.assertIn("交互式命令不能后台执行", out)

    def test_shell_auto_yield_and_poll(self):
        cfg = self.cfg()
        out = agent.execute("run_shell", {
            "cmd": "printf start; sleep 0.3; printf end",
            "yield_ms": 100}, cfg)
        self.assertIn("已转入后台", out)
        marker = "session_id="
        sid = out.split(marker, 1)[1].split("；", 1)[0].strip()
        time.sleep(0.5)
        polled = agent.execute("shell_session", {
            "action": "poll", "session_id": sid}, cfg)
        self.assertIn("start", polled)
        self.assertIn("end", polled)
        self.assertIn("finished", polled)
        self.assertRegex(polled, r"耗时 \d+s")
        # 重复轮询是正常操作，不能被循环保护拦住
        again = agent.execute("shell_session", {
            "action": "poll", "session_id": sid}, cfg)
        self.assertIn("finished", again)
        self.assertNotIn("循环", again)
        listed = agent.execute("shell_session", {"action": "list"}, cfg)
        self.assertIn(sid, listed)

    def test_shell_session_kill(self):
        cfg = self.cfg()
        out = agent.execute("run_shell", {
            "cmd": "sleep 5", "background": True}, cfg)
        marker = "session_id="
        sid = out.split(marker, 1)[1].split("；", 1)[0].strip()
        killed = agent.execute("shell_session", {
            "action": "kill", "session_id": sid}, cfg)
        self.assertIn("已终止会话", killed)
        polled = agent.execute("shell_session", {
            "action": "poll", "session_id": sid}, cfg)
        self.assertIn("finished", polled)

    def test_shell_tty_requires_real_terminal(self):
        import unittest.mock as mock
        cfg = self.cfg()
        with mock.patch.object(_tools, "_tty_available", return_value=False):
            out = agent.execute("run_shell", {"cmd": "vim a.txt"}, cfg)
        self.assertIn("需要 TTY", out)
        out = agent.execute("run_shell", {
            "cmd": "echo hi", "background": True, "tty": True}, cfg)
        self.assertIn("不能后台执行", out)

    def test_shell_live_line_truncation(self):
        # 实时区单行超长要截断显示(压缩 JS 一行可达数 MB), 完整输出仍给模型
        cfg = self.cfg()

        class _FakeUI:
            def __init__(self):
                self.writes = []

            def transient_begin(self, header="输出"):
                return True

            def transient_write(self, text):
                self.writes.append(text)

            def transient_end(self):
                pass

        fake = _FakeUI()
        cfg.ui = fake
        giant = "x" * 5000
        out = agent.execute(
            "run_shell",
            {"cmd": f"python3 -c \"print('{giant}'); print('short line')\""},
            cfg)
        shown = "".join(fake.writes)
        self.assertIn("short line", shown)
        self.assertNotIn(giant, shown)
        self.assertIn("本行共5000字符", shown)
        for w in fake.writes:
            self.assertLessEqual(len(w), 200)
        self.assertIn("实时显示截断 4880 字符", out)
        self.assertIn(giant, out)  # 完整输出仍在给模型的结果里

    def test_shell_timeout_sigterm_allows_cleanup(self):
        cfg = self.cfg()
        cfg.shell_timeout = 1
        marker = os.path.join(self.root, "term-marker.txt")
        cmd = f"trap 'echo got > {shlex.quote(marker)}; exit 0' TERM; sleep 10"
        out = agent.execute("run_shell", {"cmd": cmd}, cfg)
        self.assertIn("命令超时", out)
        with open(marker, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "got")


class ProfileTests(AgentTestCase):
    def test_profile_and_project_loaded(self):
        import unittest.mock as mock
        profile_path = os.path.join(self.tmp, "profile.md")
        with open(profile_path, "w", encoding="utf-8") as f:
            f.write("- 回答用中文，先给结论\n")
        with open(os.path.join(self.root, "AGENTS.md"), "w",
                  encoding="utf-8") as f:
            f.write("- 这个项目用 uv 跑测试\n")
        cfg = self.cfg()
        with mock.patch.dict(os.environ, {"ACAT_PROFILE": profile_path}):
            text = agent.system_content(cfg)
        self.assertIn("回答用中文", text)
        self.assertIn("这个项目用 uv 跑测试", text)
        self.assertIn("用户画像", text)
        self.assertIn("项目约定", text)

    def test_profile_truncates_long_content(self):
        import unittest.mock as mock
        profile_path = os.path.join(self.tmp, "profile.md")
        with open(profile_path, "w", encoding="utf-8") as f:
            f.write("x" * (_profile.MAX_FILE_CHARS + 100))
        cfg = self.cfg()
        with mock.patch.dict(os.environ, {"ACAT_PROFILE": profile_path}):
            items = _profile.entries(cfg)
        self.assertTrue(items[0]["exists"])
        self.assertTrue(items[0]["truncated"])
        self.assertEqual(len(items[0]["text"]), _profile.MAX_FILE_CHARS)
        self.assertFalse(items[1]["exists"])

    def test_remember_and_profile_commands(self):
        import unittest.mock as mock
        profile_path = os.path.join(self.tmp, "remember.md")

        class FakeInput:
            def __init__(self):
                self.items = iter(["/me 以后回答简洁",
                                   "/remember 旧命令仍可用",
                                   "/me", "/exit"])
                self.history = []

            def prompt(self, root):
                return next(self.items)

            def add_history(self, text):
                self.history.append(text)

        cfg = self.cfg()
        with mock.patch.dict(os.environ, {"ACAT_PROFILE": profile_path}), \
                mock.patch.object(_cli, "_input", return_value=FakeInput()):
            with captured() as (out, err):
                _cli.run_chat(cfg)
        text = out.getvalue() + err.getvalue()
        self.assertIn("已记住", text)
        self.assertIn("用户画像", text)
        with open(profile_path, encoding="utf-8") as f:
            saved = f.read()
            self.assertIn("以后回答简洁", saved)
            self.assertIn("旧命令仍可用", saved)

    def test_remember_tool_writes_and_dedupes(self):
        import unittest.mock as mock
        profile_path = os.path.join(self.tmp, "tool-profile.md")
        cfg = self.cfg()
        with mock.patch.dict(os.environ, {"ACAT_PROFILE": profile_path}):
            out = agent.execute("remember", {"text": "回答用中文"}, cfg)
            self.assertIn("已写入用户画像", out)
            out = agent.execute("remember", {"text": "回答用中文"}, cfg)
            self.assertIn("已有这条", out)
        with open(profile_path, encoding="utf-8") as f:
            content = f.read()
        self.assertEqual(content.count("回答用中文"), 1)

    def test_remember_tool_refreshes_system_prompt(self):
        import unittest.mock as mock
        profile_path = os.path.join(self.tmp, "refreshed-profile.md")
        srv = self.server(tool_response(("remember", {"text": "以后回答简洁"})),
                          final("好的", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "以后回答简洁"}]
        with mock.patch.dict(os.environ, {"ACAT_PROFILE": profile_path}):
            with captured() as (out, err):
                self.assertTrue(agent.run_turn(messages, cfg))
        self.assertIn("以后回答简洁", srv.requests[1]["messages"][0]["content"])
        with open(profile_path, encoding="utf-8") as f:
            self.assertIn("以后回答简洁", f.read())


class MemoryTests(AgentTestCase):
    def _write(self, *entries):
        path = os.environ["ACAT_MEMORY"]
        with open(path, "w", encoding="utf-8") as f:
            for entry in entries:
                f.write("- " + entry + "\n")
        return path

    def test_memory_md_is_project_navigation_only(self):
        self._write("acat: /Users/user/tools/Agent: README.md")
        cfg = self.cfg()
        self.assertEqual(_memory.entries(),
                         ["acat: /Users/user/tools/Agent: README.md"])
        self.assertFalse(hasattr(_memory, "recall_text"))
        self.assertFalse(hasattr(_memory, "append_memory"))
        # memory.md 内容不会再被召回进系统提示
        self.assertNotIn("acat: /Users/user/tools/Agent",
                         agent.system_content(cfg))

    def test_remember_tool_writes_profile_only(self):
        cfg = self.cfg()
        out = agent.execute("remember", {"text": "回答用中文"}, cfg)
        self.assertIn("已写入用户画像", out)
        with open(os.environ["ACAT_PROFILE"], encoding="utf-8") as f:
            self.assertIn("回答用中文", f.read())
        # 不再支持 scope=memory（按需记忆已移除）
        out = agent.execute("remember", {"text": "项目代号 X",
                                         "scope": "memory"}, cfg)
        self.assertIn("已写入用户画像", out)
        # 不再往 memory.md 写按需记忆（文件都不应被创建）
        self.assertFalse(os.path.exists(os.environ["ACAT_MEMORY"]))

    def test_user_skill_names_keep_unicode_and_do_not_collide(self):
        import unittest.mock as mock
        skills_dir = os.path.join(self.tmp, "skills")
        with mock.patch.dict(os.environ, {"ACAT_SKILLS": skills_dir}):
            p1 = _memory.save_skill("部署流程", "先构建再部署", trigger=["部署"])
            p2 = _memory.save_skill("发布流程", "先跑测试再发布", trigger=["发布"])
            p3 = _memory.save_skill("!!!", "符号名称", trigger=["符号"])
            p4 = _memory.save_skill("???", "另一个符号名称", trigger=["符号"])
            paths = {p1, p2, p3, p4}
            self.assertEqual(len(paths), 4)
            self.assertTrue(all(os.path.isfile(p) for p in paths))
            self.assertEqual(len(_memory.list_skills()), 4)
            self.assertEqual(
                {meta["name"] for _path, meta, _body
                 in _memory.list_skills()},
                {"部署流程", "发布流程", "!!!", "???"})

    def test_user_skill_frontmatter_is_single_line(self):
        import unittest.mock as mock
        skills_dir = os.path.join(self.tmp, "skills")
        with mock.patch.dict(os.environ, {"ACAT_SKILLS": skills_dir}):
            path = _memory.save_skill(
                "bad\nname: x", "正文", trigger=["a\nb", "c"])
            meta, body = _memory._parse_skill(path)
            with open(path, encoding="utf-8") as f:
                raw = f.read()
            hidden = _memory.save_skill("_hidden", "隐藏技能")
        self.assertEqual(meta["name"], "bad name: x")
        self.assertEqual(meta["trigger"], ["a b", "c"])
        self.assertIn("正文", body)
        self.assertEqual(raw.count("\nname:"), 1)
        self.assertEqual(raw.count("\ntrigger:"), 1)
        self.assertNotIn("\nname: x", raw)
        self.assertFalse(os.path.basename(hidden).startswith("_"))

    def test_make_skill_draft_names_are_unique(self):
        import unittest.mock as mock
        lessons = os.path.join(self.tmp, "lessons.jsonl")
        drafts = os.path.join(self.tmp, "drafts")
        with mock.patch.dict(os.environ, {"ACAT_LESSONS": lessons}), \
                mock.patch.object(_memory, "_draft_prompts_dir",
                                  return_value=drafts):
            self.assertEqual(_memory.append_lesson(
                "部署前先跑 migrate dry-run", status="active"), "written")
            self.assertEqual(_memory.append_lesson(
                "发布前先跑 smoke test", status="active"), "written")
            p1 = _memory.make_skill_draft("l_001")
            p2 = _memory.make_skill_draft("l_002")
        self.assertNotEqual(p1, p2)
        self.assertTrue(os.path.isfile(p1))
        self.assertTrue(os.path.isfile(p2))
        self.assertIn("l-001", os.path.basename(p1))
        self.assertIn("l-002", os.path.basename(p2))


class SkillTests(AgentTestCase):
    def test_skill_registry_and_web_toggle(self):
        cfg = self.cfg()
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertEqual(names[-2:], ["web_read", "web_search"])
        self.assertEqual(len(names), 16 + int(_browser.available(cfg)))
        self.assertIn("context7_search", names)
        self.assertIn("web_search", _cli.system_content(cfg))

        cfg.web = False
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertNotIn("web_search", names)
        self.assertNotIn("web_read", names)
        self.assertNotIn("context7_search", names)
        self.assertEqual(len(names), 13 + int(_browser.available(cfg)))
        # web 技能已隐藏；提示型技能 web_hint 仍常驻，只检查工具提示段落
        self.assertNotIn("【技能 web_search】", _cli.system_content(cfg))
        self.assertIn("技能未启用",
                      agent.execute("web_search", {"query": "x"}, cfg))

        parsed = _cli.parse_args(["-r", self.root, "--no-web", "--no-stream"])
        self.assertFalse(parsed.web)
        self.assertTrue(self.cfg().web)

    def test_activate_skills_on_demand(self):
        cfg = self.cfg()
        cfg.vision_api_key = "test"
        cfg._active_skills = set(_skills.ALWAYS_ON_SKILLS)
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertIn("read_file", names)
        self.assertIn("web_search", names)
        self.assertIn("web_read", names)
        self.assertNotIn("browser_check", names)
        self.assertNotIn("context7_search", names)
        self.assertIn("web_search", _cli.system_content(cfg))

        self.assertTrue(_skills.activate_skills(cfg, "搜一下 Python 新特性"))
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertIn("web_search", names)
        self.assertIn("web_read", names)
        self.assertIn("context7_search", names)
        self.assertIn("web_search", _cli.system_content(cfg))

        self.assertTrue(_skills.activate_skills(
            cfg, "看看 screenshot.png，用 ssh 登录，再用 browser_check 打开 "
                 "localhost"))
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertIn("view_image", names)
        if _ssh.available(cfg):
            self.assertIn("ssh_exec", names)
        if _browser.available(cfg):
            self.assertIn("browser_check", names)
        self.assertIn("remember", cfg._active_skills)

        cfg2 = self.cfg()
        cfg2._active_skills = set(_skills.ALWAYS_ON_SKILLS)
        self.assertTrue(_skills.activate_skills(cfg2, "了解皮卡鱼象棋引擎"))
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg2)]
        self.assertIn("web_search", names)

    def test_activate_skills_ignores_system_reminders(self):
        cfg = self.cfg()
        cfg._active_skills = set(_skills.ALWAYS_ON_SKILLS)
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "你好"},
            {"role": "user", "content":
             "【系统提醒】\n遇到网页问题时用 web_search 搜索"},
            {"role": "assistant", "content": "好的"},
        ]
        self.assertFalse(_skills.activate_skills_from_messages(cfg, messages))
        self.assertNotIn("context7_search", cfg._active_skills)

    def test_browser_check_validation_and_command(self):
        import unittest.mock as mock
        cfg = self.cfg()
        if not _browser.available(cfg):
            self.skipTest("node or browser-check.mjs unavailable")
        self.assertIn("browser_check", [
            tool["function"]["name"] for tool in _tools.tool_specs(cfg)])
        self.assertIn("http/https", _tools.execute(
            "browser_check", {"url": "file:///etc/passwd"}, cfg))
        self.assertIn("1-120", _tools.execute(
            "browser_check", {"url": "http://127.0.0.1:1/x", "timeout": 0}, cfg))

        class FakeProc:
            returncode = 0

            def communicate(self, timeout=None):
                return ("fake output", None)

        with mock.patch.object(_browser.subprocess, "Popen",
                               return_value=FakeProc()) as popen:
            out = _tools.execute("browser_check", {
                "url": "http://127.0.0.1:1/x",
                "wait_function": "document.readyState === 'complete'",
                "eval_js": "document.title",
                "screenshot": True,
                "timeout": 2,
            }, cfg)
        args = popen.call_args[0][0]
        self.assertIn("browser-check.mjs", args[1])
        self.assertIn("--wait-function", args)
        self.assertIn("document.readyState === 'complete'", args)
        self.assertIn("--eval", args)
        self.assertIn("--screenshot", args)
        self.assertIn("exit=0", out)

        cfg.allow_shell = False
        self.assertNotIn("browser_check", [
            tool["function"]["name"] for tool in _tools.tool_specs(cfg)])
        self.assertIn("技能未启用", _tools.execute(
            "browser_check", {"url": "http://127.0.0.1:1/x"}, cfg))

    def test_ssh_exec_command(self):
        import unittest.mock as mock
        cfg = self.cfg()
        captured = {}

        class FakeProc:
            returncode = 0
            pid = 12345

            def __init__(self, args, **kwargs):
                captured["args"] = args
                captured["kwargs"] = kwargs

            def communicate(self, timeout=None):
                captured["timeout"] = timeout
                return "hello\n", None

        with mock.patch.object(_ssh.subprocess, "Popen", FakeProc):
            out = _tools.execute("ssh_exec", {
                "host": "example.com", "command": "uname -a",
                "user": "ubuntu", "port": 2222, "timeout": 7}, cfg)
        self.assertIn("exit=0", out)
        self.assertIn("hello", out)
        args = captured["args"]
        self.assertEqual(args[0], "ssh")
        self.assertIn("BatchMode=yes", args)
        self.assertIn("ConnectTimeout=10", args)
        self.assertIn("StrictHostKeyChecking=accept-new", args)
        self.assertIn("-l", args)
        self.assertIn("ubuntu", args)
        self.assertIn("-p", args)
        self.assertIn("2222", args)
        self.assertEqual(args[-2:], ["example.com", "uname -a"])
        self.assertEqual(captured["timeout"], 7)
        self.assertEqual(captured["kwargs"].get("stdin"),
                         _ssh.subprocess.DEVNULL)

    def test_ssh_exec_timeout_and_allowlist(self):
        import unittest.mock as mock
        cfg = self.cfg()

        class SlowProc:
            pid = 12345

            def __init__(self, args, **kwargs):
                self.args = args

            def communicate(self, timeout=None):
                raise subprocess.TimeoutExpired(self.args, timeout)

        with mock.patch.object(_ssh.subprocess, "Popen", SlowProc),                 mock.patch.object(_ssh, "_terminate") as term:
            out = _tools.execute("ssh_exec", {
                "host": "example.com", "command": "sleep 9", "timeout": 1},
                cfg)
        self.assertIn("超时", out)
        self.assertTrue(term.called)

        with mock.patch.dict(os.environ,
                             {"AGENT_SSH_ALLOW_HOSTS": "*.example.com,db"}):
            with mock.patch.object(_ssh.subprocess, "Popen") as popen:
                out = _tools.execute("ssh_exec", {
                    "host": "other.org", "command": "true"}, cfg)
            self.assertIn("白名单", out)
            popen.assert_not_called()
            with mock.patch.object(_ssh.subprocess, "Popen", SlowProc),                     mock.patch.object(_ssh, "_terminate"):
                self.assertIn("超时", _tools.execute("ssh_exec", {
                    "host": "db.example.com", "command": "sleep 9",
                    "timeout": 1}, cfg))

    def test_ssh_exec_disabled_without_shell(self):
        cfg = self.cfg()
        cfg.allow_shell = False
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertNotIn("ssh_exec", names)
        self.assertIn("技能未启用",
                      _tools.execute("ssh_exec",
                                     {"host": "example.com", "command": "true"},
                                     cfg))

    def test_prompt_skill_loading(self):
        cfg = self.cfg()
        prompts = Path(self.tmp) / "prompts"
        prompts.mkdir()
        (prompts / "active.md").write_text("这是测试提示型技能", encoding="utf-8")
        (prompts / "_ignored.md").write_text("不应加载的提示", encoding="utf-8")
        import unittest.mock as mock
        with mock.patch.object(_skills, "_PROMPTS_DIR", prompts):
            text = _cli.system_content(cfg)
        self.assertIn("这是测试提示型技能", text)
        self.assertNotIn("不应加载的提示", text)

    def test_view_image_local(self):
        png = b"\x89PNG\r\n\x1a\n" + b"test-image"
        with open(os.path.join(self.root, "img.png"), "wb") as f:
            f.write(png)
        completion = {"choices": [{"message": {
            "role": "assistant", "content": "一个红色方块"}}]}

        def responder(method, path, body):
            return 200, {"Content-Type": "application/json"}, json.dumps(
                completion, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        cfg.vision_url = srv.base_url + "/v1/chat/completions"
        cfg.vision_model = "glm-5.3-flash"
        cfg.vision_api_key = "test-vision-key"
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertIn("view_image", names)
        self.assertIn("view_image", _cli.system_content(cfg))

        out = _tools.execute(
            "view_image",
            {"path": "img.png", "question": "图里主要是什么颜色?"}, cfg)
        self.assertIn("【图片分析】", out)
        self.assertIn("红色方块", out)
        request = srv.requests[0]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["headers"].get("authorization"),
                         "Bearer test-vision-key")
        payload = json.loads(request["body"].decode("utf-8"))
        self.assertEqual(payload["model"], "glm-5.3-flash")
        parts = payload["messages"][-1]["content"]
        self.assertIn("图里主要是什么颜色?", json.dumps(parts, ensure_ascii=False))
        image_part = next(part for part in parts
                          if part.get("type") == "image_url")
        self.assertTrue(image_part["image_url"]["url"].startswith(
            "data:image/png;base64,"))

        out = _tools.execute("view_image", {"path": "img.png", "url": "x"}, cfg)
        self.assertIn("二选一", out)

    def test_view_image_url(self):
        png = b"\x89PNG\r\n\x1a\n" + b"test-image"
        completion = {"choices": [{"message": {
            "role": "assistant", "content": "一张网址图片"}}]}

        def responder(method, path, body):
            if method == "GET":
                return 200, {"Content-Type": "image/png"}, png
            return 200, {"Content-Type": "application/json"}, json.dumps(
                completion, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        cfg.vision_url = srv.base_url + "/v1/chat/completions"
        cfg.vision_api_key = "test-vision-key"
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("view_image",
                                 {"url": srv.base_url + "/img.png"}, cfg)
        self.assertIn("一张网址图片", out)

    def test_view_image_disabled_without_key(self):
        cfg = self.cfg()
        self.assertNotIn("view_image", [
            tool["function"]["name"] for tool in _tools.tool_specs(cfg)])
        self.assertIn("技能未启用",
                      _tools.execute("view_image", {"path": "x.png"}, cfg))
        cfg.vision_api_key = "test-key"
        cfg.vision = False
        self.assertNotIn("view_image", [
            tool["function"]["name"] for tool in _tools.tool_specs(cfg)])
        parsed = _cli.parse_args(["-r", self.root, "--no-vision", "--no-stream"])
        self.assertFalse(parsed.vision)

    def test_env_only_key_resolution(self):
        import unittest.mock as mock
        args = _cli.parse_args(["-r", self.root, "--no-stream"])
        args.vision_api_key = ""
        args.context7_api_key = ""
        args.anysearch_api_key = ""
        with mock.patch.dict(os.environ, {
                "GEMINI_API_KEY": "glm-test-key",
                "CONTEXT7_API_KEY": "ctx7-test-key",
                "ANYSEARCH_API_KEY": "anysearch-test-key"}):
            self.assertEqual(_cli._resolve_vision_key(args),
                             "glm-test-key")
            self.assertEqual(_cli._resolve_context7_key(args),
                             "ctx7-test-key")
            self.assertEqual(_cli._resolve_anysearch_key(args),
                             "anysearch-test-key")
        with mock.patch.dict(os.environ, {
                "GLM_API_KEY": "", "ZAI_API_KEY": "",
                "GEMINI_API_KEY": "", "AGENT_VISION_API_KEY": "",
                "CONTEXT7_API_KEY": "", "ANYSEARCH_API_KEY": ""}):
            self.assertEqual(_cli._resolve_vision_key(args), "")
            self.assertEqual(_cli._resolve_context7_key(args), "")
            self.assertEqual(_cli._resolve_anysearch_key(args), "")

    def test_context7_search(self):
        result = {
            "codeSnippets": [{
                "codeTitle": "Use streaming",
                "codeDescription": "A short example.",
                "codeLanguage": "TypeScript",
                "codeId": "https://example.com/docs",
                "pageTitle": "Streaming docs",
                "codeList": [{"language": "ts", "code": "const x = 1;"}],
                "libraryId": "/vercel/next.js",
            }],
            "infoSnippets": [{
                "pageId": "https://example.com/guide",
                "breadcrumb": "Guide",
                "content": "Use the stream helper.",
                "libraryId": "/vercel/next.js",
            }],
        }

        def responder(method, path, body):
            return 200, {"Content-Type": "application/json"}, json.dumps(
                result, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        cfg.context7_api_key = "ctx7-test-key"
        import unittest.mock as mock
        with mock.patch.object(_context7, "SEARCH_URL",
                               srv.base_url + "/api/v3/search"):
            out = _tools.execute("context7_search", {
                "query": "How to stream?",
                "library": "Next.js",
                "language": "TypeScript",
            }, cfg)
        self.assertIn("Context7 文档搜索结果", out)
        self.assertIn("Use streaming", out)
        self.assertIn("const x = 1;", out)
        self.assertIn("Use the stream helper.", out)
        self.assertIn("https://example.com/docs", out)
        parsed = urllib.parse.urlsplit(srv.requests[0]["path"])
        params = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.path, "/api/v3/search")
        self.assertEqual(params["query"], ["How to stream?"])
        self.assertEqual(params["library"], ["Next.js"])
        self.assertEqual(params["language"], ["TypeScript"])
        self.assertEqual(params["type"], ["json"])
        self.assertEqual(srv.requests[0]["headers"].get("authorization"),
                         "Bearer ctx7-test-key")

        cfg2 = self.cfg()
        cfg2.context7_api_key = ""
        with mock.patch.object(_context7, "SEARCH_URL",
                               srv.base_url + "/api/v3/search"):
            out = _tools.execute("context7_search", {"query": "匿名查询"}, cfg2)
        self.assertIn("Use streaming", out)
        self.assertNotIn("authorization", srv.requests[1]["headers"])

    def test_context7_retries_transient_error(self):
        calls = {"n": 0}

        def responder(method, path, body):
            calls["n"] += 1
            if calls["n"] == 1:
                return 503, {"Content-Type": "application/json"}, json.dumps(
                    {"error": "search_failed", "message": "retry"}).encode()
            result = {"codeSnippets": [{"codeTitle": "重试成功",
                                        "libraryId": "/x/y"}],
                      "infoSnippets": []}
            return 200, {"Content-Type": "application/json"}, json.dumps(
                result, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_context7, "SEARCH_URL",
                               srv.base_url + "/api/v3/search"), \
                mock.patch.object(_context7.time, "sleep", return_value=None):
            out = _tools.execute("context7_search", {"query": "retry"}, cfg)
        self.assertIn("重试成功", out)
        self.assertEqual(len(srv.requests), 2)

    def test_context7_errors_and_validation(self):
        def responder(method, path, body):
            return 404, {"Content-Type": "application/json"}, json.dumps(
                {"error": "no_documentation_found",
                 "message": "no docs"}).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_context7, "SEARCH_URL",
                               srv.base_url + "/api/v3/search"):
            self.assertEqual(
                _tools.execute("context7_search", {"query": "none"}, cfg),
                "无匹配文档")
        self.assertIn("缺少 query", _context7.run({"query": ""}, cfg))
        self.assertIn("version 需要", _context7.run(
            {"query": "x", "version": "1.0"}, cfg))

    def test_web_search(self):
        result = {
            "code": 0, "message": "success", "request_id": "req-1",
            "data": {
                "results": [
                    {"title": "结果 A", "url": "https://example.com/a",
                     "snippet": "摘要 A",
                     "published_at": "2026-12-01T08:00:00Z"},
                    {"title": "结果 B", "url": "https://example.com/b",
                     "content": "正文 B"},
                ],
                "metadata": {"total_results": 2, "search_time_ms": 12},
            },
        }

        def responder(method, path, body):
            return 200, {"Content-Type": "application/json"}, json.dumps(
                result, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        cfg.anysearch_api_key = "as_sk_test"
        import unittest.mock as mock
        with mock.patch.object(_web_search, "SEARCH_URL",
                               srv.base_url + "/v1/search"):
            out = _tools.execute(
                "web_search", {"query": "测试搜索", "max_results": 2}, cfg)
        self.assertIn("结果 A", out)
        self.assertIn("https://example.com/a", out)
        self.assertIn("摘要 A", out)
        self.assertIn("正文 B", out)
        self.assertIn("发布时间: 2026-12-01T08:00:00Z", out)
        self.assertIn("发布时间: 未提供", out)
        self.assertNotIn("均未提供发布时间", out)
        request = srv.requests[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/v1/search")
        self.assertEqual(request["headers"].get("authorization"),
                         "Bearer as_sk_test")
        self.assertEqual(request["headers"].get("content-type"),
                         "application/json")
        self.assertEqual(json.loads(request["body"].decode("utf-8")),
                         {"query": "测试搜索", "max_results": 2})

        cfg2 = self.cfg()
        cfg2.anysearch_api_key = ""
        with mock.patch.object(_web_search, "SEARCH_URL",
                               srv.base_url + "/v1/search"):
            _tools.execute("web_search", {"query": "anonymous"}, cfg2)
        self.assertNotIn("authorization", srv.requests[1]["headers"])

        cfg3 = self.cfg()
        with mock.patch.object(_web_search, "SEARCH_URL",
                               srv.base_url + "/v1/search"):
            _tools.execute("web_search", {"query": "任贤齐 新闻"}, cfg3)
        body = json.loads(srv.requests[2]["body"].decode("utf-8"))
        self.assertEqual(body.get("tag"), "general.realtime")

    def test_web_search_realtime_routing(self):
        self.assertTrue(_web_search._is_realtime_query("任贤齐 新闻"))
        self.assertTrue(_web_search._is_realtime_query("latest AI news"))
        self.assertFalse(_web_search._is_realtime_query("Python docs"))
        self.assertFalse(_web_search._is_realtime_query("2025年新闻"))

    def test_searxng_provider_and_anysearch_parallel(self):
        data = {"results": [
            {"title": "SearXNG 结果", "url": "https://example.com/s",
             "content": "摘要 S", "publishedDate": "2026-12-01T00:00:00"},
        ]}

        def responder(method, path, body):
            return 200, {"Content-Type": "application/json"}, json.dumps(
                data, ensure_ascii=False).encode("utf-8")

        srv = self.web_server(responder)
        cfg = self.cfg()
        cfg.searxng_url = srv.base_url
        import unittest.mock as mock
        any_items = [{"title": "AnySearch 结果", "url": "https://example.com/a",
                      "snippet": "摘要 A", "published_at": ""}]
        with mock.patch.object(_web_search, "_anysearch_items",
                               return_value=(any_items, "")) as any_mock:
            out = _tools.execute(
                "web_search", {"query": "皮卡鱼 新闻", "max_results": 4}, cfg)
        # SearXNG 作为主后端：有结果就直接用，不调回退后端
        self.assertIn("搜索源: SearXNG", out)
        self.assertNotIn("AnySearch", out)
        self.assertIn("R1. SearXNG 结果", out)
        self.assertNotIn("AnySearch 结果", out)
        any_mock.assert_not_called()
        self.assertIn("https://example.com/s", out)
        self.assertIn("发布时间: 2026-12-01T00:00:00", out)
        params = urllib.parse.parse_qs(
            urllib.parse.urlsplit(srv.requests[0]["path"]).query)
        self.assertEqual(params["q"], ["皮卡鱼 新闻"])
        self.assertEqual(params["format"], ["json"])
        self.assertEqual(params["language"], ["zh-CN"])
        self.assertEqual(params["time_range"], ["week"])
        self.assertIn("https://example.com/s", cfg._search_index)
        self.assertNotIn("https://example.com/a", cfg._search_index)

        # SearXNG 失败时仍返回 AnySearch 结果，并附带失败说明
        srv2 = self.web_server(lambda method, path, body: (
            500, {"Content-Type": "application/json"}, b'{}'))
        cfg2 = self.cfg()
        cfg2.searxng_url = srv2.base_url
        with mock.patch.object(_web_search, "_anysearch_items",
                               return_value=(any_items, "")):
            out = _tools.execute("web_search", {"query": "测试"}, cfg2)
        self.assertIn("搜索源: AnySearch", out)
        self.assertIn("AnySearch 结果", out)
        self.assertIn("SearXNG", out)
        self.assertIn("不可用", out)

    def test_searxng_empty_falls_back_to_anysearch(self):
        srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "application/json"}, b'{"results": []}'))
        cfg = self.cfg()
        cfg.searxng_url = srv.base_url
        import unittest.mock as mock
        any_items = [{"title": "AnySearch 结果", "url": "https://example.com/a",
                      "snippet": "摘要 A", "published_at": ""}]
        with mock.patch.object(_web_search, "_anysearch_items",
                               return_value=(any_items, "")) as any_mock:
            out = _tools.execute("web_search", {"query": "测试"}, cfg)
        any_mock.assert_called_once()
        self.assertIn("搜索源: AnySearch", out)
        self.assertIn("AnySearch 结果", out)
        self.assertNotIn("不可用", out)

    def test_tavily_and_firecrawl_search_providers(self):
        tavily_data = {"results": [{
            "title": "Tavily 结果", "url": "https://example.com/t",
            "content": "Tavily 摘要", "published_date": "2026-12-01",
        }]}
        tav_srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "application/json"}, json.dumps(
                tavily_data, ensure_ascii=False).encode("utf-8")))
        fire_data = {"success": True, "data": {"web": [{
            "title": "Firecrawl 结果", "url": "https://example.com/f",
            "description": "Firecrawl 摘要",
        }]}}
        fire_srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "application/json"}, json.dumps(
                fire_data, ensure_ascii=False).encode("utf-8")))
        cfg = self.cfg()
        cfg.tavily_api_key = "tvly-test"
        cfg.firecrawl_api_key = "fc-test"
        import unittest.mock as mock
        with mock.patch.object(_tav_search, "ENDPOINT",
                               tav_srv.base_url + "/search"):
            items, error = _tav_search.search(
                {"query": "测试", "max_results": 2}, cfg)
        self.assertEqual(error, "")
        self.assertEqual(items[0]["title"], "Tavily 结果")
        self.assertEqual(items[0]["published_at"], "2026-12-01")
        tav_req = tav_srv.requests[0]
        self.assertEqual(tav_req["headers"].get("authorization"),
                         "Bearer tvly-test")
        tav_body = json.loads(tav_req["body"].decode("utf-8"))
        self.assertEqual(tav_body["query"], "测试")
        self.assertEqual(tav_body["search_depth"], "basic")

        with mock.patch.object(_fc_search, "ENDPOINT",
                               fire_srv.base_url + "/search"):
            items, error = _fc_search.search(
                {"query": "测试", "max_results": 2}, cfg)
        self.assertEqual(error, "")
        self.assertEqual(items[0]["title"], "Firecrawl 结果")
        fire_req = fire_srv.requests[0]
        self.assertEqual(fire_req["headers"].get("authorization"),
                         "Bearer fc-test")
        fire_body = json.loads(fire_req["body"].decode("utf-8"))
        self.assertEqual(fire_body["sources"], ["web"])
        self.assertNotIn("scrapeOptions", fire_body)

    def test_http_search_retry_policy(self):
        import unittest.mock as mock

        def sequence(responses):
            state = {"i": 0}

            def responder(method, path, body):
                index = state["i"]
                state["i"] += 1
                return responses[index]
            return responder, state

        responder, state = sequence([
            (500, {"Content-Type": "application/json"}, b'{"error":"busy"}'),
            (200, {"Content-Type": "application/json"}, b'{"ok":1}'),
        ])
        srv = self.web_server(responder)
        with mock.patch.object(_http_search.time, "sleep", return_value=None) as sleeper:
            raw, error = _http_search.request_json(
                srv.base_url + "/search", {"query": "x"}, {}, "Test")
        self.assertIsNone(error)
        self.assertEqual(json.loads(raw), {"ok": 1})
        self.assertEqual(state["i"], 2)
        self.assertEqual(sleeper.call_count, 1)

        responder, state = sequence([
            (429, {"Content-Type": "application/json", "Retry-After": "0.5"}, b'{}'),
            (200, {"Content-Type": "application/json"}, b'{"ok":1}'),
        ])
        srv = self.web_server(responder)
        with mock.patch.object(_http_search.time, "sleep", return_value=None) as sleeper:
            raw, error = _http_search.request_json(
                srv.base_url + "/search", {"query": "x"}, {}, "Test")
        self.assertIsNone(error)
        self.assertEqual(state["i"], 2)
        sleeper.assert_called_once_with(0.5)

        responder, state = sequence([
            (401, {"Content-Type": "application/json"}, b'{"error":"bad key"}'),
        ])
        srv = self.web_server(responder)
        with mock.patch.object(_http_search.time, "sleep", return_value=None):
            raw, error = _http_search.request_json(
                srv.base_url + "/search", {"query": "x"}, {}, "Test")
        self.assertIsNone(raw)
        self.assertIn("401", error)
        self.assertEqual(state["i"], 1)

    def test_http_search_max_bytes(self):
        srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/plain"}, b"abcdefghij"))
        raw, error = _http_search.request_json(
            srv.base_url + "/data", {"query": "x"}, {}, "Test", max_bytes=5)
        self.assertIsNone(error)
        self.assertEqual(raw, b"abcde")

    def test_parallel_search_merge(self):
        import unittest.mock as mock
        cfg = self.cfg()
        patches = [
            mock.patch.object(_web_search._searxng_search, "available",
                              return_value=True),
            mock.patch.object(_web_search._searxng_search, "search",
                              return_value=([{"title": "S", "url": "https://s"}], "")),
            mock.patch.object(_web_search, "_anysearch_items",
                              return_value=([{"title": "A", "url": "https://a"}], "")),
            mock.patch.object(_tav_search, "available", return_value=True),
            mock.patch.object(_tav_search, "search",
                              return_value=([{"title": "T", "url": "https://t"}], "")),
            mock.patch.object(_fc_search, "available", return_value=True),
            mock.patch.object(_fc_search, "search",
                              return_value=([{"title": "F", "url": "https://s"}], "")),
        ]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(patches)])
        # SearXNG 有结果：主后端直接返回，不再调回退后端
        items, label, note = _web_search._gather_search(
            {"query": "测试", "max_results": 4}, cfg)
        self.assertEqual(label, "SearXNG")
        self.assertEqual([item["title"] for item in items], ["S"])
        self.assertEqual(note, "")
        self.assertEqual(_tav_search.search.call_count, 0)
        self.assertEqual(_fc_search.search.call_count, 0)

        # SearXNG 无结果：并行跑回退后端并去重合并
        with mock.patch.object(_web_search._searxng_search, "search",
                               return_value=([], "")):
            items, label, note = _web_search._gather_search(
                {"query": "测试", "max_results": 4}, cfg)
        self.assertEqual(label, "AnySearch + Tavily + Firecrawl")
        self.assertEqual([item["title"] for item in items], ["A", "T", "F"])
        self.assertEqual(note, "")

    def test_source_quality_and_official_queries(self):
        self.assertEqual(_source_quality.source_tier("https://openai.com/blog")[0], 3)
        self.assertEqual(_source_quality.source_tier(
            "https://github.com/meta-llama/llama-models")[0], 3)
        self.assertEqual(_source_quality.source_tier("https://csdn.net/a")[0], 0)
        self.assertEqual(_source_quality.source_tier("https://reuters.com/a")[0], 2)
        self.assertEqual(_source_quality.source_tier("https://example.com/a")[0], 1)
        self.assertEqual(_source_quality.source_tier(
            "https://blog.rust-lang.org/2026/11/12/Rust-1.100.0/")[0], 3)
        self.assertEqual(_source_quality.source_tier(
            "https://github.com/rust-lang/rust")[0], 3)
        self.assertEqual(_source_quality.source_tier(
            "https://friday-go.icu/dev/x")[0], -1)
        queries = _source_quality.official_queries("Qwen3 Gemma Phi-4", 5)
        self.assertIn("site:qwenlm.github.io Qwen", queries)
        self.assertIn("site:developers.googleblog.com Gemma", queries)
        self.assertIn("site:learn.microsoft.com Phi", queries)
        self.assertGreater(_source_quality.parse_date("2026-01-02"), 0)
        self.assertGreater(_source_quality.parse_date("3天前"), 0)
        self.assertEqual(_source_quality.parse_date(""), 0)

    def test_official_domain_param_and_inference(self):
        import unittest.mock as mock
        self.assertEqual(_web_search._normalize_domain("rust-lang.org"),
                         "rust-lang.org")
        self.assertEqual(_web_search._normalize_domain(
            "https://rust-lang.org/blog/x"), "rust-lang.org")
        self.assertEqual(_web_search._normalize_domain("localhost"), "")
        self.assertEqual(_web_search._normalize_domain(""), "")
        # 官方域名用法只在调用搜索时随结果提示，不常驻系统提示词
        self.assertNotIn("official_domain", _web_search.PROMPT)

        items = [
            {"title": "Foo Release Notes", "url": "https://doc.foo.dev/releases",
             "snippet": "features"},
            {"title": "Foo 新特性总结", "url": "https://foo.example/x",
             "snippet": "普通"},
            {"title": "Foo docs", "url": "https://friday-go.icu/x",
             "snippet": "docs"},
        ]
        self.assertEqual(
            _web_search._infer_official_domains("foo 新特性", items),
            ["doc.foo.dev"])

        cfg = self.cfg()
        calls = []

        def fake_search(args, cfg):
            calls.append(dict(args))
            query = args.get("query", "")
            if query.startswith("site:example.dev"):
                return ([{"title": "Foo 官方", "url": "https://example.dev/docs",
                          "snippet": "官方内容"}], "")
            return ([{"title": "Foo 二手", "url": "https://spam.example/x",
                      "snippet": "二手"}], "")

        with mock.patch.object(_web_search._searxng_search, "available",
                               return_value=True), \
                mock.patch.object(_web_search._searxng_search, "search",
                                  side_effect=fake_search), \
                mock.patch.object(_web_search, "_anysearch_items",
                                  return_value=([], "")):
            merged, _label, _note = _web_search._gather_search(
                {"query": "Foo 新特性", "official_domain": "example.dev",
                 "max_results": 5}, cfg)
        self.assertTrue(any(call.get("query", "").startswith(
            "site:example.dev") for call in calls))
        self.assertEqual(merged[0]["url"], "https://example.dev/docs")
        self.assertEqual(merged[0]["_source_label"], "官方")

    def test_official_domain_inferred_from_results(self):
        import unittest.mock as mock
        cfg = self.cfg()
        calls = []

        def fake_search(args, cfg):
            calls.append(dict(args))
            query = args.get("query", "")
            if query.startswith("site:doc.foo.dev"):
                return ([{"title": "Foo 官方文档",
                          "url": "https://doc.foo.dev/releases/notes",
                          "snippet": "官方"}], "")
            return ([{"title": "Foo Release Notes",
                      "url": "https://doc.foo.dev/releases",
                      "snippet": "文档"}], "")

        with mock.patch.object(_web_search._searxng_search, "available",
                               return_value=True), \
                mock.patch.object(_web_search._searxng_search, "search",
                                  side_effect=fake_search), \
                mock.patch.object(_web_search, "_anysearch_items",
                                  return_value=([], "")):
            merged, _label, _note = _web_search._gather_search(
                {"query": "foo 新特性", "max_results": 5}, cfg)
        self.assertTrue(any(call.get("query", "").startswith(
            "site:doc.foo.dev") for call in calls))
        self.assertEqual(merged[0]["_source_label"], "官方")

    def test_realtime_sort_prefers_fresh_media(self):
        items = _web_search._merge_results([("SearXNG", [
            {"title": "旧官方", "url": "https://blog.rust-lang.org/2025/01/01/x",
             "published_at": "2025-01-01"},
            {"title": "新报道", "url": "https://www.reuters.com/world/x",
             "published_at": "2026-12-18"},
        ])], 5, "最新 rust 新闻")
        self.assertEqual([item["title"] for item in items],
                         ["新报道", "旧官方"])

        items = _web_search._merge_results([("SearXNG", [
            {"title": "旧官方", "url": "https://blog.rust-lang.org/2025/01/01/x",
             "published_at": "2025-01-01"},
            {"title": "新报道", "url": "https://www.reuters.com/world/x",
             "published_at": "2026-12-18"},
        ])], 5, "rust 是什么")
        self.assertEqual(items[0]["title"], "旧官方")

    def test_runtime_hints(self):
        hints = _web_search._runtime_hints(
            [{"_source_score": 1}], "最新 AI 新闻")
        self.assertTrue(any("两个独立来源" in hint for hint in hints))
        self.assertTrue(any("official_domain" in hint for hint in hints))

        hints = _web_search._runtime_hints(
            [{"_source_score": 3}], "最新 AI 新闻")
        self.assertTrue(any("两个独立来源" in hint for hint in hints))
        self.assertFalse(any("official_domain" in hint for hint in hints))

        self.assertEqual(
            _web_search._runtime_hints([{"_source_score": 3}], "Rust 特性"),
            [])

    def test_low_quality_source_filtered(self):
        items = _web_search._merge_results([("SearXNG", [
            {"title": "低质", "url": "https://friday-go.icu/x"},
            {"title": "Rust Blog",
             "url": "https://blog.rust-lang.org/2026/11/12/Rust-1.100.0/"},
        ])], 5)
        self.assertEqual([item["title"] for item in items], ["Rust Blog"])

    def test_official_source_priority_and_search(self):
        import unittest.mock as mock
        cfg = self.cfg()
        calls = []

        def fake_search(args, cfg):
            calls.append(dict(args))
            query = args.get("query", "")
            if query.startswith("site:"):
                return ([{"title": "Qwen3 官方模型卡",
                          "url": "https://qwenlm.github.io/blog/qwen3/",
                          "snippet": "官方内容", "published_at": "2026-12-01"}], "")
            return ([{"title": "Qwen3 小模型讨论 - CSDN",
                      "url": "https://blog.csdn.net/a/1",
                      "snippet": "二手总结", "published_at": "2026-12-01"}], "")

        with mock.patch.object(_web_search._searxng_search, "available",
                               return_value=True), \
                mock.patch.object(_web_search._searxng_search, "search",
                                  side_effect=fake_search), \
                mock.patch.object(_web_search, "_anysearch_items",
                                  return_value=([], "")):
            items, label, note = _web_search._gather_search(
                {"query": "最近比较火的小模型", "max_results": 5}, cfg)
        self.assertTrue(any(call.get("query", "").startswith(
            "site:qwenlm.github.io") for call in calls))
        self.assertEqual(items[0]["url"], "https://qwenlm.github.io/blog/qwen3/")
        self.assertEqual(items[0]["_source_label"], "官方")
        formatted = _web_search._format_items(items, cfg=cfg, provider=label)
        self.assertIn("来源等级: 官方", formatted)
        self.assertIn("二手", formatted)

    def test_recency_date_gate(self):
        self.assertIn("最新可核验日期", _web_search._recency_note(
            [{"published_at": "2024-01-01"}], "最近"))
        self.assertEqual(_web_search._recency_note(
            [{"published_at": "2999-01-01"}], "最近"), "")
        self.assertEqual(_web_search._recency_note(
            [{"published_at": "2024-01-01"}], "普通查询"), "")
        self.assertEqual(_web_search._recency_note(
            [{"title": "无日期"}], "最近"), "")

    def test_web_search_auto_reads_top_page(self):
        page = ("<html><head><title>任贤齐页面</title></head>"
                "<body><p>任贤齐测试正文</p></body></html>").encode("utf-8")
        page_srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page))
        search_data = {"results": [{
            "title": "任贤齐搜索结果",
            "url": page_srv.base_url + "/ren",
            "content": "搜索摘要",
            "publishedDate": "2026-12-01T00:00:00",
        }]}

        def search_responder(method, path, body):
            return 200, {"Content-Type": "application/json"}, json.dumps(
                search_data, ensure_ascii=False).encode("utf-8")

        search_srv = self.web_server(search_responder)
        cfg = self.cfg()
        cfg.searxng_url = search_srv.base_url
        cfg.search_read_top = 1
        import unittest.mock as mock
        with mock.patch.object(_web_search, "_anysearch_items",
                               return_value=([], "")), \
                mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_search", {"query": "任贤齐"}, cfg)
        self.assertIn("R1. 任贤齐搜索结果", out)
        self.assertIn("已自动读取的页面来源", out)
        self.assertIn("来源编号: [S1]", out)
        self.assertIn("任贤齐测试正文", out)
        self.assertEqual(len(cfg._sources), 1)
        self.assertTrue(cfg._sources[0]["url"].endswith("/ren"))

    def test_web_read_registers_source_and_reuses_id(self):
        page = (b"<html><head><title>Source Page</title></head>"
                b"<body><p>hello</p></body></html>")
        srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page))
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute(
                "web_read", {"url": srv.base_url + "/page"}, cfg)
        self.assertIn("来源编号: [S1]", out)
        self.assertIn("Source Page", out)
        self.assertEqual(len(cfg._sources), 1)
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute(
                "web_read", {"url": srv.base_url + "/page"}, cfg)
        self.assertIn("来源编号: [S1]", out)
        self.assertEqual(len(cfg._sources), 1)

    def test_web_search_missing_published_warning(self):
        data = {"code": 0, "data": {"results": [
            {"title": "旧闻", "url": "https://example.com/old",
             "snippet": "内容"},
        ]}}
        out = _web_search._format(data)
        self.assertIn("发布时间: 未提供", out)
        self.assertIn("均未提供发布时间", out)

    def test_web_search_errors(self):
        def quota_responder(method, path, body):
            data = {"code": -1, "message": "Daily free quota exhausted.",
                    "request_id": "req-quota"}
            return 402, {"Content-Type": "application/json"}, json.dumps(
                data).encode("utf-8")

        srv = self.web_server(quota_responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_web_search, "SEARCH_URL",
                               srv.base_url + "/v1/search"):
            out = _tools.execute("web_search", {"query": "x"}, cfg)
        self.assertIn("免费额度", out)

        def auth_responder(method, path, body):
            return 401, {"Content-Type": "application/json"}, json.dumps(
                {"code": -1, "message": "Invalid API key."}).encode("utf-8")

        srv2 = self.web_server(auth_responder)
        cfg2 = self.cfg()
        cfg2.anysearch_api_key = "bad-key"
        with mock.patch.object(_web_search, "SEARCH_URL",
                               srv2.base_url + "/v1/search"):
            out = _tools.execute("web_search", {"query": "x"}, cfg2)
        self.assertIn("API Key 无效", out)
        self.assertIn("缺少 query", _web_search.run({"query": ""}, cfg))

    def test_web_read_html_to_text(self):
        page = (
            "<html><head><title>Test &amp; Page</title>"
            "<style>.x{display:none}</style>"
            "<script>alert('bad')</script></head>"
            "<body><h1>Main</h1><p>Hello &amp; world</p><p>Second</p>"
            "</body></html>"
        ).encode("utf-8")

        def responder(method, path, body):
            return 200, {"Content-Type": "text/html; charset=utf-8"}, page

        srv = self.web_server(responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_read", {"url": srv.base_url + "/page"}, cfg)
        self.assertIn("Test & Page", out)
        self.assertIn("Main", out)
        self.assertIn("Hello & world", out)
        self.assertIn("Second", out)
        self.assertNotIn("alert('bad')", out)
        self.assertNotIn(".x{display:none}", out)
        self.assertIn("外部网页内容", out)
        self.assertEqual(srv.requests[0]["method"], "GET")

    def test_web_read_retries_wrong_html_suffix(self):
        import unittest.mock as mock
        page = (b"<html><head><title>Rust 1.100.0</title></head>"
                b"<body><p>features</p></body></html>")

        def responder(method, path, body):
            if path == "/2026/11/12/Rust-1.100.0/":
                return 200, {"Content-Type": "text/html; charset=utf-8"}, page
            return 404, {"Content-Type": "text/html"}, b"not found"

        srv = self.web_server(responder)
        cfg = self.cfg()
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_read", {
                "url": srv.base_url + "/2026/11/12/Rust-1.100.0.html"}, cfg)
        self.assertIn("features", out)
        self.assertEqual(len(srv.requests), 3)

    def test_web_read_404_hint(self):
        import unittest.mock as mock
        srv = self.web_server(lambda method, path, body: (
            404, {"Content-Type": "text/html"}, b"not found"))
        cfg = self.cfg()
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_read", {
                "url": srv.base_url + "/missing"}, cfg)
        self.assertIn("HTTP 404", out)
        self.assertIn("原标题链接", out)

    def test_web_read_release_index_note(self):
        import unittest.mock as mock
        page = (b"<html><head><title>The Rust Release Announcements</title>"
                b"</head><body><p>1.100.1</p></body></html>")

        def responder(method, path, body):
            return 200, {"Content-Type": "text/html; charset=utf-8"}, page

        srv = self.web_server(responder)
        cfg = self.cfg()
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_read", {
                "url": srv.base_url + "/releases/"}, cfg)
        self.assertIn("版本发布索引页", out)
        self.assertIn("不含具体特性", out)

    def test_web_read_extracts_page_date(self):
        import unittest.mock as mock
        page = (b"<html><head><meta property=\"article:published_time\" "
                b"content=\"2026-12-18T10:00:00Z\"><title>Dated</title>"
                b"</head><body><p>hello</p></body></html>")

        def responder(method, path, body):
            return 200, {"Content-Type": "text/html; charset=utf-8"}, page

        srv = self.web_server(responder)
        cfg = self.cfg()
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute("web_read", {
                "url": srv.base_url + "/dated"}, cfg)
        self.assertIn("页面日期: 2026-12-18T10:00:00Z", out)
        self.assertEqual(cfg._sources[0]["published"], "2026-12-18T10:00:00Z")

    def test_web_read_truncates_and_blocks_unsafe_urls(self):
        long_text = ("x" * 1200).encode("utf-8")

        def responder(method, path, body):
            return 200, {"Content-Type": "text/plain; charset=utf-8"}, long_text

        srv = self.web_server(responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None):
            out = _tools.execute(
                "web_read", {"url": srv.base_url + "/long", "max_chars": 500}, cfg)
        self.assertIn("已截断", out)

        for url in ("file:///etc/passwd", "http://127.0.0.1/secret",
                    "http://localhost/", "http://169.254.169.254/latest/meta-data"):
            with self.assertRaises(ValueError):
                _web_read._validate_url(url)

    def test_web_read_firecrawl_preferred_and_fallback(self):
        cfg = self.cfg()
        cfg.firecrawl_api_key = "fc-test"
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_firecrawl_read",
                               return_value="来源: Firecrawl\n\n正文内容") as fc, \
                mock.patch.object(_web_read._OPENER, "open") as opener:
            out = _tools.execute("web_read", {"url": "https://example.com/x"}, cfg)
        self.assertIn("Firecrawl", out)
        self.assertIn("正文内容", out)
        opener.assert_not_called()

        # Firecrawl 失败(返回 None) → 回退原有直抓
        page = b"<html><body><p>direct fetch ok</p></body></html>"
        srv = self.web_server(lambda m, p, b: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page))
        with mock.patch.object(_web_read, "_validate_url", return_value=None), \
                mock.patch.object(_web_read, "_firecrawl_read", return_value=None):
            out = _tools.execute("web_read", {"url": srv.base_url + "/p"}, cfg)
        self.assertIn("direct fetch ok", out)
        self.assertNotIn("Firecrawl", out)

        # 无 key → 根本不尝试 Firecrawl
        cfg2 = self.cfg()
        with mock.patch.object(_web_read, "_firecrawl_key", return_value=""), \
                mock.patch.object(_web_read, "_firecrawl_read") as fc:
            _tools.execute("web_read", {"url": srv.base_url + "/p"}, cfg2)
        fc.assert_not_called()

    def test_web_network_errors_are_reported(self):
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_http_search.urllib.request, "urlopen",
                               side_effect=http.client.IncompleteRead(b"x")) as opener, \
                mock.patch.object(_http_search.time, "sleep", return_value=None):
            out = _web_search.run({"query": "x"}, cfg)
        self.assertIn("搜索失败", out)
        self.assertEqual(opener.call_count, 2)

        with mock.patch.object(_web_read, "_validate_url", return_value=None), \
                mock.patch.object(_web_read, "_firecrawl_key", return_value=""), \
                mock.patch.object(_web_read._OPENER, "open",
                                  side_effect=http.client.IncompleteRead(b"x")):
            out = _tools.execute("web_read",
                                 {"url": "https://example.com/"}, cfg)
        self.assertIn("读取失败", out)

    def test_web_read_blocks_unsafe_redirect(self):
        def responder(method, path, body):
            if path == "/start":
                return 302, {"Location": "/blocked"}, b""
            return 200, {"Content-Type": "text/plain"}, b"secret"

        def validate(url):
            if "blocked" in url:
                raise ValueError("拒绝访问内网地址")
            return None

        srv = self.web_server(responder)
        cfg = self.cfg()
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", side_effect=validate):
            out = _tools.execute("web_read",
                                 {"url": srv.base_url + "/start"}, cfg)
        self.assertIn("拒绝访问内网地址", out)
        self.assertNotIn("secret", out)

    def test_web_read_converts_github_blob_to_raw(self):
        self.assertEqual(
            _web_read._github_to_raw(
                "https://github.com/o/r/blob/main/dir/a.py#L10"),
            "https://raw.githubusercontent.com/o/r/main/dir/a.py")
        self.assertEqual(
            _web_read._github_to_raw("https://www.github.com/o/r/blob/v1/x.md?raw=1"),
            "https://raw.githubusercontent.com/o/r/v1/x.md?raw=1")
        for url in ("https://example.com/a/blob/b",
                    "https://github.com/o/r",
                    "https://github.com/o/r/tree/main/dir"):
            self.assertEqual(_web_read._github_to_raw(url), url)

    def test_web_search_auto_read_waterfill(self):
        pages = ["x" * 100, "y" * 10000, "z" * 300]
        out = _web_search._waterfill(pages, 2500)
        self.assertEqual(out[0], pages[0])  # 短页完整保留
        self.assertEqual(out[2], pages[2])
        self.assertIn("已截断", out[1])
        total = sum(len(p) for p in out)
        self.assertLess(total, 2500 + 100)
        self.assertEqual(_web_search._waterfill([], 100), [])

    def test_run_search_tasks_deadline_drops_slow_backend(self):
        import unittest.mock as mock

        def fast(args, cfg):
            return [{"title": "ok", "url": "https://a"}], ""

        def slow(args, cfg):
            time.sleep(1.0)
            return [{"title": "late", "url": "https://b"}], ""

        tasks = [("Slow", slow, {}), ("Fast", fast, {})]
        cfg = self.cfg()
        start = time.time()
        with mock.patch.object(_web_search, "SEARCH_DEADLINE", 0.2):
            results = _web_search._run_search_tasks(tasks, cfg)
        self.assertLess(time.time() - start, 0.9)
        self.assertEqual([name for name, _, _ in results], ["Slow", "Fast"])
        self.assertEqual(results[0][1], [])
        self.assertIn("超时", results[0][2])
        self.assertEqual(results[1][1][0]["title"], "ok")
        self.assertEqual(results[1][2], "")

    def test_auto_read_pages_returns_early_when_enough(self):
        import unittest.mock as mock
        result = "\n".join(
            f"R{i}. t\n   URL: https://example.com/{i}" for i in range(1, 5))
        calls = []

        def fake_run(args, cfg):
            calls.append(args["url"])
            if args["url"].endswith(("/1", "/2")):
                return f"来源编号: [S{len(calls)}]\n正文 {args['url']}"
            time.sleep(2.0)
            return "来源编号: [S9]\n正文 慢页面"

        cfg = self.cfg()
        cfg.search_read_top = 2
        start = time.time()
        with mock.patch.object(_web_read, "run", side_effect=fake_run), \
                mock.patch.object(_web_search, "AUTO_READ_DEADLINE", 0.4):
            out = _web_search._auto_read_pages(result, cfg, 2)
        self.assertLess(time.time() - start, 1.0)
        self.assertIn("已自动读取的页面来源", out)
        self.assertIn("正文 https://example.com/1", out)
        self.assertIn("正文 https://example.com/2", out)
        self.assertNotIn("慢页面", out)


class ModelTests(AgentTestCase):
    def test_chat_usage_and_payload(self):
        srv = self.server(final("hi", usage_obj=make_usage(10, 5, 4)))
        cfg = self.cfg(url=srv.url, max_tokens=77, reasoning="high")
        msg = agent.chat([{"role": "user", "content": "x"}], cfg)
        self.assertEqual(msg["content"], "hi")
        self.assertEqual(msg["_usage"]["total_tokens"], 15)
        request = srv.requests[0]
        self.assertEqual(request["max_tokens"], 77)
        self.assertEqual(request["reasoning_effort"], "high")
        self.assertFalse(request["stream"])
        self.assertEqual(len(request["tools"]), 16 + int(_browser.available(cfg)))
        self.assertNotIn("stream_options", request)

    def test_chat_tools_false_and_reasoning_omitted(self):
        srv = self.server(final("摘要"))
        cfg = self.cfg(url=srv.url, reasoning="")
        agent.chat([{"role": "user", "content": "x"}], cfg, tools=False,
                   stream=False, reasoning="", max_tokens=321, label="压缩上下文")
        request = srv.requests[0]
        self.assertNotIn("tools", request)
        self.assertNotIn("tool_choice", request)
        self.assertNotIn("reasoning_effort", request)
        self.assertFalse(request["stream"])
        self.assertEqual(request["max_tokens"], 321)

    def test_http_retry_500(self):
        srv = self.server((500, {"error": "busy"}),
                          final("ok", usage_obj=make_usage(3, 1)))
        cfg = self.cfg(url=srv.url, retries=1)
        import unittest.mock as mock
        with mock.patch.object(agent.time, "sleep", return_value=None):
            with captured() as (out, err):
                msg = agent.chat([{"role": "user", "content": "x"}], cfg)
        self.assertEqual(msg["content"], "ok")
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("重试", err.getvalue())

    def test_streaming_retries_http_500(self):
        srv = self.server((500, {"error": "busy"}), sse_text("streamed"))
        cfg = self.cfg(url=srv.url, stream=True, context=100000, retries=1)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        import unittest.mock as mock
        with mock.patch.object(_llm.time, "sleep", return_value=None):
            with captured() as (out, err):
                self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("streamed", out.getvalue())

    def test_http_4xx_not_retried(self):
        srv = self.server((400, {"error": "bad"}))
        cfg = self.cfg(url=srv.url, retries=2)
        import unittest.mock as mock
        with mock.patch.object(agent.time, "sleep", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                agent.chat([{"role": "user", "content": "x"}], cfg)
        self.assertIn("HTTP 400", str(ctx.exception))
        self.assertEqual(len(srv.requests), 1)

    def test_retry_delay_has_jitter(self):
        import unittest.mock as mock
        with mock.patch.object(_llm.random, "uniform", return_value=0.75):
            self.assertAlmostEqual(_llm._retry_delay(0), 0.75)
            self.assertAlmostEqual(_llm._retry_delay(2), 3.0)
            self.assertAlmostEqual(_llm._retry_delay(10), 6.0)

    def test_chat_format_error(self):
        srv = self.server({"choices": []})
        cfg = self.cfg(url=srv.url)
        with self.assertRaises(RuntimeError) as ctx:
            agent.chat([{"role": "user", "content": "x"}], cfg)
        self.assertIn("模型响应格式异常", str(ctx.exception))

    def test_tool_loop_write_read(self):
        srv = self.server(
            tool_response(("write_file", {"path": "hello.py",
                                          "content": "print('hi')\n"})),
            tool_response(("read_file", {"path": "hello.py"})),
            final("完成", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "创建 hello.py"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        with open(os.path.join(self.root, "hello.py"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "print('hi')\n")
        self.assertIn("✻ 完成 [3]", out.getvalue())
        self.assertIn("完成", out.getvalue())
        second_messages = srv.requests[1]["messages"]
        self.assertEqual(second_messages[-2]["role"], "assistant")
        self.assertIn("tool_calls", second_messages[-2])
        self.assertEqual(second_messages[-1]["role"], "tool")
        self.assertEqual(second_messages[-1]["tool_call_id"], "call_1")
        self.assertIn("tokens:", err.getvalue())

    def test_citation_source_rendering(self):
        page = (b"<html><head><title>Source Page</title></head>"
                b"<body><p>hello</p></body></html>")
        web_srv = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page))
        srv = self.server(
            tool_response(("web_read", {"url": web_srv.base_url + "/p"})),
            final("皮卡鱼是开源引擎 [S1]。"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "介绍"}]
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertIn("参考来源", out.getvalue())
        self.assertIn("[S1]", out.getvalue())
        self.assertIn("Source Page", out.getvalue())
        self.assertIn(web_srv.base_url + "/p", out.getvalue())

    def test_search_details_terminal_and_multi_read(self):
        page1 = ("<html><head><title>页面一</title></head>"
                 "<body><p>正文一</p></body></html>").encode("utf-8")
        page2 = ("<html><head><title>页面二</title></head>"
                 "<body><p>正文二</p></body></html>").encode("utf-8")
        srv1 = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page1))
        srv2 = self.web_server(lambda method, path, body: (
            200, {"Content-Type": "text/html; charset=utf-8"}, page2))
        srv = self.server(
            tool_response(("web_read", {"url": srv1.base_url + "/one"}),
                          ("web_read", {"url": srv2.base_url + "/two"})),
            final("两个页面 [S1][S2]"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读两个页面"}]
        import unittest.mock as mock
        with mock.patch.object(_web_read, "_validate_url", return_value=None), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertIn("来源编号: [S1]", tool_messages[0]["content"])
        self.assertIn("来源编号: [S2]", tool_messages[1]["content"])
        self.assertIn("参考来源", out.getvalue())
        self.assertIn("http://", out.getvalue())
        # 并行只读的每个调用都要有自己的工具行，不能只剩一个 ✓
        self.assertEqual(out.getvalue().count("→ web_read"), 2)
        self.assertNotIn("✓", [line.strip() for line in out.getvalue().splitlines()])

    def test_multi_read_runs_in_parallel(self):
        import unittest.mock as mock
        page = b"<html><body><p>\xe6\xad\xa3\xe6\x96\x87</p></body></html>"

        def slow(method, path, body):
            time.sleep(0.5)
            return 200, {"Content-Type": "text/html; charset=utf-8"}, page

        srv1 = self.web_server(slow)
        srv2 = self.web_server(slow)
        srv = self.server(
            tool_response(("web_read", {"url": srv1.base_url + "/a"}),
                          ("web_read", {"url": srv2.base_url + "/b"})),
            final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读两个慢页面"}]
        start = time.time()
        with mock.patch.object(_web_read, "_validate_url", return_value=None), \
                mock.patch.object(_web_read, "_firecrawl_read", return_value=None), \
                captured():
            ok = agent.run_turn(messages, cfg)
        elapsed = time.time() - start
        self.assertTrue(ok)
        self.assertLess(elapsed, 0.9)  # 串行需 1.0s+，并行约 0.5s
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertEqual(tool_messages[0]["tool_call_id"],
                         messages[2]["tool_calls"][0]["id"])
        self.assertEqual(tool_messages[1]["tool_call_id"],
                         messages[2]["tool_calls"][1]["id"])

    def test_multi_local_reads_run_in_parallel(self):
        import unittest.mock as mock
        for name in ("a.txt", "b.txt"):
            with open(os.path.join(self.root, name), "w",
                      encoding="utf-8") as f:
                f.write(name)

        def slow_read(a, cfg):
            time.sleep(0.5)
            return f"内容 {a.get('path')}"

        srv = self.server(
            tool_response(("read_file", {"path": "a.txt"}),
                          ("read_file", {"path": "b.txt"})),
            final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读两个文件"}]
        start = time.time()
        with mock.patch.dict(_tools._HANDLERS, {"read_file": slow_read}), \
                captured():
            ok = agent.run_turn(messages, cfg)
        elapsed = time.time() - start
        self.assertTrue(ok)
        self.assertLess(elapsed, 0.9)  # 串行需 1.0s+，并行约 0.5s
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertIn("内容 a.txt", tool_messages[0]["content"])
        self.assertIn("内容 b.txt", tool_messages[1]["content"])
        calls = messages[2]["tool_calls"]
        self.assertEqual([m["tool_call_id"] for m in tool_messages],
                         [c["id"] for c in calls])

    def test_multi_local_reads_merge_state(self):
        for name in ("a.txt", "b.txt"):
            with open(os.path.join(self.root, name), "w",
                      encoding="utf-8") as f:
                f.write("alpha\n")

        srv = self.server(
            tool_response(("read_file", {"path": "a.txt"}),
                          ("read_file", {"path": "b.txt"})),
            final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读两个文件"}]
        with captured():
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        states = getattr(cfg, "_file_states", {})
        for name in ("a.txt", "b.txt"):
            self.assertIn(os.path.realpath(os.path.join(self.root, name)),
                          states)
        self.assertEqual(cfg._last_read_path, "b.txt")
        out = agent.execute("edit_file", {
            "path": "a.txt", "old_string": "alpha", "new_string": "ALPHA"},
            cfg)
        self.assertIn("已替换 1 处", out)

    def test_multi_local_reads_cover_grep_glob_list_dir(self):
        with open(os.path.join(self.root, "a.txt"), "w",
                  encoding="utf-8") as f:
            f.write("alpha\n")
        with open(os.path.join(self.root, "b.txt"), "w",
                  encoding="utf-8") as f:
            f.write("beta\n")
        srv = self.server(
            tool_response(("grep", {"pattern": "alpha"}),
                          ("glob", {"pattern": "*.txt"}),
                          ("list_dir", {})),
            final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "检索文件"}]
        with captured():
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 3)
        self.assertNotIn("已跳过", tool_messages[0]["content"])
        self.assertIn("alpha", tool_messages[0]["content"])
        self.assertIn("a.txt", tool_messages[1]["content"])
        self.assertIn("a.txt", tool_messages[2]["content"])

    def test_multi_web_calls_propagate_web_flags(self):
        import unittest.mock as mock

        srv = self.server(
            tool_response(("web_search", {"query": "普通查询"}),
                          ("web_search", {"query": "最新新闻"})),
            final("没有引用的回答"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "搜一下"}]

        def fake_run(a, c):
            c._turn_web_used = True
            if "新闻" in a.get("query", ""):
                c._turn_realtime_web = True
            return "搜索结果"

        with mock.patch.object(_web_search, "run", side_effect=fake_run), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertTrue(cfg._turn_web_used)
        self.assertTrue(cfg._turn_realtime_web)
        self.assertIn("本次使用了联网工具", out.getvalue())
        self.assertIn("新闻/实时类查询", out.getvalue())

    def test_multi_read_exception_keeps_order(self):
        import unittest.mock as mock

        srv = self.server(
            tool_response(("web_read", {"url": "https://example.com/a"}),
                          ("web_read", {"url": "https://example.com/b"})),
            final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读两个页面"}]

        def fake_run(a, c):
            if str(a.get("url", "")).endswith("/b"):
                raise RuntimeError("boom")
            return "页面A"

        with mock.patch.object(_web_read, "run", side_effect=fake_run), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 2)
        self.assertIn("页面A", tool_messages[0]["content"])
        self.assertIn("工具执行失败", tool_messages[1]["content"])
        calls = messages[2]["tool_calls"]
        self.assertEqual(tool_messages[0]["tool_call_id"], calls[0]["id"])
        self.assertEqual(tool_messages[1]["tool_call_id"], calls[1]["id"])

    def test_multi_web_calls_skip_extra(self):
        import unittest.mock as mock

        specs = [("web_read", {"url": f"https://example.com/{i}"})
                 for i in range(5)]
        srv = self.server(tool_response(*specs), final("ok"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读五个页面"}]
        with mock.patch.object(_web_read, "run", return_value="页面内容"), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertEqual(len(tool_messages), 5)
        self.assertEqual(tool_messages[0]["content"], "页面内容")
        self.assertEqual(
            len([m for m in tool_messages if "已跳过" in m["content"]]), 4)
        calls = messages[2]["tool_calls"]
        self.assertEqual([m["tool_call_id"] for m in tool_messages],
                         [c["id"] for c in calls])

    def test_search_details_ui(self):
        ui = _ui.Terminal(no_color=True, no_spinner=True)
        with captured() as (out, err):
            ui.search_details([
                {"title": "标题 A", "url": "https://example.com/a",
                 "published_at": "2026-12-01"},
                {"title": "标题 B", "url": "https://example.com/b"},
            ])
        text = out.getvalue()
        self.assertIn("标题 A", text)
        self.assertIn("2026-12-01", text)
        self.assertIn("标题 B", text)
        self.assertIn("日期未提供", text)
        self.assertNotIn("https://example.com", text)

    def test_web_search_terminal_details(self):
        srv = self.server(
            tool_response(("web_search", {"query": "任贤齐"})),
            final("完成"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "搜索任贤齐"}]
        items = [{"title": "结果 A", "url": "https://example.com/a",
                  "snippet": "摘要", "published_at": "2026-12-01"}]
        import unittest.mock as mock
        with mock.patch.object(_web_search, "_anysearch_items",
                               return_value=(items, "")), \
                captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        text = out.getvalue()
        self.assertIn("搜索结果（标题 / 日期）", text)
        self.assertIn("结果 A", text)
        self.assertIn("2026-12-01", text)
        self.assertNotIn("https://example.com/a", text)

    def test_tool_invalid_json(self):
        srv = self.server(tool_response(("write_file", "{bad")), final("好的"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        tool_messages = [m for m in messages if m.get("role") == "tool"]
        self.assertIn("不是合法的 JSON", tool_messages[0]["content"])
        self.assertIn("工具参数不是合法", out.getvalue())

    def test_lenient_tool_arguments(self):
        srv = self.server(
            tool_response(("write_file",
                           "```json\n{\"path\": \"a.txt\", "
                           "\"content\": \"x\"}\n```")),
            tool_response(("write_file",
                           "{'path': 'b.txt', 'content': 'y'}")),
            tool_response(("write_file",
                           '{"path": "c.txt", "content": "z"} (完成)')),
            final("完成", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        for name, expected in (("a.txt", "x"), ("b.txt", "y"), ("c.txt", "z")):
            with open(os.path.join(self.root, name), encoding="utf-8") as f:
                self.assertEqual(f.read(), expected)

    def test_context_fitted_max_tokens(self):
        srv = self.server(final("ok"))
        cfg = self.cfg(url=srv.url, context=2000, max_tokens=8192)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x" * 4000}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        budget = srv.requests[0]["max_tokens"]
        self.assertLess(budget, 8192)
        self.assertGreaterEqual(budget, 256)

    def test_reminder_not_counted_as_user_turn(self):
        cfg = self.cfg()
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": _llm.REMINDER_MARK + "请先播报进展"},
            {"role": "assistant", "content": "a3"},
        ]
        snapshot = [dict(m) for m in messages]
        # 注入的提醒不是用户轮次, 保留最近 2 轮时不应压缩
        self.assertEqual(agent._compact_history(messages, cfg, 2), (False, None))
        self.assertEqual(messages, snapshot)

    def test_max_steps(self):
        srv = self.server(tool_response(("list_dir", {"path": "."})))
        cfg = self.cfg(url=srv.url, max_steps=1)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertFalse(ok)
        self.assertIn("达到最大步数(1)", out.getvalue())
        # 截断时工具结果已配对，不会留下悬空 tool_calls
        self.assertEqual(messages[2]["role"], "assistant")
        self.assertEqual(messages[3]["role"], "tool")
        self.assertEqual(messages[3]["tool_call_id"],
                         messages[2]["tool_calls"][0]["id"])

    def test_silent_tool_steps_get_narration_reminder(self):
        # 连续 5 步只调工具零播报 → 第 6 次请求末尾注入系统提醒
        silent = [tool_response(("list_dir", {"path": "."})) for _ in range(5)]
        srv = self.server(*silent, final("完成", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 6)
        last = srv.requests[5]["messages"]
        self.assertEqual(last[-1]["role"], "user")
        self.assertIn("系统提醒", last[-1]["content"])
        # 播报过一次就清零计数, 不连续注入
        self.assertNotIn("系统提醒", srv.requests[1]["messages"][-1].get("content", ""))

    def test_tool_turn_narration_displayed(self):
        # 非流式工具轮带正文(进展播报) → 要显示, 不能只进历史
        narrated = completion({"role": "assistant", "content":
                               "现在查看目录结构, 下一步定位 worker 配置",
                               "tool_calls": [{"id": "call_1", "type": "function",
                                               "function": {"name": "list_dir",
                                                            "arguments": "{\"path\": \".\"}"}}]},
                              "tool_calls")
        srv = self.server(narrated, final("完成", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        out_text = out.getvalue()
        self.assertIn("💬", out_text)
        self.assertIn("现在查看目录结构", out_text)
        self.assertIn("✻ 完成", out_text)

    def test_plain_chat_no_header(self):
        srv = self.server(final("你好"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "hi"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertIn("你好", out.getvalue())
        self.assertNotIn("完成", out.getvalue())

    def test_finish_reason_length_auto_retry(self):
        srv = self.server(final("", finish="length", usage_obj=make_usage(100, 100)),
                          final("完整回答", usage_obj=make_usage(100, 50)))
        cfg = self.cfg(url=srv.url, max_tokens=100)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertEqual(len(srv.requests), 2)
        self.assertEqual(srv.requests[0]["max_tokens"], 100)
        self.assertEqual(srv.requests[1]["max_tokens"], 200)
        self.assertEqual(srv.requests[1]["messages"], messages[:2])
        self.assertIn("自动提高额度重试", out.getvalue())
        self.assertIn("完整回答", out.getvalue())

    def test_finish_reason_length_no_auto_retry(self):
        srv = self.server(final("", finish="length"))
        cfg = self.cfg(url=srv.url, max_tokens=100, auto_retry=False)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertFalse(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 1)
        self.assertIn("max_tokens=100", out.getvalue())

    def test_empty_response_auto_retry(self):
        import unittest.mock as mock

        srv = self.server(final("", finish="stop"), final("终于有内容了"))
        cfg = self.cfg(url=srv.url, retries=1)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with mock.patch.object(_cli.time, "sleep") as sleep:
            with captured() as (out, err):
                ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("空响应", out.getvalue())
        self.assertIn("重试", out.getvalue())
        self.assertIn("终于有内容了", out.getvalue())
        sleep.assert_called_once()

    def test_empty_response_retry_exhausted(self):
        import unittest.mock as mock

        srv = self.server(final("", finish="stop"), final("", finish="stop"))
        cfg = self.cfg(url=srv.url, retries=1)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with mock.patch.object(_cli.time, "sleep"):
            with captured() as (out, err):
                ok = agent.run_turn(messages, cfg)
        self.assertFalse(ok)
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("已重试 1 次", out.getvalue())

    def test_finish_reason_length_truncated_tool_call(self):
        srv = self.server(
            tool_response(("write_file", {"path": "x.txt", "content": "x"}),
                          finish="length"),
            final("好了"))
        cfg = self.cfg(url=srv.url, max_tokens=100)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(os.path.join(self.root, "x.txt")))
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("自动提高额度重试", out.getvalue())

    def test_finish_reason_length_tool_call_still_truncated(self):
        srv = self.server(
            tool_response(("write_file", {"path": "x.txt", "content": "a"}),
                          finish="length"),
            tool_response(("write_file", {"path": "y.txt", "content": "b"}),
                          finish="length"))
        cfg = self.cfg(url=srv.url, max_tokens=100)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertFalse(agent.run_turn(messages, cfg))
        self.assertIn("工具调用不完整", out.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.root, "x.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "y.txt")))
        self.assertEqual(len(messages), 2)

    def test_finish_reason_length_with_content(self):
        # 非流式/未输出正文时，正文被截断也会自动重试一次
        srv = self.server(final("部分内容", finish="length"),
                          final("完整内容", finish="length"))
        cfg = self.cfg(url=srv.url)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 2)
        self.assertIn("自动提高额度重试", out.getvalue())
        self.assertIn("可能被截断", out.getvalue())
        self.assertIn("完整内容", out.getvalue())

    def test_usage_display(self):
        srv = self.server(final("hi", usage_obj=make_usage(1234, 56, 1000)))
        cfg = self.cfg(url=srv.url, context=100000)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        text = err.getvalue()
        self.assertIn("tokens: in 1,234 + out 56 = 1,290", text)
        self.assertIn("缓存 1,000", text)
        self.assertIn("上下文 100,000", text)

    def test_streaming_text(self):
        srv = self.server(sse_text("流式回答", usage_obj=make_usage(10, 4)))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(out.getvalue().count("流式回答"), 1)
        self.assertIn("流式回答", out.getvalue())
        request = srv.requests[0]
        self.assertTrue(request["stream"])
        self.assertEqual(request["stream_options"], {"include_usage": True})
        self.assertIn("tokens:", err.getvalue())

    def test_usage_line_below_non_streamed_answer(self):
        import unittest.mock as mock

        srv = self.server(final("回答正文", usage_obj=make_usage(5, 2)))
        cfg = self.cfg(url=srv.url, context=100000)

        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        sink = FakeTTY()
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with mock.patch.object(sys, "stderr", sink), \
                contextlib.redirect_stdout(sink):
            self.assertTrue(agent.run_turn(messages, cfg))
        text = sink.getvalue()
        self.assertLess(text.index("回答正文"), text.index("tokens: in 5 + out 2 = 7"))

    def test_streaming_has_no_fixed_bar_or_live_line(self):
        import unittest.mock as mock

        srv = self.server(sse_text("第一行\n\n第二行\n",
                                   usage_obj=make_usage(10, 4), split=3))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        cfg.ui.rich = True

        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        sink = FakeTTY()
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with mock.patch.object(sys, "stderr", sink), \
                contextlib.redirect_stdout(sink):
            self.assertTrue(agent.run_turn(messages, cfg))
        text = sink.getvalue()
        self.assertIn("第一行", text)
        # 不再用 ANSI 光标保存/定位画固定底栏，也不在正文中插入估算行
        self.assertNotIn("\033[s", text)
        self.assertNotIn("生成中", text)
        self.assertNotIn("tokens: ~", text)
        self.assertIn("tokens: in 10 + out 4 = 14", text)

    def test_streaming_multiline_sse_data(self):
        first = {"choices": [{"delta": {"content": "多行事件"},
                              "finish_reason": None}]}
        lines = json.dumps(first, ensure_ascii=False, indent=2).splitlines()
        text = "".join("data: " + line + "\n" for line in lines) + "\n"
        text += "data: " + json.dumps(
            {"choices": [{"delta": {}, "finish_reason": "stop"}]}) + "\n\n"
        text += "data: [DONE]\n\n"
        srv = self.server(SSE(text))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(messages[-1]["content"], "多行事件")

    def test_reasoning_display_on_main_screen(self):
        srv = self.server(sse_reasoning_content("先想一下", "答案",
                                                usage_obj=make_usage(10, 4)))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        cfg.show_reasoning = True
        cfg.ui.rich = True
        cfg.ui.color = False
        cfg.ui.spinner_on = False

        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        fake_err = FakeTTY()
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        import unittest.mock as mock
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
            with mock.patch.object(sys, "stderr", fake_err):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        err = fake_err.getvalue()
        self.assertNotIn("\033[?1049h", err)
        self.assertNotIn("\033[?1049l", err)
        self.assertIn("推理中", err)
        self.assertIn("先想一下", err)
        self.assertIn("\033[2A\033[J", err)
        self.assertEqual(messages[-1]["content"], "答案")
        self.assertNotIn("先想一下", messages[-1]["content"])
        self.assertIn("答案", out.getvalue())

    def test_reasoning_display_flag(self):
        cfg = self.cfg()
        self.assertFalse(getattr(cfg, "show_reasoning", True))
        shown = agent.parse_args(["-r", self.root, "--show-reasoning",
                                  "--no-stream"])
        self.assertTrue(shown.show_reasoning)

    def test_streaming_markdown(self):
        srv = self.server(sse_text("# 标题\n\n**粗体**\n",
                                   usage_obj=make_usage(10, 4)))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        text = out.getvalue()
        self.assertIn("标题", text)
        self.assertIn("粗体", text)
        self.assertNotIn("**", text)
        if not agent._HAS_RICH:
            self.assertIn("█ 标题", text)

    def test_streaming_tool_call_and_header(self):
        srv = self.server(
            sse_tool_calls([("write_file", {"path": "s.txt", "content": "s"}, "c1")]),
            sse_text("完成", usage_obj=make_usage(20, 2)))
        cfg = self.cfg(url=srv.url, stream=True, context=100000)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        with open(os.path.join(self.root, "s.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "s")
        text = out.getvalue()
        self.assertIn("✻ 完成 [2]", text)
        self.assertLess(text.index("✻ 完成 [2]"), text.index("完成", text.index("✻ 完成 [2]")))

    def test_streaming_length_auto_retry(self):
        srv = self.server(sse_text("", finish="length", usage_obj=make_usage(100, 100)),
                          sse_text("好", usage_obj=make_usage(100, 2)))
        cfg = self.cfg(url=srv.url, stream=True, max_tokens=100, context=100000)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 2)
        self.assertEqual(srv.requests[1]["max_tokens"], 200)
        self.assertEqual(out.getvalue().count("好"), 1)

    def test_finish_reason_length_streamed_content_not_retried(self):
        srv = self.server(sse_text("部分", finish="length",
                                   usage_obj=make_usage(100, 50)))
        cfg = self.cfg(url=srv.url, stream=True, max_tokens=100, context=100000)
        cfg.ui.rich = True
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "x"}]
        with captured() as (out, err):
            self.assertTrue(agent.run_turn(messages, cfg))
        self.assertEqual(len(srv.requests), 1)
        self.assertIn("可能被截断", out.getvalue())
        self.assertIn("部分", out.getvalue())

    def test_context_probe(self):
        models = {"data": [{"id": agent.DEFAULT_MODEL, "context_length": 262144,
                            "max_model_len": 262144}]}
        srv = self.server(models=models)
        cfg = self.cfg(url=srv.url)
        self.assertEqual(agent._probe_context(cfg), 262144)
        srv2 = self.server()
        cfg2 = self.cfg(url=srv2.url)
        self.assertEqual(agent._probe_context(cfg2), 0)

    def test_context_compaction(self):
        srv = self.server(final("摘要内容"))
        cfg = self.cfg(url=srv.url)
        cfg._last_usage = {"prompt_tokens": 1, "completion_tokens": 1}
        cfg._last_sent_len = 0
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "read_file",
                                          "arguments": "{\"path\":\"a.txt\"}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "file"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "u3"},
        ]
        ok, info = agent._compact_history(messages, cfg, 2)
        self.assertTrue(ok)
        self.assertIn("已压缩", info)
        self.assertEqual(messages[0]["content"], "s")
        self.assertEqual(messages[1]["role"], "user")
        self.assertTrue(messages[1]["content"].startswith(agent.SUMMARY_MARK))
        self.assertEqual([m["content"] for m in messages[2:]], ["u2", "a2", "u3"])
        self.assertIsNone(cfg._last_usage)
        request = srv.requests[0]
        self.assertNotIn("tools", request)
        self.assertFalse(request["stream"])
        self.assertEqual(request["reasoning_effort"], "none")
        self.assertEqual(request["max_tokens"], agent._summary_max_tokens(cfg))
        ok, info = agent._compact_history(messages, cfg, 2)
        self.assertFalse(ok)
        self.assertIsNone(info)

    def test_compact_noop_without_history(self):
        cfg = self.cfg()
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "u1"},
                    {"role": "assistant", "content": "a1"}]
        self.assertEqual(agent._compact_history(messages, cfg, 2), (False, None))

    def test_summary_prompts_keep_user_preferences(self):
        for text in (agent.SUMMARY_INSTRUCTION, agent.HANDOFF_INSTRUCTION):
            self.assertIn("偏好", text)
            self.assertIn("习惯", text)
            self.assertIn("环境配置", text)

    def test_summary_transcript_keeps_first_user_preferences(self):
        older = [{"role": "user",
                  "content": "以后回答都用中文，不要自动 git commit，用 uv 管理依赖"}]
        older += [{"role": "assistant", "content": "x" * 2000} for _ in range(20)]
        transcript = _llm._build_summary_transcript(older, 1500)
        self.assertIn("以后回答都用中文", transcript)
        self.assertIn("更早消息因长度", transcript)

    def test_compact_only_summary_when_few_turns(self):
        srv = self.server(final("更短摘要"))
        cfg = self.cfg(url=srv.url, context=8000, max_tokens=8192)
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": agent.SUMMARY_MARK + "\n"
             + "交接细节" * 400},
            {"role": "user", "content": "u1"},
        ]
        ok, info = agent._compact_history(messages, cfg, 2)
        self.assertTrue(ok, info)
        self.assertIn("交接摘要", info)
        self.assertEqual(messages[1]["content"],
                         agent.SUMMARY_MARK + "\n更短摘要")
        self.assertEqual(messages[2]["content"], "u1")
        self.assertEqual(srv.requests[0]["max_tokens"], 640)
        self.assertNotIn("tools", srv.requests[0])
        # 摘要已经压到阈值以下，不再每一步重复调用模型
        ok, info = agent._compact_history(messages, cfg, 2)
        self.assertFalse(ok)
        self.assertEqual(len(srv.requests), 1)

    def test_auto_compaction_in_run_turn(self):
        srv = self.server(final("摘要"), final("答案"))
        cfg = self.cfg(url=srv.url, context=1000, max_tokens=100)
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "u2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "u3"},
        ]
        cfg._last_usage = {"prompt_tokens": 900, "completion_tokens": 50}
        cfg._last_sent_len = len(messages)
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertIn("已压缩", out.getvalue())
        self.assertEqual(len(srv.requests), 2)
        self.assertNotIn("tools", srv.requests[0])
        self.assertEqual(srv.requests[1]["messages"][1]["content"][:8],
                         agent.SUMMARY_MARK[:8])
        self.assertEqual(messages[-1]["content"], "答案")
        self.assertEqual([m["content"] for m in messages[2:5]], ["u2", "a2", "u3"])

    def test_format_usage(self):
        text = agent._format_usage(
            make_usage(1234, 56, 1000), 10000)
        self.assertIn("tokens: in 1,234 + out 56 = 1,290", text)
        self.assertIn("缓存 1,000 / 81.0%", text)
        self.assertIn("上下文 10,000", text)
        self.assertIn("剩 8,710", text)
        self.assertNotIn("上下文", agent._format_usage(make_usage(1, 1), 0))
        self.assertEqual(agent._format_usage(None, 1000), "")

    def test_approx_tokens(self):
        self.assertEqual(agent._approx_tokens(""), 0)
        self.assertEqual(agent._approx_tokens("中文abc"), 2)
        self.assertGreater(agent._approx_tokens("中" * 100),
                           agent._approx_tokens("a" * 100))

    def test_context_estimate_caches_fallback(self):
        cfg = self.cfg()
        messages = [{"role": "user", "content": "你好"}]
        import unittest.mock as mock
        with mock.patch.object(_llm, "_approx_tokens",
                               wraps=_llm._approx_tokens) as approx:
            first = agent._context_estimate(messages, cfg)
            self.assertEqual(agent._context_estimate(messages, cfg), first)
            self.assertEqual(approx.call_count, 1)
            messages.append({"role": "assistant", "content": "hello"})
            more = agent._context_estimate(messages, cfg)
            self.assertGreater(more, first)
            self.assertEqual(approx.call_count, 2)
            self.assertEqual(cfg._ctx_cache["count"], 2)
        agent._reset_context_stats(cfg)
        self.assertIsNone(cfg._ctx_cache)

    def test_context_estimate_invalidates_when_prefix_replaced(self):
        cfg = self.cfg()
        messages = [{"role": "system", "content": "a"},
                    {"role": "user", "content": "hi"}]
        first = agent._context_estimate(messages, cfg)
        messages[0] = {"role": "system", "content": "a" * 2000}
        self.assertGreater(agent._context_estimate(messages, cfg), first)


class UiAndCliTests(AgentTestCase):
    def test_version(self):
        result = self.run_cli("--version")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), f"acat {agent.VERSION}")

    def test_acat_entry(self):
        result = subprocess.run(
            [sys.executable, os.path.join(BASE_DIR, "acat"), "--version"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"acat {agent.VERSION}")

    def test_invalid_root(self):
        result = self.run_cli("-r", os.path.join(self.tmp, "missing"), "hi")
        self.assertEqual(result.returncode, 2)
        self.assertIn("不是目录", result.stderr)

    def test_default_root_is_startup_dir(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env.pop("NO_COLOR", None)
        temp_root = os.path.join(self.tmp, "random-temp")
        result = self.run_cli(
            "--temp-root", temp_root, "--url", "http://127.0.0.1:9/x",
            "--context", "100000", "--retries", "0", "--no-color",
            "--no-spinner", input_text="/exit\n", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        # 不指定 -r 时根目录是启动目录, 不再在 temp_root 下创建 agent-* 目录
        self.assertEqual(
            [n for n in os.listdir(temp_root) if n.startswith("agent-")], [])
        self.assertIn(os.path.realpath(os.getcwd()), result.stdout)

    def test_prompt_label_shortens_auto_root(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        root = "/Users/user/tmp/agent-20261217-111111-u0i0whpl"
        self.assertEqual(term.prompt(root), "acat ❯ ")
        self.assertEqual(term.prompt("/Users/user/tools/MyProj"),
                         "MyProj ❯ ")

        cfg = self.cfg()
        cfg.root = root
        captured = {}

        class FakeSession:
            def prompt(self, message):
                if callable(message):
                    message = message()
                captured["message"] = message
                return "hello"

        inp = _ui._Input.__new__(_ui._Input)
        inp.cfg = cfg
        inp.pt = FakeSession()
        inp.rl = None
        inp._pinned = False
        import unittest.mock as mock
        with mock.patch.object(_ui, "_PTANSI", lambda text: text):
            text = inp.prompt_raw(root)
        self.assertEqual(text, "hello")
        message = captured["message"]
        label_line = message.splitlines()[-1]
        self.assertIn("acat", label_line)
        self.assertNotIn("agent-2026", label_line)

    def test_explicit_root_not_randomized(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env.pop("NO_COLOR", None)
        temp_root = os.path.join(self.tmp, "explicit-temp")
        result = self.run_cli(
            "-r", self.root, "--temp-root", temp_root,
            "--url", "http://127.0.0.1:9/x", "--context", "100000",
            "--retries", "0", "--no-color", "--no-spinner",
            input_text="/exit\n", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.isdir(temp_root))
        self.assertEqual(os.listdir(temp_root), [])

    def test_searxng_cli_flags_and_env(self):
        import unittest.mock as mock
        with mock.patch.dict(os.environ, {
                "AGENT_SEARXNG_URL": "http://127.0.0.1:8888",
                "SEARXNG_ENGINES": "bing",
                "SEARXNG_LANGUAGE": "zh-CN"}, clear=False):
            cfg = agent.parse_args(["-r", self.root, "--no-stream"])
        self.assertEqual(cfg.searxng_url, "http://127.0.0.1:8888")
        self.assertEqual(cfg.searxng_engines, "bing")
        self.assertEqual(cfg.searxng_language, "zh-CN")
        self.assertEqual(cfg.search_read_top, 0)
        self.assertTrue(cfg.show_search_details)
        cfg = agent.parse_args(["-r", self.root, "--no-search-details",
                                "--no-stream"])
        self.assertFalse(cfg.show_search_details)
        with mock.patch.dict(os.environ, {
                "AGENT_SEARXNG_URL": "",
                "SEARXNG_URL": "http://127.0.0.1:9000",
                "SEARXNG_ENGINES": "", "SEARXNG_LANGUAGE": ""}, clear=False):
            cfg = agent.parse_args(["-r", self.root, "--no-stream"])
        self.assertEqual(cfg.searxng_url, "http://127.0.0.1:9000")
        with mock.patch.dict(os.environ, {
                "AGENT_SEARXNG_URL": "", "SEARXNG_URL": "",
                "SEARXNG_ENGINES": "", "SEARXNG_LANGUAGE": ""}, clear=False):
            cfg = agent.parse_args(["-r", self.root, "--no-stream"])
        self.assertEqual(cfg.searxng_url, "http://127.0.0.1:8888")
        cfg = agent.parse_args(["-r", self.root, "--no-searxng",
                                "--no-stream"])
        self.assertEqual(cfg.searxng_url, "")

    def test_apply_profile_respects_explicit_flags(self):
        profile = {"model": "p-model", "url": "http://profile/v1",
                   "api_key": "p-key", "context": 1000,
                   "reasoning": "high"}
        args = agent.build_parser().parse_args(
            ["-r", self.root, "--url", "http://cli/v1", "hi"])
        agent.apply_profile(args, profile)
        self.assertEqual(args.url, "http://cli/v1")  # 命令行显式优先
        self.assertEqual(args.model, "p-model")       # 其余仍用 profile
        self.assertEqual(args.api_key, "p-key")
        self.assertEqual(args.context, 1000)
        self.assertEqual(args.reasoning, "high")
        # 全量覆盖（/model 切换 profile 场景）
        agent.apply_profile(args, profile, keep_explicit=False)
        self.assertEqual(args.url, "http://profile/v1")

    def test_apply_profile_switch_clears_stale_api_key(self):
        import unittest.mock as mock
        args = agent.build_parser().parse_args(
            ["-r", self.root, "--api-key", "old-key", "hi"])
        agent.apply_profile(
            args, {"model": "new-model", "url": "http://new/v1"},
            keep_explicit=False)
        self.assertEqual(args.model, "new-model")
        self.assertEqual(args.url, "http://new/v1")
        self.assertEqual(args.api_key, "")
        # 新 profile 显式指向的环境变量仍可作为 key 来源。
        with mock.patch.dict(os.environ, {"PROFILE_KEY": "env-key"}):
            agent.apply_profile(args, {"api_key_env": "PROFILE_KEY"},
                                keep_explicit=False)
        self.assertEqual(args.api_key, "env-key")
        # 启动时命令行显式给出的 key 仍然优先于 profile。
        explicit = agent.build_parser().parse_args(
            ["-r", self.root, "--api-key", "cli-key", "hi"])
        agent.apply_profile(explicit, {"api_key": "profile-key"})
        self.assertEqual(explicit.api_key, "cli-key")

    def test_switch_profile_sends_no_stale_authorization(self):
        srv = self.server(final("ok", usage_obj=make_usage(5, 2)))
        cfg = self.cfg(url=srv.url)
        cfg.api_key = "old-key"
        agent.apply_profile(cfg, {"model": cfg.model, "url": srv.url},
                            keep_explicit=False)
        with captured():
            _llm.chat([{"role": "user", "content": "hi"}], cfg,
                      stream=False, label="test")
        self.assertNotIn("authorization", srv.request_headers[-1])

    def test_invalid_new_flags(self):
        for args, needle in [
            (("--max-tokens-cap", "0"), "--max-tokens-cap 必须为正整数"),
            (("--context", "-1"), "--context 不能为负数"),
            (("--compact-ratio", "1.5"), "--compact-ratio 必须在 0 和 1 之间"),
            (("--keep-turns", "0"), "--keep-turns 必须为正整数"),
            (("--shell-yield-ms", "-1"), "--shell-yield-ms 不能为负数"),
        ]:
            result = self.run_cli("-r", self.root, *args, "hi")
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(needle, result.stderr)

    def test_cli_one_shot_non_stream(self):
        srv = self.server(final("done", usage_obj=make_usage(5, 2)))
        result = self.run_cli(
            "-r", self.root, "--url", srv.url, "--no-stream", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("done", result.stdout)
        self.assertIn("tokens:", result.stderr)

    def test_recent_entity_cli_exposes_web_search(self):
        srv = self.server(final("ok"))
        result = self.run_cli(
            "-r", self.root, "--url", srv.url, "--no-stream", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner",
            "任贤齐最近的动态")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [tool["function"]["name"] for tool in srv.requests[0]["tools"]]
        self.assertIn("web_search", names)
        self.assertIn("web_read", names)

    def test_recent_entity_activates_web_skill(self):
        cfg = self.cfg()
        _skills.reset_active_skills(cfg)
        changed = _skills.activate_skills(cfg, "任贤齐最近的动态")
        self.assertTrue(changed)
        self.assertIn("web_search", cfg._active_skills)
        self.assertIn("web_read", cfg._active_skills)

    def test_startup_web_provider_status(self):
        cfg = self.cfg()
        cfg.searxng_url = "http://127.0.0.1:8888"
        cfg.anysearch_api_key = "key"
        cfg.tavily_api_key = "tvly-test"
        cfg.firecrawl_api_key = "fc-test"
        rows = dict(_ui.Terminal(no_color=True, no_spinner=True)._config_rows(cfg))
        self.assertIn("SearXNG", rows["网页搜索"])
        self.assertIn("AnySearch", rows["网页搜索"])
        self.assertIn("Tavily", rows["网页搜索"])
        self.assertIn("Firecrawl", rows["网页搜索"])

    def test_cli_auto_tools_selection(self):
        srv = self.server(final("ok"))
        result = self.run_cli(
            "-r", self.root, "--url", srv.url, "--no-stream", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [tool["function"]["name"] for tool in srv.requests[0]["tools"]]
        self.assertIn("read_file", names)
        self.assertIn("web_search", names)
        self.assertNotIn("ssh_exec", names)

        srv2 = self.server(final("ok"))
        result = self.run_cli(
            "-r", self.root, "--url", srv2.url, "--no-stream", "--context",
            "100000", "--retries", "0", "--all-tools", "--no-color",
            "--no-spinner", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        names = [tool["function"]["name"] for tool in srv2.requests[0]["tools"]]
        self.assertIn("web_search", names)

    def test_cli_streaming(self):
        srv = self.server(sse_text("streamed", usage_obj=make_usage(5, 2)))
        result = self.run_cli(
            "-r", self.root, "--url", srv.url, "--context", "100000",
            "--retries", "0", "--no-color", "--no-spinner", "hi")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("streamed", result.stdout)
        self.assertTrue(srv.requests[0]["stream"])

    def test_cli_connection_failure(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}/v1/chat/completions"
        result = self.run_cli(
            "-r", self.root, "--url", url, "--context", "100000",
            "--timeout", "2", "--retries", "0", "--no-stream",
            "--no-color", "--no-spinner", "hi")
        self.assertEqual(result.returncode, 1)
        self.assertIn("模型请求失败", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_interactive_commands_and_history(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env.pop("NO_COLOR", None)
        result = self.run_cli(
            "-r", self.root, "--url", "http://127.0.0.1:9/x", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner",
            input_text="/help\n/status\n/jobs\n/compact\n/exit\n", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/compact", result.stdout)
        self.assertIn("没有 shell 会话", result.stdout)
        self.assertIn("当前配置", result.stdout)
        self.assertIn("上下文", result.stdout)
        self.assertIn("没有可压缩的历史", result.stdout)
        history = os.path.join(self.home, ".Agent", "history")
        self.assertTrue(os.path.exists(history))
        with open(history, encoding="utf-8", errors="replace") as f:
            saved = f.read()
        self.assertIn("/help", saved)
        self.assertIn("/exit", saved)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".agent_history")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".python_history")))

    def test_handoff_success_clears_conversation_tool_state(self):
        import unittest.mock as mock
        cfg = self.cfg()
        cfg._last_read_path = "old.txt"
        cfg._edit_history = [("old",)]
        cfg._tool_guard = {"old": {"failed": 1}}

        class FakeInput:
            def __init__(self):
                self.items = iter(["hello", "/n", "/exit"])
                self.history = []

            def prompt(self, root):
                return next(self.items)

            def add_history(self, text):
                self.history.append(text)

        def fake_run_turn(messages, cfg):
            messages.append({"role": "assistant", "content": "hi"})
            return True

        with mock.patch.object(_cli, "_input", return_value=FakeInput()), \
                mock.patch.object(_cli, "run_turn", side_effect=fake_run_turn), \
                mock.patch.object(_cli, "_handoff_summary",
                                  return_value=("交接报告内容", None)), \
                mock.patch.object(_cli, "_save_session",
                                  return_value="handoff-backup.json"):
            with captured() as (out, err):
                _cli.run_chat(cfg)
        text = out.getvalue() + err.getvalue()
        self.assertIn("已交接并开始新对话", text)
        self.assertIn("正在生成交接摘要", text)
        self.assertIn("交接摘要已生成", text)
        self.assertIn("正在备份并清空当前会话", text)
        self.assertIn("正在把交接摘要注入新对话", text)
        self.assertIn("交接摘要已注入新对话", text)
        self.assertIsNone(cfg._last_read_path)
        self.assertIsNone(cfg._edit_history)
        self.assertIsNone(cfg._tool_guard)

    def test_handoff_failure_keeps_conversation(self):
        import unittest.mock as mock
        cfg = self.cfg()

        class FakeInput:
            def __init__(self):
                self.items = iter(["hello", "/n", "/exit"])
                self.history = []

            def prompt(self, root):
                return next(self.items)

            def add_history(self, text):
                self.history.append(text)

        fake = FakeInput()

        def fake_run_turn(messages, cfg):
            messages.append({"role": "assistant", "content": "hi"})
            return True

        with mock.patch.object(_cli, "_input", return_value=fake), \
                mock.patch.object(_cli, "run_turn", side_effect=fake_run_turn), \
                mock.patch.object(_cli, "_handoff_summary",
                                  return_value=(None, "模型挂了")):
            with captured() as (out, err):
                _cli.run_chat(cfg)
        text = out.getvalue() + err.getvalue()
        self.assertIn("生成交接报告失败", text)
        self.assertIn("当前对话保持不变", text)
        self.assertNotIn("已交接并开始新对话", text)

    def test_auto_session_save_list_load_and_prune(self):
        import unittest.mock as mock

        cfg = self.cfg()
        session_dir = os.path.join(self.tmp, "auto-sessions-root")
        auto_dir = os.path.join(session_dir, "auto")
        messages = [{"role": "user", "content": "旧问题"}]
        with mock.patch.object(_session, "DEFAULT_SESSION_DIR", session_dir), \
                mock.patch.dict(os.environ,
                                {"AGENT_AUTO_SESSION_DIR": ""}, clear=False):
            name1 = agent._save_auto_session(
                cfg, messages, "sess-1", "2026-01-01 00:00:00")
            path1 = os.path.join(auto_dir, name1)
            self.assertTrue(os.path.exists(path1))
            self.assertEqual(os.stat(path1).st_mode & 0o777, 0o600)
            with open(path1, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["version"], 2)
            self.assertEqual(data["session_id"], "sess-1")
            self.assertEqual(data["created_at"], "2026-01-01 00:00:00")
            self.assertEqual(data["messages"], messages)
            self.assertTrue(data["updated_at"])

            # 手动 /save 文件不受自动会话清理影响
            manual = agent._save_session(cfg, messages)
            manual_path = os.path.join(session_dir, manual)
            self.assertTrue(os.path.exists(manual_path))

            name2 = agent._save_auto_session(cfg, messages, "sess-2")
            path2 = os.path.join(auto_dir, name2)
            old = time.time() - 100000
            os.utime(path1, (old, old))
            self.assertEqual(
                agent._prune_auto_sessions(keep_days=0, keep_count=1), 1)
            self.assertFalse(os.path.exists(path1))
            self.assertTrue(os.path.exists(path2))
            self.assertTrue(os.path.exists(manual_path))

            sessions = agent._list_auto_sessions()
            self.assertEqual([item[0] for item in sessions], [name2])
            loaded, loaded_data = agent._load_auto_session(name2)
            self.assertEqual(loaded, messages)
            self.assertEqual(loaded_data["session_id"], "sess-2")
            loaded, _, is_auto = agent._load_session_any(name2)
            self.assertTrue(is_auto)
            self.assertEqual(loaded, messages)
            loaded, _, is_auto = agent._load_session_any(manual)
            self.assertFalse(is_auto)
            self.assertEqual(loaded, messages)

    def test_run_chat_auto_saves_and_rotates(self):
        import unittest.mock as mock

        cfg = self.cfg(auto_save=True)
        auto_dir = os.path.join(self.tmp, "chat-auto")

        class FakeInput:
            def __init__(self):
                self.items = iter(["hello", "/new", "second", "/exit"])
                self.history = []

            def prompt(self, root):
                return next(self.items)

            def add_history(self, text):
                self.history.append(text)

        def fake_run_turn(messages, cfg):
            messages.append({"role": "assistant", "content": "reply"})
            return True

        with mock.patch.dict(os.environ,
                             {"AGENT_AUTO_SESSION_DIR": auto_dir}, clear=False):
            with mock.patch.object(_cli, "_input", return_value=FakeInput()), \
                    mock.patch.object(_cli, "run_turn",
                                      side_effect=fake_run_turn):
                with captured() as (out, err):
                    _cli.run_chat(cfg)
            sessions = agent._list_auto_sessions()
            self.assertEqual(len(sessions), 2)
            user_texts = []
            for name, data, error in sessions:
                self.assertIsNone(error)
                self.assertEqual(data["version"], 2)
                user_texts.append(next(
                    m["content"] for m in data["messages"]
                    if m.get("role") == "user"))
            self.assertEqual(sorted(user_texts), ["hello", "second"])

    def test_turn_context_keeps_system_prefix_stable(self):
        import unittest.mock as mock
        cfg = self.cfg()
        seen = []
        lessons = iter(["经验 A", "经验 B"])

        def fake_run_turn(messages, cfg):
            seen.append({
                "system": messages[0]["content"],
                "users": [m["content"] for m in messages
                          if m.get("role") == "user"],
            })
            messages.append({"role": "assistant", "content": "收到"})
            return True

        with mock.patch.object(
                _cli, "_input",
                return_value=self.fake_input(["第一问", "第二问", "/exit"])), \
                mock.patch.object(_cli, "run_turn",
                                  side_effect=fake_run_turn), \
                mock.patch.object(_cli, "recall_lessons",
                                  side_effect=lambda *a, **k: next(lessons)), \
                captured():
            _cli.run_chat(cfg)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0]["system"], seen[1]["system"])
        self.assertNotIn("当前时间: ", seen[0]["system"])
        self.assertNotIn("经验 A", seen[0]["system"])
        self.assertNotIn("经验 B", seen[1]["system"])
        self.assertIn("第一问", seen[0]["users"])
        self.assertIn("经验 A", seen[0]["users"][-1])
        self.assertIn("当前时间", seen[0]["users"][-1])
        self.assertIn("第二问", seen[1]["users"])
        self.assertIn("经验 B", seen[1]["users"][-1])

    def test_load_lists_auto_sessions_and_resume(self):
        import unittest.mock as mock

        cfg = self.cfg(auto_save=True)
        session_dir = os.path.join(self.tmp, "resume-sessions")
        old_messages = [{"role": "system", "content": "s"},
                        {"role": "user", "content": "旧对话"}]

        class FakeInput:
            def __init__(self):
                self.items = iter(["/load", "/resume", "/exit"])
                self.history = []

            def prompt(self, root):
                return next(self.items)

            def add_history(self, text):
                self.history.append(text)

        with mock.patch.object(_session, "DEFAULT_SESSION_DIR", session_dir), \
                mock.patch.dict(os.environ,
                                {"AGENT_AUTO_SESSION_DIR": ""}, clear=False):
            agent._save_auto_session(
                cfg, old_messages, "old-session", "2026-01-01 00:00:00")
            with mock.patch.object(_cli, "_input", return_value=FakeInput()):
                with captured() as (out, err):
                    _cli.run_chat(cfg)
            text = out.getvalue() + err.getvalue()
            self.assertIn("[自动]", text)
            self.assertIn("已加载自动会话", text)
            self.assertIn("old-session", text)

    def test_no_auto_save_flag(self):
        self.assertFalse(agent.parse_args(
            ["-r", self.root, "--no-auto-save"]).auto_save)
        self.assertTrue(agent.parse_args(["-r", self.root]).auto_save)

    def test_session_save_and_load(self):
        cfg = self.cfg()
        session_dir = os.path.join(self.tmp, "sessions")
        _session.DEFAULT_SESSION_DIR = session_dir
        self.addCleanup(setattr, _session, "DEFAULT_SESSION_DIR",
                        os.path.expanduser("~/.Agent/sessions"))
        messages = [{"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "你好！"}]
        name = agent._save_session(cfg, messages)
        self.assertTrue(name.endswith(".json"))
        path = os.path.join(session_dir, name)
        self.assertTrue(os.path.exists(path))
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["messages"], messages)
        self.assertEqual(data["root"], cfg.root)
        self.assertEqual(data["version"], 1)
        sessions = agent._list_sessions()
        self.assertEqual([s[0] for s in sessions], [name])
        self.assertIsNone(sessions[0][2])
        loaded, loaded_data = agent._load_session(name)
        self.assertEqual(loaded, messages)
        self.assertEqual(loaded_data["root"], cfg.root)

    def test_session_list_and_load_errors(self):
        session_dir = os.path.join(self.tmp, "sessions2")
        _session.DEFAULT_SESSION_DIR = session_dir
        self.addCleanup(setattr, _session, "DEFAULT_SESSION_DIR",
                        os.path.expanduser("~/.Agent/sessions"))
        self.assertEqual(agent._list_sessions(), [])
        os.makedirs(session_dir)
        with open(os.path.join(session_dir, "bad.json"), "w",
                  encoding="utf-8") as f:
            f.write("{not json")
        with open(os.path.join(session_dir, "notes.txt"), "w",
                  encoding="utf-8") as f:
            f.write("ignored")
        sessions = agent._list_sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0][0], "bad.json")
        self.assertIsNone(sessions[0][1])
        self.assertIsNotNone(sessions[0][2])
        with self.assertRaises(OSError):
            agent._load_session("missing.json")
        with self.assertRaises(ValueError):
            agent._load_session("bad.json")

    def test_session_save_load_commands(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env.pop("NO_COLOR", None)
        env["AGENT_SESSION_DIR"] = os.path.join(self.tmp, "cmd-sessions")
        result = self.run_cli(
            "-r", self.root, "--url", "http://127.0.0.1:9/x", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner",
            input_text="/save\n/load\n/load 99\n/load missing\n/exit\n",
            env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("已保存会话", result.stdout)
        self.assertIn("已保存的会话", result.stdout)
        self.assertIn("条消息", result.stdout)
        self.assertIn("序号超出范围", result.stderr)
        self.assertIn("加载失败", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".agent_history")))

    def _input_no_pt(self, cfg):
        inp = _ui._Input.__new__(_ui._Input)
        inp.cfg = cfg
        inp.pt = None
        inp.rl = None
        return inp

    def test_read_message_multiline(self):
        cfg = self.cfg()
        import unittest.mock as mock
        inp = self._input_no_pt(cfg)
        with mock.patch.object(sys, "stdin", io.StringIO()):
            with mock.patch("builtins.input", side_effect=["第一行\\", "第二行"]):
                with captured() as (out, err):
                    text = inp.prompt_raw(cfg.root)
        self.assertEqual(text, "第一行\n第二行")
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertIsNone(inp.prompt_raw(cfg.root))

    def test_paste_multiline_merged(self):
        cfg = self.cfg()
        import unittest.mock as mock

        class FakeStdin(io.StringIO):
            def isatty(self):
                return True

        fake = FakeStdin("第二行\n第三行\n")
        inp = self._input_no_pt(cfg)
        with mock.patch.object(sys, "stdin", fake):
            with mock.patch("builtins.input", side_effect=["第一行", ""]):
                with mock.patch.object(
                        _ui.select, "select",
                        side_effect=[([fake], [], []), ([fake], [], []),
                                     ([], [], [])]):
                    with captured() as (out, err):
                        text = inp.prompt_raw(cfg.root)
        self.assertEqual(text, "第一行\n第二行\n第三行")

    def test_paste_waits_for_final_enter(self):
        cfg = self.cfg()
        import unittest.mock as mock

        class FakeStdin(io.StringIO):
            def isatty(self):
                return True

        # 粘贴的最后一行没有结尾换行；它不在已完成的行里，等待额外 Enter 提交。
        fake = FakeStdin("第二行\n")
        inp = self._input_no_pt(cfg)
        with mock.patch.object(sys, "stdin", fake):
            with mock.patch("builtins.input",
                            side_effect=["第一行", "最后一行"]):
                with mock.patch.object(
                        _ui.select, "select",
                        side_effect=[([fake], [], []), ([], [], [])]):
                    with captured() as (out, err):
                        text = inp.prompt_raw(cfg.root)
        self.assertEqual(text, "第一行\n第二行\n最后一行")

    def test_paste_non_tty_not_drained(self):
        cfg = self.cfg()
        import unittest.mock as mock
        fake = io.StringIO("第二行\n")
        inp = self._input_no_pt(cfg)
        with mock.patch.object(sys, "stdin", fake):
            with mock.patch("builtins.input", side_effect=["第一行"]):
                with mock.patch.object(_ui.select, "select") as selector:
                    with captured() as (out, err):
                        text = inp.prompt_raw(cfg.root)
        self.assertEqual(text, "第一行")
        selector.assert_not_called()

    def test_cd_helpers(self):
        os.makedirs(os.path.join(self.root, "sub"))
        self.assertEqual(agent._resolve_dir("sub", self.root),
                         os.path.realpath(os.path.join(self.root, "sub")))
        self.assertEqual(agent._resolve_dir('"sub"', self.root),
                         os.path.realpath(os.path.join(self.root, "sub")))
        self.assertIsNone(agent._resolve_dir("", self.root))
        self.assertEqual(agent._auto_dir(self.root), os.path.realpath(self.root))
        self.assertIsNone(agent._auto_dir("not a path"))
        self.assertIsNone(agent._auto_dir("line1\nline2"))

    def test_readline_completion(self):
        cfg = self.cfg()
        inp = self._input_no_pt(cfg)
        self.assertEqual(inp._rl_completer("/com", 0), "/compact")
        self.assertIsNone(inp._rl_completer("abc", 0))
        self.assertEqual(_ui.COMMANDS[:2], ["/new", "/n"])
        self.assertNotIn("/profile", _ui.COMMANDS)
        self.assertNotIn("/undo", _ui.COMMANDS)

    def test_ui_help_status_startup(self):
        cfg = self.cfg()
        cfg.context = 262144
        cfg.api_key = "SECRET"
        cfg.vision_api_key = "VISION-SECRET"
        cfg.context7_api_key = "CONTEXT7-SECRET"
        cfg.anysearch_api_key = "ANYSEARCH-SECRET"
        with captured() as (out, err):
            cfg.ui.help()
            cfg.ui.status(cfg)
            cfg.ui.startup(cfg)
            cfg.ui.usage("usage-line")
        text = out.getvalue()
        self.assertIn("/compact", text)
        self.assertIn("/new", text)
        self.assertIn("/jobs", text)
        self.assertIn("当前配置", text)
        self.assertIn("262,144 tokens", text)
        self.assertIn("自动重试", text)
        self.assertIn("压缩", text)
        self.assertIn("流式", text)
        self.assertIn("联网技能", text)
        self.assertIn("看图模型", text)
        self.assertIn("文档搜索", text)
        self.assertIn("网页搜索", text)
        self.assertIn("acat " + agent.VERSION, text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("VISION-SECRET", text)
        self.assertNotIn("CONTEXT7-SECRET", text)
        self.assertNotIn("ANYSEARCH-SECRET", text)
        self.assertIn("usage-line", err.getvalue())

    def test_usage_status_bar(self):
        cfg = self.cfg()
        term = cfg.ui
        term.status_bar = True
        with captured() as (out, err):
            term.usage("tokens: in 1 + out 2 = 3")
        # token 只写入最底部全局状态栏，不重复打印到回答下方
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(term.usage_text, "tokens: in 1 + out 2 = 3")
        inp = _ui._Input.__new__(_ui._Input)
        inp.cfg = cfg
        toolbar = inp._toolbar()
        self.assertEqual(len(toolbar.splitlines()), 1)
        self.assertIn("tokens: in 1 + out 2 = 3", toolbar)
        self.assertNotIn("Ctrl+R", toolbar)

    def test_toolbar_shows_running_background_jobs(self):
        cfg = self.cfg()

        class Proc:
            def __init__(self, running):
                self.running = running

            def poll(self):
                return None if self.running else 0

        cfg._shell_sessions = {
            "sh1": {"proc": Proc(True)},
            "sh2": {"proc": Proc(False)},
        }
        inp = _ui._Input.__new__(_ui._Input)
        inp.cfg = cfg
        toolbar = inp._toolbar()
        self.assertIn("后台任务 1 个运行中", toolbar)
        self.assertIn("/jobs", toolbar)
        self.assertEqual(len(toolbar.splitlines()), 1)

        cfg._shell_sessions = {}
        self.assertNotIn("后台任务", inp._toolbar())

    def test_news_citation_requires_two_sources_warning(self):
        cfg = self.cfg()
        sid = _web_read.register_source(
            cfg, "https://example.com/a", title="A", text="text")
        cfg._turn_realtime_web = True
        with captured() as (out, err):
            _cli._show_sources(cfg, f"结论 [{sid}]", cfg.ui)
        self.assertIn("两个独立来源", out.getvalue())

        sid2 = _web_read.register_source(
            cfg, "https://example.com/b", title="B", text="text")
        with captured() as (out, err):
            _cli._show_sources(cfg, f"结论 [{sid}][{sid2}]", cfg.ui)
        self.assertNotIn("两个独立来源", out.getvalue())

    def test_markdown_and_tool_result_and_answer(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        term.rich = False
        text = term.markdown("# 标题\n\n- 项 **粗** `code`\n\n```python\nx=1\n```")
        self.assertIn("█ 标题", text)
        self.assertIn("• 项 粗 code", text)
        self.assertIn("┌─ python", text)
        self.assertIn("│ x=1", text)
        self.assertIn("└─", text)

        with captured() as (out, err):
            term.tool_result("exit=0\n" + "\n".join(str(i) for i in range(10)),
                             temp_root=self.temp_root)
        self.assertIn("      9", out.getvalue())
        self.assertNotIn("已保存", out.getvalue())
        with captured() as (out, err):
            term.answer(2, "hi", show_header=True)
            term.answer(2, "hi", show_header=False)
        self.assertIn("✻ 完成 [2]", out.getvalue())
        self.assertEqual(out.getvalue().count("完成"), 1)

    def test_tool_result_long_output_saved(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        text = "\n".join(str(i) for i in range(20))
        with captured() as (out, err):
            term.tool_result(text, temp_root=self.temp_root)
        self.assertIn("      14", out.getvalue())
        self.assertNotIn("已保存", out.getvalue())
        self.assertTrue(term.last_saved_path.endswith(".txt"))
        names = [n for n in os.listdir(self.temp_root)
                 if n.startswith("agent-tool-") and n.endswith(".txt")]
        self.assertEqual(len(names), 1)
        with open(os.path.join(self.temp_root, names[0]),
                  encoding="utf-8") as f:
            self.assertEqual(f.read(), text + "\n")

    @unittest.skipUnless(_ui._HAS_RICH, "rich 未安装")
    def test_rich_markdown_table_and_code(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        term.rich = True
        text = ("# 标题\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
                "```python\nx = 1\nprint(x)\n```\n")
        out = term.markdown(text)
        self.assertIn("标题", out)
        self.assertIn("x = 1", out)
        self.assertIn("print(x)", out)
        self.assertNotIn("| a | b |", out)
        self.assertNotIn("┌─ python", out)

        term.color = True
        term.truecolor = True
        colored = term.markdown("```python\nx = 1\n```\n")
        self.assertIn("\033[", colored)

    @unittest.skipUnless(_ui._HAS_RICH, "rich 未安装")
    def test_rich_markdown_stream_blocks(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        term.rich = True
        stream = agent._MarkdownStream(term)
        out = stream.feed("第一段\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n")
        self.assertIn("第一段", out)
        self.assertIn("2", out)
        self.assertNotIn("| a | b |", out)

        stream = agent._MarkdownStream(term)
        out = stream.feed("```python\nx = 1\n\ny = 2\n")
        self.assertEqual(out, "")
        tail = stream.finish()
        self.assertIn("x = 1", tail)
        self.assertIn("y = 2", tail)

    def test_markdown_without_rich_falls_back(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        term.rich = True
        import unittest.mock as mock
        with mock.patch.object(_ui, "_HAS_RICH", False):
            text = term.markdown("# 标题\n\n```python\nx=1\n```")
        self.assertIn("█ 标题", text)
        self.assertIn("┌─ python", text)

    def test_cleanup_clears_spinner_and_reasoning(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        err = io.StringIO()
        import unittest.mock as mock
        with mock.patch.object(sys, "stderr", err):
            term._spinner_active = True
            term.cleanup()
            term._reasoning_active = True
            term._reasoning_lines = 3
            term._reasoning_col = 0
            term.cleanup()
        self.assertFalse(term._spinner_active)
        self.assertFalse(term._reasoning_active)
        self.assertIn("\r\033[2K", err.getvalue())
        self.assertIn("\033[3A\033[J", err.getvalue())

    def test_ctrl_c_tracker(self):
        tracker = agent._CtrlCTracker(window=5)
        self.assertFalse(tracker.should_exit())
        self.assertTrue(tracker.should_exit())
        self.assertFalse(tracker.should_exit())

    def test_ctrl_c_at_prompt_cancels_once(self):
        cfg = self.cfg()
        fake = self.fake_input([KeyboardInterrupt(), "/exit"])
        import unittest.mock as mock
        with mock.patch.object(_cli, "_input", return_value=fake), \
                captured() as (out, err):
            agent.run_chat(cfg)
        self.assertIn("已取消输入", out.getvalue())
        self.assertNotIn("已退出", out.getvalue())
        self.assertEqual(fake.history, ["/exit"])

    def test_ctrl_c_at_prompt_twice_exits(self):
        cfg = self.cfg()
        fake = self.fake_input([KeyboardInterrupt(), KeyboardInterrupt()])
        import unittest.mock as mock
        with mock.patch.object(_cli, "_input", return_value=fake), \
                captured() as (out, err):
            agent.run_chat(cfg)
        self.assertIn("已退出", out.getvalue())

    def test_ctrl_c_mid_turn_cancels_then_exits(self):
        cfg = self.cfg()
        # 第一次在请求/工具执行中取消本轮，回到提示符后立刻再按一次退出。
        fake = self.fake_input(["第一问", KeyboardInterrupt()])
        calls = []
        import unittest.mock as mock

        def interrupt(messages, cfg):
            calls.append(len(messages))
            raise KeyboardInterrupt

        with mock.patch.object(_cli, "_input", return_value=fake), \
                mock.patch.object(_cli, "run_turn", side_effect=interrupt), \
                captured() as (out, err):
            agent.run_chat(cfg)
        self.assertEqual(len(calls), 1)
        text = out.getvalue()
        self.assertIn("已中断本轮", text)
        self.assertIn("再按一次 Ctrl+C 退出", text)
        self.assertIn("已退出", text)
        self.assertEqual(fake.history, ["第一问"])

    def fake_input(self, items):
        class FakeInput:
            def __init__(self, values):
                self.values = list(values)
                self.history = []

            def prompt(self, root):
                value = self.values.pop(0)
                if isinstance(value, BaseException):
                    raise value
                return value

            def add_history(self, text):
                self.history.append(text)

        return FakeInput(items)

    @unittest.skipUnless(_ui._HAS_PT, "prompt_toolkit 未安装")
    def test_completer_commands_and_paths(self):
        from prompt_toolkit.document import Document
        os.makedirs(os.path.join(self.root, "sub"))
        with open(os.path.join(self.root, "sub", "file.txt"), "w",
                  encoding="utf-8") as f:
            f.write("x")
        completer = _ui._AgentCompleter(lambda: self.root)

        def texts(value):
            return [c.text for c in
                    completer.get_completions(Document(value), None)]

        self.assertIn("/help", texts("/he"))
        self.assertIn("sub/", texts("su"))
        self.assertIn("sub/", texts("/cd su"))
        self.assertIn(os.path.join(self.root, "sub", "file.txt"),
                      texts(self.root + "/sub/fi"))

        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        class FakeSession:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        import unittest.mock as mock
        with mock.patch.object(_ui, "PromptSession", FakeSession), \
                mock.patch.object(_ui, "HISTORY_FILE",
                                  os.path.join(self.tmp, "history")), \
                mock.patch.object(sys, "stdin", FakeTTY()):
            inp = _ui._Input(self.cfg())
        self.assertIsInstance(inp.pt, FakeSession)
        self.assertTrue(inp.pt.kwargs.get("multiline"))
        self.assertNotIn("rprompt", inp.pt.kwargs)
        self.assertIn("bottom_toolbar", inp.pt.kwargs)

    def test_history_file_env_override(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env["AGENT_HISTORY_FILE"] = os.path.join(self.tmp, "custom-history")
        result = self.run_cli(
            "-r", self.root, "--url", "http://127.0.0.1:9/x", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner",
            input_text="/exit\n", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "custom-history")))
        self.assertFalse(os.path.exists(
            os.path.join(self.home, ".Agent", "history")))

    def test_markdown_stream_edges(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        term.rich = False
        self.assertEqual(term.markdown(""), "")
        self.assertIn("└─", term.markdown("```\nx\n```"))

        stream = agent._MarkdownStream(term)
        self.assertEqual(stream.feed(""), "")
        self.assertEqual(stream.finish(), "")
        stream = agent._MarkdownStream(term)
        out = stream.feed("```python\nx = 1\n")
        self.assertIn("┌─ python", out)
        self.assertIn("│ x = 1", out)
        self.assertIn("└─", stream.finish())
        self.assertFalse(stream.state["in_code"])

    def test_spinner_runs_and_stops(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        disabled = agent._Spinner(term, "等待")
        with disabled:
            pass
        self.assertIsNone(disabled._thread)
        self.assertFalse(term._spinner_active)

        term.spinner_on = True
        err = io.StringIO()
        import unittest.mock as mock
        with mock.patch.object(sys, "stderr", err):
            spinner = agent._Spinner(term, "等待")
            with spinner:
                deadline = time.monotonic() + 2
                while "等待" not in err.getvalue() and time.monotonic() < deadline:
                    time.sleep(0.02)
        self.assertIn("等待", err.getvalue())
        self.assertFalse(term._spinner_active)

    def test_non_tty_and_color_detection(self):
        with captured():
            term = agent.Terminal()
            self.assertFalse(term.color)
            self.assertFalse(term.spinner_on)
            self.assertFalse(term.rich)

        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        saved = sys.stdout
        fake = FakeTTY()
        sys.stdout = fake
        try:
            import unittest.mock as mock
            with mock.patch.dict(os.environ, {"TERM": "xterm-256color"},
                                 clear=False):
                os.environ.pop("NO_COLOR", None)
                term = agent.Terminal(no_spinner=True)
                self.assertTrue(term.color)
                self.assertIn("\x1b[", term.markdown("**粗**"))
                plain = agent.Terminal(no_color=True, no_spinner=True)
                self.assertFalse(plain.color)
                self.assertNotIn("\x1b[", plain.markdown("**粗**"))
        finally:
            sys.stdout = saved


class ToolOutputIndexTests(AgentTestCase):
    def _big_text(self):
        lines = [f"line {i:04d} payload-{i}" for i in range(1, 1501)]
        lines.append("FATAL cache miss 缓存未命中的那行")
        return "\n".join(lines)

    def test_cap_indexes_output_and_search_returns_fragments(self):
        cfg = self.cfg()
        text = self._big_text()
        out = agent._cap(text, cfg.max_output, cfg, "run_shell")
        self.assertIn("已省略中间", out)
        self.assertIn("search_tool_log", out)
        self.assertIn("完整原文已索引", out)
        self.assertLess(len(out), len(text) // 10)
        self.assertLessEqual(len(out), cfg.max_output + 200)
        self.assertTrue(os.path.isfile(_tool_index.index_path(cfg)))

        res = agent.execute("search_tool_log", {"query": "cache miss"}, cfg)
        self.assertIn("1 条匹配", res)
        self.assertIn(">>>cache<<<", res)
        self.assertIn("行 1501", res)
        self.assertIn("run_shell", res)

        # 多词查询用最少见的词定位行号，而不是第一个高频词
        res2 = agent.execute("search_tool_log", {"query": "payload-777"}, cfg)
        self.assertIn("payload-777", res2)
        self.assertIn("行 777", res2)

        # 三字符以下的短查询（如两字中文）走 LIKE 兜底
        res3 = agent.execute("search_tool_log", {"query": "缓存"}, cfg)
        self.assertIn(">>>缓存<<<", res3)

        # 找不到时给明确提示，不抛异常
        res4 = agent.execute("search_tool_log", {"query": "no-such-token"}, cfg)
        self.assertIn("没有匹配", res4)

    def test_cap_keep_controls_visible_chars(self):
        cfg = self.cfg()
        text = self._big_text()
        cfg.cap_keep = 200
        out = agent._cap(text, cfg.max_output, cfg, "grep")
        self.assertLess(len(out), 500)
        self.assertIn("search_tool_log", out)
        # 被截掉的细节仍可从索引取回
        res = agent.execute("search_tool_log", {"query": "payload-900"}, cfg)
        self.assertIn("payload-900", res)

    def test_search_filters_by_path_and_root(self):
        cfg = self.cfg()
        text = self._big_text()
        out = agent._cap(text, cfg.max_output, cfg, "run_shell")
        log_path = out.split("完整原文已索引: ", 1)[1].split("（", 1)[0]

        res = agent.execute("search_tool_log", {
            "query": "cache miss", "path": os.path.basename(log_path)}, cfg)
        self.assertIn(">>>cache<<<", res)

        old_root = cfg.root
        cfg.root = os.path.join(self.tmp, "another-root")
        try:
            res = agent.execute("search_tool_log",
                                {"query": "cache miss"}, cfg)
            self.assertIn("没有匹配", res)
        finally:
            cfg.root = old_root

    def test_search_tool_log_registered_without_trigger_words(self):
        cfg = self.cfg()
        names = [tool["function"]["name"] for tool in _tools.tool_specs(cfg)]
        self.assertIn("search_tool_log", names)

    def test_cap_without_cfg_keeps_old_behavior(self):
        out = agent._cap("x" * 100, 10)
        self.assertIn("已省略中间", out)
        self.assertIn("x" * 5, out)


class ChangelogRoutingTests(AgentTestCase):
    def _git_project(self, parent, name):
        path = os.path.join(parent, name)
        os.makedirs(os.path.join(path, ".git"))
        os.makedirs(os.path.join(path, "src"))
        return path

    def test_outside_git_project_gets_own_changelog(self):
        project = self._git_project(self.tmp, "proj-b")
        changed = os.path.join(project, "src", "x.py")
        open(changed, "w", encoding="utf-8").write("x")
        cfg = self.cfg()
        _cli._append_changelog(cfg, [changed], "summary")
        self.assertFalse(os.path.exists(os.path.join(cfg.root, "CHANGELOG.md")))
        path = os.path.join(project, "CHANGELOG.md")
        self.assertTrue(os.path.exists(path))
        text = open(path, encoding="utf-8").read()
        self.assertIn(changed, text)
        self.assertIn("summary", text)

    def test_nested_git_project_inside_root_gets_own_changelog(self):
        cfg = self.cfg()
        nested = self._git_project(cfg.root, "nested")
        changed = os.path.join(nested, "src", "x.py")
        open(changed, "w", encoding="utf-8").write("x")
        _cli._append_changelog(cfg, [changed], "")
        self.assertFalse(os.path.exists(os.path.join(cfg.root, "CHANGELOG.md")))
        self.assertTrue(os.path.exists(os.path.join(nested, "CHANGELOG.md")))

    def test_changes_inside_plain_root_keep_root_changelog(self):
        cfg = self.cfg()
        changed = os.path.join(cfg.root, "x.py")
        open(changed, "w", encoding="utf-8").write("x")
        _cli._append_changelog(cfg, ["x.py"], "summary")
        self.assertTrue(os.path.exists(os.path.join(cfg.root, "CHANGELOG.md")))


class MachineModeTests(AgentTestCase):
    """打手模式（machine mode）纯函数单元测试。"""

    # ---- parse_task / validate_task ----

    def test_parse_task_ok(self):
        t = _machine.parse_task(
            '{"protocol":"rustacat.machine/1","task":"修 bug","input":"ctx",'
            '"allowed_files":["a.py"],"allowed_fields":["ok"],'
            '"acceptance":"测试过","tools":["read_file"]}')
        self.assertEqual(t.task, "修 bug")
        self.assertEqual(t.allowed_files, ["a.py"])
        self.assertEqual(t.allowed_fields, ["ok"])
        self.assertEqual(t.tools, ["read_file"])
        self.assertEqual(t.protocol, _machine.PROTOCOL)
        self.assertEqual(t.input, "ctx")
        self.assertEqual(t.acceptance, "测试过")

    def test_parse_task_missing_task(self):
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"protocol":"rustacat.machine/1"}')
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"task":"   "}')

    def test_parse_task_unknown_field(self):
        try:
            _machine.parse_task('{"task":"x","max_tokens":10}')
            self.fail("应报 ERR_PARSE")
        except _machine.MachineError as exc:
            self.assertEqual(exc.code, "ERR_PARSE")
            self.assertIn("max_tokens", exc.message)

    def test_parse_task_bad_protocol(self):
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"protocol":"rustacat.machine/2","task":"x"}')

    def test_parse_task_bad_json(self):
        for text in ("not json", "[1,2]", '"str"'):
            with self.assertRaises(_machine.MachineError):
                _machine.parse_task(text)

    def test_parse_task_bad_types(self):
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"task":"x","tools":"read_file"}')
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"task":"x","allowed_files":[1]}')
        with self.assertRaises(_machine.MachineError):
            _machine.parse_task('{"task":"x","input":5}')

    def test_validate_task_write_tools_need_allowed_files(self):
        t = _machine.TaskInput(task="x", tools=["write_file"])
        with self.assertRaises(_machine.MachineError):
            _machine.validate_task(t)
        t.allowed_files = ["a.py"]
        _machine.validate_task(t)
        t2 = _machine.TaskInput(task="x", tools=["read_file"])
        _machine.validate_task(t2)
        t3 = _machine.TaskInput(task="x", tools=["edit_file"])
        with self.assertRaises(_machine.MachineError):
            _machine.validate_task(t3)

    # ---- parse_format / protocol_info ----

    def test_parse_format(self):
        self.assertEqual(_machine.parse_format(None), "json")
        self.assertEqual(_machine.parse_format(""), "json")
        self.assertEqual(_machine.parse_format("JSON"), "json")
        self.assertEqual(_machine.parse_format(" line "), "line")
        self.assertEqual(_machine.parse_format("DIFF"), "diff")
        with self.assertRaises(_machine.MachineError):
            _machine.parse_format("yaml")

    def test_protocol_info_fields(self):
        info = _machine.protocol_info()
        self.assertEqual(info["protocol"], _machine.PROTOCOL)
        self.assertEqual(info["formats"], ["json", "line", "diff"])
        self.assertEqual(info["implementation"], "acat-py")
        self.assertIn("task", info["task_schema"]["required"])
        self.assertIn("read_file", info["tools"])
        self.assertIn("web_search", info["gates"]["no_web"])
        self.assertIn("run_shell", info["gates"]["no_shell"])
        self.assertIn("view_image", info["gates"]["no_vision"])
        text = _machine.protocol_info_json()
        self.assertIn(_machine.PROTOCOL, text)
        self.assertEqual(json.loads(text)["protocol"], _machine.PROTOCOL)

    # ---- build_user_prompt ----

    def test_build_user_prompt_sections(self):
        t = _machine.TaskInput(task="改代码", input="上下文",
                               allowed_files=["a.py"], allowed_fields=["ok"],
                               acceptance="编译过")
        p = _machine.build_user_prompt(t, "json")
        self.assertIn("TASK: 改代码", p)
        self.assertIn("INPUT:", p)
        self.assertIn("SCOPE:", p)
        self.assertIn("allowed_files=a.py", p)
        self.assertIn("allowed_fields=ok", p)
        self.assertIn("ACCEPT: 编译过", p)
        self.assertIn("OUTPUT: json", p)
        self.assertIn("只允许修改 SCOPE 里的文件", p)
        p2 = _machine.build_user_prompt(_machine.TaskInput(task="x"), "line")
        self.assertNotIn("INPUT:", p2)
        self.assertNotIn("SCOPE:", p2)
        self.assertIn("OUTPUT: line", p2)
        p3 = _machine.build_user_prompt(_machine.TaskInput(task="x"), "json",
                                        schema={"type": "object"})
        self.assertIn("SCHEMA: ", p3)

    # ---- format_success ----

    def test_format_success_json(self):
        ok = _machine.format_success('{"a":1,"b":2}', "json")
        self.assertEqual(ok, '{"a":1,"b":2}')
        fenced = _machine.format_success('```json\n{"a":1}\n```', "json")
        self.assertEqual(fenced, '{"a":1}')
        with self.assertRaises(_machine.MachineError):
            _machine.format_success("nope", "json")

    def test_format_success_json_schema(self):
        schema = {"type": "object", "required": ["a"],
                  "properties": {"a": {"type": "string"}}}
        with self.assertRaises(_machine.MachineError):
            _machine.format_success('{"a":1}', "json", schema=schema)
        self.assertEqual(
            _machine.format_success('{"a":"x"}', "json", schema=schema),
            '{"a":"x"}')

    def test_format_success_allowed_fields(self):
        with self.assertRaises(_machine.MachineError) as ctx:
            _machine.format_success('{"a":1,"b":2}', "json",
                                    allowed_fields=["a"])
        self.assertEqual(ctx.exception.code, "ERR_SCOPE")
        self.assertEqual(
            _machine.format_success('{"a":1}', "json",
                                    allowed_fields=["a"]), '{"a":1}')
        # 顶层数组里的对象也校验
        with self.assertRaises(_machine.MachineError):
            _machine.format_success('[{"a":1,"b":2}]', "json",
                                    allowed_fields=["a"])

    def test_format_success_line(self):
        self.assertEqual(_machine.format_success("hello", "line"),
                         "OK\thello")
        self.assertEqual(_machine.format_success("a\tb\nc\\d", "line"),
                         "OK\ta\\tb\\nc\\\\d")
        with self.assertRaises(_machine.MachineError):
            _machine.format_success("   ", "line")

    def test_format_success_diff(self):
        diff = "--- a/x.rs\n+++ b/x.rs\n@@ -1 +1 @@\n-old\n+new\n"
        out = _machine.format_success(diff, "diff", allowed_files=[])
        self.assertEqual(out + "\n", diff)
        out2 = _machine.format_success(diff, "diff", allowed_files=["x.rs"])
        self.assertEqual(out2 + "\n", diff)
        with self.assertRaises(_machine.MachineError) as ctx:
            _machine.format_success(diff, "diff", allowed_files=["y.rs"])
        self.assertEqual(ctx.exception.code, "ERR_SCOPE")
        with self.assertRaises(_machine.MachineError):
            _machine.format_success("--- a/x.rs\n+++ b/x.rs\n", "diff",
                                    allowed_files=["x.rs"])

    # ---- format_error / classify_run_error ----

    def test_format_error(self):
        err = _machine.MachineError("ERR_SCOPE", "bad path")
        v = json.loads(_machine.format_error(err, "json"))
        self.assertFalse(v["ok"])
        self.assertEqual(v["error"], "ERR_SCOPE")
        self.assertEqual(v["message"], "bad path")
        self.assertEqual(_machine.format_error(err, "line"),
                         "FAIL\tERR_SCOPE\tbad path")
        self.assertEqual(_machine.format_error(err, "diff"),
                         "FAIL\tERR_SCOPE\tbad path")
        esc = _machine.MachineError("ERR_LLM", "a\nb")
        self.assertEqual(_machine.format_error(esc, "line"),
                         "FAIL\tERR_LLM\ta\\nb")

    def test_classify_run_error(self):
        self.assertEqual(_machine.classify_run_error("ERR_SCOPE: path").code,
                         "ERR_SCOPE")
        self.assertEqual(_machine.classify_run_error("request timed out").code,
                         "ERR_TIMEOUT")
        self.assertEqual(_machine.classify_run_error("context length exceeded").code,
                         "ERR_CTX")
        self.assertEqual(_machine.classify_run_error("reached max steps").code,
                         "ERR_STEPS")
        self.assertEqual(_machine.classify_run_error("connection refused").code,
                         "ERR_LLM")

    def test_exit_codes(self):
        self.assertEqual(_machine.MachineError("ERR_PARSE", "x").exit_code, 2)
        self.assertEqual(_machine.MachineError("ERR_SCHEMA", "x").exit_code, 2)
        self.assertEqual(_machine.MachineError("ERR_SCOPE", "x").exit_code, 2)
        self.assertEqual(_machine.MachineError("ERR_CTX", "x").exit_code, 3)
        self.assertEqual(_machine.MachineError("ERR_TIMEOUT", "x").exit_code, 3)
        self.assertEqual(_machine.MachineError("ERR_LLM", "x").exit_code, 1)
        self.assertEqual(_machine.MachineError("ERR_STEPS", "x").exit_code, 1)
        self.assertEqual(_machine.MachineError("ERR_INTERNAL", "x").exit_code, 1)

    # ---- schema 子集校验 ----

    def test_schema_subset(self):
        validate = _machine.validate_schema
        validate({"a": 1}, {"type": "object", "required": ["a"]})
        with self.assertRaises(_machine.MachineError):
            validate({}, {"type": "object", "required": ["a"]})
        validate("x", {"type": "string"})
        with self.assertRaises(_machine.MachineError):
            validate(1, {"type": "string"})
        validate(1, {"type": ["string", "integer"]})
        validate(1, {"type": "integer"})
        with self.assertRaises(_machine.MachineError):
            validate(True, {"type": "integer"})
        with self.assertRaises(_machine.MachineError):
            validate(1.5, {"type": "integer"})
        validate(1.5, {"type": "number"})
        validate([1, 2], {"type": "array", "items": {"type": "integer"}})
        with self.assertRaises(_machine.MachineError):
            validate([1, "x"], {"type": "array", "items": {"type": "integer"}})
        validate("a", {"enum": ["a", "b"]})
        with self.assertRaises(_machine.MachineError):
            validate("c", {"enum": ["a", "b"]})
        validate("a", {"const": "a"})
        with self.assertRaises(_machine.MachineError):
            validate("b", {"const": "a"})
        validate({"a": 1}, {"type": "object", "properties": {"a": {"type": "integer"}}})
        with self.assertRaises(_machine.MachineError):
            validate({"a": "x"}, {"type": "object", "properties": {"a": {"type": "integer"}}})
        with self.assertRaises(_machine.MachineError):
            validate({"a": 1, "b": 2},
                     {"type": "object", "properties": {"a": {}},
                      "additionalProperties": False})
        with self.assertRaises(_machine.MachineError):
            validate({"a": 1}, {"type": "object", "additionalProperties": False})
        validate({}, {"type": "object", "additionalProperties": False})
        validate(None, {"type": "null"})

    # ---- resolve_tool_allowlist ----

    def test_resolve_tool_allowlist(self):
        cfg = self.cfg()
        task = _machine.TaskInput(task="x")
        task.tools = []
        self.assertEqual(_machine.resolve_tool_allowlist(task, cfg), set())
        task.tools = ["read_file"]
        self.assertEqual(_machine.resolve_tool_allowlist(task, cfg),
                         {"read_file"})
        task.tools = ["no_such_tool"]
        with self.assertRaises(_machine.MachineError) as ctx:
            _machine.resolve_tool_allowlist(task, cfg)
        self.assertEqual(ctx.exception.code, "ERR_PARSE")
        self.assertIn("no_such_tool", ctx.exception.message)

    def test_resolve_tool_allowlist_no_shell(self):
        cfg = self.cfg(allow_shell=False)
        available = _machine.available_tool_names(cfg)
        self.assertNotIn("run_shell", available)
        self.assertIn("read_file", available)
        task = _machine.TaskInput(task="t")
        task.tools = ["run_shell"]
        with self.assertRaises(_machine.MachineError):
            _machine.resolve_tool_allowlist(task, cfg)

    def test_tool_scope_ok(self):
        root = os.path.join(self.tmp, "scope")
        os.makedirs(root)
        self.assertTrue(_machine.tool_scope_ok(root, "read_file", {}, []))
        self.assertFalse(_machine.tool_scope_ok(
            root, "write_file", {"path": "a.py"}, []))
        self.assertFalse(_machine.tool_scope_ok(
            root, "write_file", {"path": "a.py"}, ["b.py"]))
        self.assertTrue(_machine.tool_scope_ok(
            root, "write_file", {"path": "a.py"}, ["a.py"]))
        self.assertTrue(_machine.tool_scope_ok(
            root, "edit_file", {"path": "sub/a.py"}, ["sub"]))
        self.assertFalse(_machine.tool_scope_ok(
            root, "write_file", {"path": "../x.py"}, ["a.py"]))
        self.assertTrue(_machine.tool_scope_ok(
            root, "write_file", {"content": "x"}, ["a.py"]))

    # ---- 支持层：_tool_allowlist / _response_format ----

    def test_tool_specs_allowlist(self):
        cfg = self.cfg()
        cfg._active_skills = None
        cfg._tool_allowlist = {"read_file"}
        specs = _tools.tool_specs(cfg)
        self.assertEqual([s["function"]["name"] for s in specs], ["read_file"])

    def test_chat_empty_allowlist_omits_tools(self):
        srv = self.server(final("ok"))
        cfg = self.cfg(url=srv.url)
        cfg._tool_allowlist = set()
        with captured():
            _llm.chat([{"role": "user", "content": "hi"}], cfg,
                      stream=False, label="test")
        body = srv.requests[0]
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)

    def test_chat_response_format(self):
        srv = self.server(final("ok"))
        cfg = self.cfg(url=srv.url)
        cfg._response_format = {"type": "json_object"}
        with captured():
            _llm.chat([{"role": "user", "content": "hi"}], cfg,
                      stream=False, label="test")
        body = srv.requests[0]
        self.assertEqual(body["response_format"], {"type": "json_object"})

    # ---- 打手模式 CLI 集成测试 ----

    def test_protocol_cli_json(self):
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        proc = self.run_cli("--protocol", env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        info = json.loads(proc.stdout)
        self.assertEqual(info["protocol"], "rustacat.machine/1")
        self.assertIn("tools", info)
        self.assertIn("formats", info)

    def test_machine_json_schema_and_request_shape(self):
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        schema_path = os.path.join(self.tmp, "schema.json")
        with open(schema_path, "w", encoding="utf-8") as fh:
            json.dump({"type": "object", "required": ["answer"],
                       "properties": {"answer": {"type": "integer"},
                                      "name": {"type": "string"}},
                       "additionalProperties": False}, fh)
        srv = self.server(final('{"answer":42,"name":"ok"}'))
        task = json.dumps({"protocol": "rustacat.machine/1", "task": "ping",
                           "tools": ["read_file"],
                           "allowed_fields": ["answer", "name"]})
        proc = self.run_cli(
            "-f", "--format", "json", "--schema", schema_path,
            "--constrained", "--url", srv.url, "--model", "test-model",
            "--no-web", "--no-shell", "--context", "8192", "--no-stream",
            "--retries", "0", "-r", self.root,
            input_text=task, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), '{"answer":42,"name":"ok"}')
        self.assertEqual(len(srv.requests), 1)
        req = srv.requests[0]
        self.assertEqual(len(req["messages"]), 2)
        self.assertEqual(req["messages"][0]["role"], "system")
        self.assertEqual(req["messages"][0]["content"], _machine.SYSTEM_PROMPT)
        self.assertIn("TASK: ping", req["messages"][1]["content"])
        self.assertIn("SCHEMA:", req["messages"][1]["content"])
        self.assertEqual([t["function"]["name"] for t in req["tools"]],
                         ["read_file"])
        self.assertEqual(req["response_format"]["type"], "json_schema")
        self.assertEqual(req["response_format"]["json_schema"]["name"],
                         "acat_output")

    def test_machine_line_output(self):
        srv = self.server(final("pong"))
        task = json.dumps({"task": "ping"})
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        proc = self.run_cli(
            "-f", "--format", "line", "--no-web", "--no-shell",
            "--url", srv.url, "--model", "test-model", "--context", "8192",
            "--no-stream", "--retries", "0", "-r", self.root,
            input_text=task, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "OK\tpong\n")

    def test_machine_task_parse_error(self):
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        proc = self.run_cli(
            "-f", "--no-web", "--no-shell", "--url", "http://127.0.0.1:9/x",
            "--model", "test-model", "--context", "8192", "--no-stream",
            "--retries", "0", "-r", self.root,
            input_text="not json", env=env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["error"], "ERR_PARSE")

    def test_machine_no_shell_gate(self):
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        task = json.dumps({"task": "x", "tools": ["run_shell"]})
        proc = self.run_cli(
            "-f", "--no-shell", "--no-web", "--url", "http://127.0.0.1:9/x",
            "--model", "test-model", "--context", "8192", "--no-stream",
            "--retries", "0", "-r", self.root,
            input_text=task, env=env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["error"], "ERR_PARSE")
        self.assertIn("未知工具", out["message"])

    def test_machine_tool_loop_writes_file(self):
        srv = self.server(tool_response(("write_file", {"path": "a.txt",
                                                         "content": "hi"})),
                          final("done"))
        task = json.dumps({"task": "write a.txt", "tools": ["write_file"],
                           "allowed_files": ["a.txt"]})
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        proc = self.run_cli(
            "-f", "--format", "line", "--no-web", "--no-shell",
            "--url", srv.url, "--model", "test-model", "--context", "8192",
            "--no-stream", "--retries", "0", "-r", self.root,
            input_text=task, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "OK\tdone\n")
        with open(os.path.join(self.root, "a.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "hi")
        self.assertEqual(len(srv.requests), 2)
        second = srv.requests[1]
        tool_msgs = [m for m in second["messages"] if m["role"] == "tool"]
        self.assertTrue(tool_msgs)
        self.assertTrue(any("已写入" in m["content"] for m in tool_msgs))

    def test_machine_write_scope_error(self):
        srv = self.server(tool_response(("write_file", {"path": "bad.txt",
                                                         "content": "x"})))
        task = json.dumps({"task": "write bad.txt", "tools": ["write_file"],
                           "allowed_files": ["ok.txt"]})
        env = dict(os.environ)
        env["ACAT_MODELS"] = os.path.join(self.tmp, "missing-models.json")
        proc = self.run_cli(
            "-f", "--no-web", "--no-shell", "--url", srv.url,
            "--model", "test-model", "--context", "8192", "--no-stream",
            "--retries", "0", "-r", self.root,
            input_text=task, env=env)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["error"], "ERR_SCOPE")
        self.assertEqual(len(srv.requests), 1)
        self.assertFalse(os.path.exists(os.path.join(self.root, "bad.txt")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
