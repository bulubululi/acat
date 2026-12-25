"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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
        with mock.patch.object(_ui_input, "_PTANSI", lambda text: text):
            text = inp.prompt_raw(root)
        self.assertEqual(text, "hello")
        message = captured["message"]
        label_line = message.splitlines()[-1]
        self.assertIn("acat", label_line)
        self.assertNotIn("agent-2026", label_line)

    def test_prompt_color_highlight_and_separator(self):
        term = agent.Terminal(no_color=True, no_spinner=True)
        # 关闭颜色时不输出任何 ANSI，也不打印分隔线
        self.assertEqual(term.prompt_separator(), "")
        self.assertNotIn("\033[", term.prompt(self.root))
        # 开启颜色时提示符带背景色，上方有细分隔线
        term.color = True
        colored = term.prompt(self.root)
        self.assertIn(term.PROMPT_BG, colored)
        self.assertIn("❯", colored)
        sep = term.prompt_separator()
        self.assertTrue(sep.startswith(term.CYAN))
        self.assertIn("─", sep)
        self.assertTrue(sep.endswith("\n"))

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

    def test_slash_max_commands(self):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["TERM"] = "dumb"
        env.pop("NO_COLOR", None)
        result = self.run_cli(
            "-r", self.root, "--url", "http://127.0.0.1:9/x", "--context",
            "100000", "--retries", "0", "--no-color", "--no-spinner",
            input_text="/max\n/max abc\n/max 0\n/max 30\n/max\n/max 5000\n"
                       "/max\n/status\n/exit\n", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("当前最大步数: 3000", result.stdout)
        self.assertIn("/max 需要正整数: abc", result.stderr)
        self.assertIn("/max 需要正整数: 0", result.stderr)
        self.assertIn("已设置最大步数: 30", result.stdout)
        self.assertIn("当前最大步数: 30", result.stdout)
        self.assertIn("已截到上限 1000", result.stdout)
        self.assertIn("当前最大步数: 1000", result.stdout)
        self.assertIn("最大步数   1000", result.stdout)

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

        with mock.patch.object(_cli_chat, "_input", return_value=FakeInput()), \
                mock.patch.object(_cli_turn, "run_turn", side_effect=fake_run_turn), \
                mock.patch.object(_cli_chat, "_handoff_summary",
                                  return_value=("交接报告内容", None)), \
                mock.patch.object(_cli_chat, "_save_session",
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

        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
                mock.patch.object(_cli_turn, "run_turn", side_effect=fake_run_turn), \
                mock.patch.object(_cli_chat, "_handoff_summary",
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
            with mock.patch.object(_cli_chat, "_input", return_value=FakeInput()), \
                    mock.patch.object(_cli_turn, "run_turn",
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
                _cli_chat, "_input",
                return_value=self.fake_input(["第一问", "第二问", "/exit"])), \
                mock.patch.object(_cli_turn, "run_turn",
                                  side_effect=fake_run_turn), \
                mock.patch.object(_cli_chat, "recall_lessons",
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
            with mock.patch.object(_cli_chat, "_input", return_value=FakeInput()):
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
                        _ui_input.select, "select",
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
                        _ui_input.select, "select",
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
                with mock.patch.object(_ui_input.select, "select") as selector:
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
        self.assertEqual(_ui_input.COMMANDS[:2], ["/new", "/n"])
        self.assertNotIn("/profile", _ui_input.COMMANDS)
        self.assertIn("/undo", _ui_input.COMMANDS)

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

    def test_usage_bar_adaptive(self):
        cfg = self.cfg()
        cfg.model = "my-model"
        cfg.root = "/Users/user/tools/MyProj"
        term = cfg.ui
        term.usage_text = "tokens: 1,290 | 56.0 t/s（缓存 81.0%） | 上下文 87.1%"
        inp = _ui._Input.__new__(_ui._Input)
        inp.cfg = cfg
        usage = term.usage_text
        full = usage + " | my-model | MyProj"
        term._term_width = lambda: 200
        self.assertEqual(inp._toolbar(), full)
        # 窄一点：先丢工作目录
        term._term_width = lambda: term._text_width(usage + " | my-model")
        line = inp._toolbar()
        self.assertTrue(line.endswith("my-model"))
        self.assertNotIn("MyProj", line)
        # 再窄：丢模型
        term._term_width = lambda: term._text_width(usage)
        line = inp._toolbar()
        self.assertEqual(line, usage)
        # 极窄：丢速度/缓存段，保留 tokens 和上下文
        term._term_width = lambda: 20
        line = inp._toolbar()
        self.assertIn("tokens: 1,290", line)
        self.assertIn("上下文 87.1%", line)
        self.assertNotIn("t/s", line)
        # 上下文剩余 < 50% 时提示符变红
        term.usage_text = "tokens: 1 | 上下文 40.0%"
        self.assertTrue(term._context_low())
        term.usage_text = "tokens: 1 | 上下文 50.0%"
        self.assertFalse(term._context_low())

    def test_status_usage_three_lines(self):
        cfg = self.cfg()
        term = cfg.ui
        cfg._last_usage = {
            "prompt_tokens": 1234, "completion_tokens": 56,
            "total_tokens": 1290,
            "prompt_tokens_details": {"cached_tokens": 1000}}
        cfg.context = 100000
        term.rich = False
        with captured() as (out, err):
            term.status(cfg)
        text = out.getvalue()
        usage_lines = []
        for line in text.splitlines():
            s = line.strip()
            if (s.startswith("tokens: in") or s.startswith("缓存 ")
                    or (s.startswith("上下文 ") and ", 剩" in s)):
                usage_lines.append(s)
        self.assertEqual(len(usage_lines), 3)
        self.assertIn("tokens: in 1,234 + out 56 = 1,290", usage_lines[0])
        self.assertIn("缓存 1,000 / 81.0%", usage_lines[1])
        self.assertIn("上下文 100,000, 剩 98,710 (98.7%)", usage_lines[2])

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

    def test_show_reasoning_default_hidden(self):
        self.assertIs(agent.Config().show_reasoning, False)
        parser = agent.build_parser()
        self.assertIs(parser.parse_args([]).show_reasoning, False)
        self.assertIs(parser.parse_args(["--show-reasoning"]).show_reasoning, True)
        self.assertIs(parser.parse_args(["--hide-reasoning"]).show_reasoning, False)

    def test_reasoning_end_clears_scrollback(self):
        import unittest.mock as mock
        term = agent.Terminal(no_color=True, no_spinner=True)
        # 超过一屏：连滚动历史一起清
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), \
                mock.patch.object(term, "reasoning_capable", return_value=True), \
                mock.patch.object(term, "_term_size", return_value=(80, 24)):
            self.assertTrue(term.reasoning_begin())
            term.reasoning_write("line\n" * 30)
            term.reasoning_end()
        self.assertIn("\033[2J\033[3J\033[H", err.getvalue())
        # 短推理：上移 lines 行清到屏底，不清滚动历史
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), \
                mock.patch.object(term, "reasoning_capable", return_value=True), \
                mock.patch.object(term, "_term_size", return_value=(80, 24)):
            self.assertTrue(term.reasoning_begin())
            term.reasoning_write("a\nb\nc\n")
            term.reasoning_end()
        out = err.getvalue()
        self.assertNotIn("\033[3J", out)
        self.assertIn("\033[4A\033[J", out)

    def test_ctrl_c_tracker(self):
        tracker = agent._CtrlCTracker(window=5)
        self.assertFalse(tracker.should_exit())
        self.assertTrue(tracker.should_exit())
        self.assertFalse(tracker.should_exit())

    def test_ctrl_c_at_prompt_cancels_once(self):
        cfg = self.cfg()
        fake = self.fake_input([KeyboardInterrupt(), "/exit"])
        import unittest.mock as mock
        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
                captured() as (out, err):
            agent.run_chat(cfg)
        self.assertIn("已取消输入", out.getvalue())
        self.assertNotIn("已退出", out.getvalue())
        self.assertEqual(fake.history, ["/exit"])

    def test_ctrl_c_at_prompt_twice_exits(self):
        cfg = self.cfg()
        fake = self.fake_input([KeyboardInterrupt(), KeyboardInterrupt()])
        import unittest.mock as mock
        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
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

        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
                mock.patch.object(_cli_turn, "run_turn", side_effect=interrupt), \
                captured() as (out, err):
            agent.run_chat(cfg)
        self.assertEqual(len(calls), 1)
        text = out.getvalue()
        self.assertIn("已中断本轮", text)
        self.assertIn("再按一次 Ctrl+C 退出", text)
        self.assertIn("已退出", text)
        self.assertEqual(fake.history, ["第一问"])

    @staticmethod
    def _assert_tool_calls_paired(messages):
        """每个 assistant 的 tool_call_id 后面必须有对应的 tool 消息。"""
        for idx, msg in enumerate(messages):
            if msg.get("role") != "assistant" or not msg.get("tool_calls"):
                continue
            ids = {c.get("id", "") for c in msg["tool_calls"]}
            for follow in messages[idx + 1:]:
                if follow.get("role") == "assistant":
                    break
                if follow.get("role") == "tool":
                    ids.discard(follow.get("tool_call_id", ""))
            assert not ids, f"悬空的 tool_call: {ids}"

    def test_interrupt_drops_unpaired_tool_calls(self):
        # 模拟中断前状态: 已完成步骤(assistant+tool) + 未配对 assistant(id1,id2) + tool(id1)
        pre_turn = [
            {"role": "assistant", "content": "先查一下"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "id0", "function": {"name": "read_file"}}]},
            {"role": "tool", "tool_call_id": "id0", "content": "文件内容"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "id1", "function": {"name": "read_file"}},
                            {"id": "id2", "function": {"name": "web_search"}}]},
            {"role": "tool", "tool_call_id": "id1", "content": "部分结果"},
        ]
        import unittest.mock as mock

        cfg = self.cfg()
        fake = self.fake_input(["第一问", KeyboardInterrupt()])
        holder = {}

        def capture(messages, cfg):
            holder["messages"] = messages
            messages.extend(pre_turn)
            raise KeyboardInterrupt

        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
                mock.patch.object(_cli_turn, "run_turn",
                                  side_effect=capture), \
                captured() as (out, err):
            agent.run_chat(cfg)
        msgs = holder["messages"]
        # 未配对的 assistant 与 tool(id1) 应被删除
        for msg in msgs:
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                ids = {c.get("id", "") for c in msg["tool_calls"]}
                assert "id1" not in ids and "id2" not in ids
            assert msg.get("tool_call_id") != "id1"
        # 之前已完成的步骤保留
        assert any(m.get("role") == "tool"
                   and m.get("tool_call_id") == "id0" for m in msgs)
        assert any(m.get("content") == "文件内容" for m in msgs)
        # 中断标记存在
        assert any("Ctrl+C 中断" in str(m.get("content", ""))
                   for m in msgs if m.get("role") == "user")
        self._assert_tool_calls_paired(msgs)

    def test_interrupt_keeps_fully_paired_tail(self):
        # 流式输出期间中断: 末尾已完整配对, 不应误删
        pre_turn = [
            {"role": "assistant", "content": "",
             "tool_calls": [{"id": "id0", "function": {"name": "read_file"}}]},
            {"role": "tool", "tool_call_id": "id0", "content": "文件内容"},
        ]
        import unittest.mock as mock

        cfg = self.cfg()
        fake = self.fake_input(["第一问", KeyboardInterrupt()])
        holder = {}

        def capture(messages, cfg):
            holder["messages"] = messages
            messages.extend(pre_turn)
            raise KeyboardInterrupt

        with mock.patch.object(_cli_chat, "_input", return_value=fake), \
                mock.patch.object(_cli_turn, "run_turn",
                                  side_effect=capture), \
                captured() as (out, err):
            agent.run_chat(cfg)
        msgs = holder["messages"]
        # 已完成的 assistant/tool 步骤保留
        assert any(m.get("role") == "tool"
                   and m.get("tool_call_id") == "id0" for m in msgs)
        assert any(m.get("content") == "文件内容" for m in msgs)
        assert any("Ctrl+C 中断" in str(m.get("content", ""))
                   for m in msgs if m.get("role") == "user")
        self._assert_tool_calls_paired(msgs)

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
        completer = _ui_input._AgentCompleter(lambda: self.root)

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
        with mock.patch.object(_ui_input, "PromptSession", FakeSession), \
                mock.patch.object(_ui_input, "HISTORY_FILE",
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

    def test_parse_args_returns_config_dataclass(self):
        from agent.config import Config
        cfg = agent.parse_args(["-r", self.root, "--no-stream"])
        self.assertIsInstance(cfg, Config)
        self.assertTrue(cfg.allow_shell)
        self.assertEqual(cfg.max_steps, 3000)
        self.assertFalse(cfg.stream)
        # 未在 dataclass 声明的动态属性仍可写入（运行期状态）
        cfg._whatever = 1
        self.assertEqual(cfg._whatever, 1)

    def test_web_read_firecrawl_key_respects_empty_cfg(self):
        # 显式禁用（cfg 上为空串）时不得回退读取环境变量里的真实 key
        import unittest.mock as mock
        from agent.skills import web_read as _wr
        cfg = self.cfg()
        cfg.firecrawl_api_key = ""
        with mock.patch.dict(os.environ, {"FIRECRAWL_API_KEY": "leak-key"}):
            self.assertEqual(_wr._firecrawl_key(cfg), "")
            cfg.firecrawl_api_key = "cfg-key"
            self.assertEqual(_wr._firecrawl_key(cfg), "cfg-key")

    def test_interjector_reads_lines_without_blocking(self):
        from agent.interject import Interjector
        r, w = os.pipe()

        class FakeStdin:
            def isatty(self):
                return True

            def fileno(self):
                return r

        interj = Interjector(FakeStdin())
        try:
            self.assertTrue(interj.supported())
            interj.start()
            os.write(w, b"first\nsec")
            deadline = time.monotonic() + 2
            got = []
            while time.monotonic() < deadline:
                got = interj.take()
                if got:
                    break
                time.sleep(0.02)
            self.assertEqual(got, ["first"])
            os.write(w, b"ond\n\n  \n")
            deadline = time.monotonic() + 2
            got = []
            while time.monotonic() < deadline:
                got = interj.take()
                if got:
                    break
                time.sleep(0.02)
            # 跨两次读取拼出 second；空行与纯空白行被忽略
            self.assertEqual(got, ["second"])
        finally:
            interj.stop()
            os.close(w)
            os.close(r)

    def test_interjector_disabled_when_not_tty(self):
        from agent.interject import Interjector
        interj = Interjector(io.StringIO("x\n"))
        self.assertFalse(interj.supported())
        interj.start()
        self.assertIsNone(interj._thread)
        self.assertEqual(interj.take(), [])

    def test_run_turn_drains_interjection_between_steps(self):
        import unittest.mock as mock
        from agent.interject import Interjector
        cfg = self.cfg()
        cfg.max_steps = 3
        interj = Interjector()
        cfg._interjector = interj
        messages = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "做点事"}]
        seen = []

        def fake_chat(messages, cfg, **kw):
            seen.append([m.get("content") for m in messages
                         if m.get("role") == "user"])
            if len(seen) == 1:
                interj._queue.put("顺便加一个测试")
                return {"content": "", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "list_dir",
                                 "arguments": "{\"path\": \".\"}"}}],
                    "_finish_reason": "tool_calls", "_streamed": False}
            return {"content": "好的", "_finish_reason": "stop",
                    "_streamed": False}

        with mock.patch.object(_cli_turn, "chat", side_effect=fake_chat), \
                captured() as (out, err):
            ok = _cli.run_turn(messages, cfg)
        self.assertTrue(ok)
        self.assertEqual(len(seen), 2)
        self.assertNotIn("顺便加一个测试", seen[0])
        self.assertIn("顺便加一个测试", seen[1])
        self.assertIn("已注入插话", out.getvalue() + err.getvalue())
        user_msgs = [m["content"] for m in messages
                     if m.get("role") == "user"]
        self.assertIn("顺便加一个测试", user_msgs)

    def test_run_turn_wrapper_continues_after_interjection(self):
        import unittest.mock as mock

        class FakeInterj:
            def __init__(self):
                self.rounds = 0

            def start(self):
                pass

            def stop(self):
                pass

            def take(self):
                self.rounds += 1
                return ["结束时补一句"] if self.rounds == 1 else []

        cfg = self.cfg()
        messages = [{"role": "user", "content": "开始"}]
        calls = []

        def fake_turn(messages, cfg):
            calls.append(len(messages))
            messages.append({"role": "assistant", "content": "半截"})
            return True

        with mock.patch.object(_cli_turn, "Interjector", FakeInterj), \
                mock.patch.object(_cli_turn, "run_turn", side_effect=fake_turn), \
                captured():
            ok = _cli._run_turn_with_interject(messages, cfg)
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            [m["content"] for m in messages if m["role"] == "user"],
            ["开始", "结束时补一句"])
        self.assertIsNone(getattr(cfg, "_interjector", None))
