"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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

    def test_snapshot_undo_write_and_edit(self):
        from agent import snapshots
        cfg = self.cfg()
        # 新建文件后撤销 → 文件被删除
        out = agent.execute("write_file", {"path": "s.txt", "content": "v1"}, cfg)
        self.assertIn("已写入", out)
        msgs = snapshots.undo(cfg, 1)
        self.assertIn("已删除新建文件", msgs[0])
        self.assertFalse(os.path.exists(os.path.join(self.root, "s.txt")))

        # 覆写后撤销 → 内容恢复为旧值
        with open(os.path.join(self.root, "s.txt"), "w", encoding="utf-8") as f:
            f.write("old")
        agent.execute("read_file", {"path": "s.txt"}, cfg)
        agent.execute("write_file", {"path": "s.txt", "content": "new"}, cfg)
        with open(os.path.join(self.root, "s.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "new")
        msgs = snapshots.undo(cfg, 1)
        self.assertIn("已恢复", msgs[0])
        with open(os.path.join(self.root, "s.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "old")

        # edit_file 也走快照，连续撤销多次
        agent.execute("read_file", {"path": "s.txt"}, cfg)
        agent.execute("edit_file", {"path": "s.txt", "old_string": "old",
                                     "new_string": "mid"}, cfg)
        agent.execute("read_file", {"path": "s.txt"}, cfg)
        agent.execute("edit_file", {"path": "s.txt", "old_string": "mid",
                                     "new_string": "last"}, cfg)
        with open(os.path.join(self.root, "s.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "last")
        msgs = snapshots.undo(cfg, 2)
        self.assertEqual(len(msgs), 2)
        with open(os.path.join(self.root, "s.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "old")

    def test_snapshot_undo_empty_and_path_guard(self):
        from agent import snapshots
        cfg = self.cfg()
        self.assertIn("没有可撤销", snapshots.undo(cfg, 1)[0])
        # 伪造一条项目外路径的快照，撤销时应拒绝
        directory = snapshots._project_dir(cfg)
        os.makedirs(directory, exist_ok=True)
        outside = os.path.join(self.tmp, "outside.txt")
        with open(outside, "w", encoding="utf-8") as f:
            f.write("x")
        meta = {"seq": 1, "path": outside, "rel": "../outside.txt",
                "existed": True, "tool": "write_file", "time": "t"}
        with open(os.path.join(directory, "000001.json"), "w",
                  encoding="utf-8") as f:
            json.dump(meta, f)
        msgs = snapshots.undo(cfg, 1)
        self.assertIn("跳过", msgs[0])
        with open(outside, encoding="utf-8") as f:
            self.assertEqual(f.read(), "x")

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
        # 被拦截的调用不再累加"已失败"次数，而是单记拦截次数
        self.assertIn("已实际失败 2 次", out)
        self.assertIn("第 1 次拦截", out)
        self.assertTrue(_tools.is_blocked_result(out))
        out = agent.execute("read_file", {"path": "missing.txt"}, cfg)
        self.assertIn("第 2 次拦截", out)
        self.assertIn("已实际失败 2 次", out)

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
        # 前台成功/失败都会在结果末尾给出日志路径，且文件确实存在
        log_lines = [l for l in out.splitlines() if l.startswith("日志: ")]
        self.assertEqual(len(log_lines), 1, out)
        log_path = log_lines[0][len("日志: "):].strip()
        self.assertTrue(os.path.isfile(log_path))
        self.assertIn("acat_bg_logs", log_path)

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
