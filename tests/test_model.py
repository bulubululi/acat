"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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

    def test_repeated_blocked_calls_abort(self):
        # 弱模型反复重试同一失败调用: 前 2 次真失败, 第 3 次起被拦截；
        # 连续被拦截 5 次(第 7 步)必须中止本轮，而不是耗到 max_steps。
        srv = self.server(*[tool_response(("read_file", {"path": "missing.txt"}))
                            for _ in range(10)], final("不该到这里"))
        cfg = self.cfg(url=srv.url, max_steps=20)
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "读 missing.txt"}]
        with captured() as (out, err):
            ok = agent.run_turn(messages, cfg)
        self.assertFalse(ok)
        self.assertIn("中止本轮", err.getvalue() + out.getvalue())
        self.assertEqual(len(srv.requests), 7)
        # 第 5 步(被拦截 3 次)应插入提醒
        self.assertTrue(any("已多次被拦截" in str(m.get("content") or "")
                            for m in messages))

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
        # 回答后照旧打印 token 统计；/status 里也分 3 行展示
        self.assertIn("tokens: 1,290", err.getvalue())
        cfg.ui.rich = False
        with captured() as (out, err):
            cfg.ui.status(cfg)
        text = out.getvalue()
        self.assertIn("tokens: in 1,234 + out 56 = 1,290", text)
        self.assertIn("缓存 1,000 / 81.0%", text)
        self.assertIn("上下文 100,000", text)
        self.assertIn("上次用量", text)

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
        self.assertLess(text.index("回答正文"), text.index("tokens: 7"))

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
        self.assertIn("tokens: 14", text)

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
        hidden = agent.parse_args(["-r", self.root, "--hide-reasoning",
                                   "--no-stream"])
        self.assertFalse(hidden.show_reasoning)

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
        self.assertEqual(text, "tokens: 1,290 | 缓存 81.0% | 上下文 87.1%")
        timed = agent._format_usage(
            make_usage(1234, 56, 1000), 10000, elapsed=1.0)
        self.assertEqual(
            timed, "tokens: 1,290 | 56.0 t/s（缓存 81.0%） | 上下文 87.1%")
        self.assertEqual(agent._format_usage(make_usage(1, 1), 0), "tokens: 2")
        self.assertEqual(agent._format_usage(None, 1000), "")

    def test_format_usage_lines(self):
        lines = agent._format_usage_lines(
            make_usage(1234, 56, 1000), 10000)
        self.assertEqual(len(lines), 3)
        self.assertIn("tokens: in 1,234 + out 56 = 1,290", lines[0])
        self.assertIn("缓存 1,000 / 81.0%", lines[1])
        self.assertIn("上下文 10,000, 剩 8,710", lines[2])
        self.assertEqual(len(agent._format_usage_lines(make_usage(1, 1), 0)), 1)
        self.assertEqual(agent._format_usage_lines(None, 1000), [])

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
