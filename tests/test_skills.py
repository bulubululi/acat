"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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
