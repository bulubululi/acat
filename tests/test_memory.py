"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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
