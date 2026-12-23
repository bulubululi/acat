"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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
                mock.patch.object(_cli_chat, "_input", return_value=FakeInput()):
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
