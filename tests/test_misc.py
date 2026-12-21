"""拆分自 test_agent.py 的测试用例。"""
from tests._support import *  # noqa: F401,F403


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

    def test_changes_inside_plain_root_do_not_write_changelog(self):
        cfg = self.cfg()
        changed = os.path.join(cfg.root, "x.py")
        open(changed, "w", encoding="utf-8").write("x")
        _cli._append_changelog(cfg, ["x.py"], "summary")
        self.assertFalse(os.path.exists(os.path.join(cfg.root, "CHANGELOG.md")))

    def test_plain_dir_without_project_gets_no_changelog(self):
        cfg = self.cfg()
        plain = os.path.join(self.tmp, "skills")
        os.makedirs(plain)
        changed = os.path.join(plain, "big-task-protocol.md")
        open(changed, "w", encoding="utf-8").write("x")
        _cli._append_changelog(cfg, [changed], "summary")
        self.assertFalse(os.path.exists(os.path.join(plain, "CHANGELOG.md")))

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
