#!/usr/bin/env python3
"""测试公共支撑：mock HTTP 服务、AgentTestCase 基类与模块导入。

各测试模块通过 `from tests._support import *` 使用这里的全部名字。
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

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT_PATH = os.path.join(BASE_DIR, "acat")
if not os.path.exists(AGENT_PATH):
    AGENT_PATH = os.path.join(BASE_DIR, "agent")
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from agent import cli as _cli, cli_chat as _cli_chat, cli_turn as _cli_turn, input as _input_mod, llm as _llm, session as _session, tools as _tools, ui as _ui, ui_input as _ui_input  # noqa: E402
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
        for module in (_cli, _cli_chat, _cli_turn, _input_mod, _llm, _session, _tools, _ui, _ui_input):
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
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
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
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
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



__all__ = [name for name in list(globals()) if not name.startswith("__")]

