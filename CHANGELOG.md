# CHANGELOG

## 2026-12-26 00:52

- src/agent/llm.py
- src/agent/ui.py

## 2026-12-26 00:51

- src/agent/cli_args.py
- src/agent/config.py
- src/agent/ui.py
- docs/usage.md
- tests/test_ui_cli.py
- tests/test_model.py

## 2026-12-26 00:46

- cli_chat.py: 修复交互模式 Ctrl+C 中断丢失该轮工具进度的问题——原 `del messages[mark + 1:]` 一刀切删掉本轮所有 assistant/tool 步骤，改为从尾部回退到最后一个完整配对点，只删末尾未配对的 assistant(tool_calls) 及其部分 tool 结果，保留已完成步骤、turn_context 提醒与插话；中断标记文案改为提示"已完成步骤见上文，请从断点继续"。
- tests/test_ui_cli.py: 新增 test_interrupt_drops_unpaired_tool_calls（工具执行期间中断只删未配对部分）与 test_interrupt_keeps_fully_paired_tail（流式输出期间中断不误删），及 _assert_tool_calls_paired 配对规范校验。

## 2026-12-24 01:03

- 测试提速：tests/_support.py 的 mock HTTP 服务 serve_forever 设 poll_interval=0.01，252 个用例从约 55s 降到约 11s。
- 减少每轮重复 IO：新增 src/agent/fscache.py（按路径+mtime+大小缓存文本读取），profile.md / AGENTS.md / 技能提示 *.md 走缓存；lessons 命中计数改为内存累积、退出或下次写盘时统一落盘（flush_pending_hits）；cli.py 启动时 load_profiles 只读一次。
- 清理拆包后遗留的无用 import（cli.py / cli_chat.py / cli_turn.py / tools.py / ui.py / tools_shell.py，共约 290 个），保留测试与包导出仍引用的重导出。
- README：Python 版本徽章 3.8+ 改为 3.9+（代码用了 str.removeprefix）。

## 2026-12-21 09:54

- skills: 新增 big-task-protocol skill（~/.Agent/skills/big-task-protocol.md），触发关键词“复杂任务”/“大任务”激活分步模式（识别大活 → git 备份 → 建 /tmp 目录 → 分步执行 → 验收驱动）。

## 2026-12-20 17:25

- web_search/web_read: 新增进程内 TTL 缓存（_cache.py），15 分钟内重复搜索/读取直接复用，减少请求。
- web_read: 截断时落盘临时文件并返回路径；新增 JS 占位页检测提示。

## 2026-12-20 01:41

- memory.py: 修复 lesson ID 生成 bug——原用条数+1，删除条目后会撞号；改为取现有最大 ID+1。
- 数据修复：~/.Agent/lessons.jsonl 13 条重编号（l_001~l_013），原文件备份为 lessons.jsonl.bak。

## 2026-12-20 00:53

- prompts.py: 系统提示新增两条规则——shell 结果先看 exit code、收齐再答（信息收集完再下结论）。

## 2026-12-19 23:46

- shell_session: 连续空转 poll 拦截（3 次提示 / 5 次拒绝）+ 提示词规则，根治轮询耗尽步数问题。

## 2026-12-19 23:45

- web_read: 正文提取优先用 trafilatura（可选依赖），未安装回退内置 HTMLParser；标题/日期仍用 HTMLParser。
- shell_session: poll 新增 `wait_seconds` 参数（默认 30s），减少连续轮询耗尽步数。
- README: 删除 "3B–14B" 参数范围；GitHub Description/Topics 已设置。

## 0.01

首个版本。

- 本地小模型 CLI Agent：交互/一次性任务、工具调用、会话与记忆、技能。
- 打手模式（`-f/--machine`）：stdin JSON 任务、stdout 机器协议（json/line/diff）；`--protocol`、`--format`、`--schema`、`--constrained`；工具白名单、`allowed_files`/`allowed_fields`、diff 头校验、错误码/退出码。
- `skills/acat-worker/` 大模型 skill；README、usage、machine 文档与自测。

## 2026-12-19 23:23

- /Users/user/tools/Agent/README.md

已改好，中英文两处都删掉了 "3B–14B"（英文版顺带去了 "quantized"，因为它是跟着参数范围说的；如需保留告诉我）：

- 中文：acat 是面向本地跑的小模型（llama.cpp/Ollama/vLLM 等 OpenAI 兼容后端）做了优化的 CLI Agent……
- 英文：acat is a CLI Agent optimized for small local models 


## 2026-12-19 23:25

- /Users/user/tools/Agent/README.md

完成，汇报一下：

1. **Description**（已生效）：`CLI agent for small local models (OpenAI-compatible: llama.cpp/Ollama/vLLM) & token-saving worker for big models`
2. **Topics**（已生效）：`llm, cli, agent, ollama, llama-


## 2026-12-19 23:38

- /Users/user/tools/Agent/src/agent/skills/web_read.py

遇到 PEP 668 限制：Homebrew 的 Python 3.14 不允许直接 pip 装包（刚才那次装进了 3.9 的用户目录，3.14 用不到）。

代码本身已做好"没装 trafilatura 就回退"的处理，所以不装也能正常工作。要验证 trafilatura 路径的话，有两个选择：

1. `python3 -m pip install --user --break-system-


## 2026-12-19 23:43

- /Users/user/tools/Agent/src/agent/tools.py

已完成。`shell_session` 的 poll 现在支持 `wait_seconds` 参数（默认 30 秒），模型 poll 一次会等最多 30 秒直到有新输出或进程结束，不再每秒刷一次。已提交。


## 2026-12-19 23:44

- /Users/user/tools/Agent/CHANGELOG.md

已记录并提交（c8d6263）：

- **CHANGELOG.md**：新增 2026-12-19 23:45 条目，记录 web_read（trafilatura 可选依赖）、shell_session（poll wait_seconds）、README 改动
- **memory.md**：acat 项目索引已有（路径 + README.md），无需更新

本地共 4 个新提交未推送：REA


## 2026-12-19 23:46

- /Users/user/tools/Agent/src/agent/tools.py
- /Users/user/tools/Agent/src/agent/prompts.py

根治方案已落地（commit `f2bca2b`），三层防护：

1. **poll 默认等 30s**（上一轮已加）：一次 poll 顶半分钟
2. **空转拦截**（本轮）：`_shell_session_message` 按会话记 `idle_polls`——连续 3 次无新输出时附加提示"不要继续 poll 刷步数，改用 run_shell 查日志"；第 5 次直接返回错误拒绝执行。有新输


## 2026-12-19 23:46

- /Users/user/tools/Agent/CHANGELOG.md

已记录并提交（2cb0b67）：CHANGELOG 新增 23:46 条目，记录 shell_session 空转 poll 拦截。memory.md 索引无需更新。

本地有 2 个未推送提交（空转拦截 + CHANGELOG），要推送吗？


## 2026-12-20 00:53

- /Users/user/tools/Agent/src/agent/prompts.py

刚把两条新规则（退出码必查、收齐再答）写进了 acat 的系统提示词 `prompts.py`。现在检查冲突情况并汇报：

**冲突检查结果：**

1. **验证纪律（l_010）**：和铁律 3"汇报真实结果：不声称未验证的事"高度重叠——铁律 3 已经要求"验证了什么、什么没验证"，所以没重复写入，避免冗余。

2. **回答风格（l_009）**：你的 profile.md 里已有"先给结


## 2026-12-20 00:57

- /Users/user/tools/Agent/CHANGELOG.md

已记录并提交（6603761）：

- **prompts.py**：系统提示新增两条规则（exit code 检查、收齐再答）
- **CHANGELOG.md**：补上 2026-12-20 00:53 条目

memory.md 索引无需更新（acat 项目已有）。本地有未推送提交，要推送吗？


## 2026-12-20 01:02

- /Users/user/tools/Agent/日常.md

已创建 `/Users/user/tools/Agent/日常.md`，列出了 5 处规则定义位置和检查要点（冲突、重复、过期等）。


## 2026-12-20 01:27

- /Users/user/tools/Agent/src/agent/prompts.py

已改好，"三条铁律"合并为一条"铁律"。要提交到 git 吗？


## 2026-12-20 01:30

- /Users/user/tools/Agent/src/agent/prompts.py

已替换为精简版，语法检查通过。要提交并推送吗？


## 2026-12-20 01:33

- /Users/user/tools/Agent/src/agent/prompts.py

已替换为详版文言，语法通过，提交并推送完成（bdc402c → main）。


## 2026-12-20 01:40

- /Users/user/tools/Agent/src/agent/memory.py

完成，两件事都做了：

1. **修 bug**：`memory.py` 第 162 行改为取现有最大 ID + 1，不再用条数计数，删除条目后不会再撞号。模块导入验证通过。
2. **重编号数据**：lessons.jsonl 13 条已按顺序重编为 l_001~l_013，验证无重复；原文件备份在 `lessons.jsonl.bak`。

注意：重编号后，之前会话记录里引用的旧 ID（如 l


## 2026-12-20 01:46

- cli.py: `/lessons promote|discard` 支持一次传多个 id，逐个处理并逐行输出结果；单 id 输出格式不变。验证：手动模拟多 id/单 id 均正确，MemoryTests+SkillTests 53 个测试通过。


## 2026-12-20 01:46

- /Users/user/tools/Agent/CHANGELOG.md

记录完成：

- **CHANGELOG.md**：清理了自动追加的两条混乱记录（01:40 残留 + 01:46 截断），合并为一条规范条目
- **git**：已提交 `7a5ca5c`（cli.py + CHANGELOG）
- **memory.md**：acat 项目索引行已存在且路径有效，无需更新


## 2026-12-20 17:29

- /Users/user/tools/Agent/src/agent/skills/_cache.py
- /Users/user/tools/Agent/src/agent/skills/web_search.py
- src/agent/skills/web_read.py
- src/agent/skills/web_search.py
- CHANGELOG.md

完成，已提交 `b8d4be5`。四项优化全部落地：

1. **TTL 缓存**：新增 `_cache.py`，搜索/页面结果 15 分钟内复用（挂在 cfg 实例上，会话间不污染；实时查询缓存 2 分钟）。
2. **截断落盘**：`web_read` 超长内容截断时全文写临时文件，返回路径供 `read_file` 取回。
3. **JS 占位页检测**：正文 <2000 字符且含 "Loa


## 2026-12-20 17:30

- test_agent.py

已修好并提交（`07c3c54`）：测试断言从旧白话文案换成文言版对应短语，该测试通过。全部工作完成，无遗留问题。


## 2026-12-20 17:30

- docs/usage.md

记录完成：

- **CHANGELOG**：已加 2026-12-20 17:25 条目（缓存、落盘、JS 检测、BOM）
- **usage.md**：补充了结果缓存说明，已提交 `6d7356e`
- **memory.md**：acat 条目已存在且路径有效，无需改动
- 全部改动已 commit（`b8d4be5`、`07c3c54`、`6d7356e`）


## 2026-12-20 17:36

- /Users/user/tools/Agent/src/agent/prompts.py

全部完成，验证通过：

**已改（lessons.jsonl）**
- 删 l_006（回答风格，与 profile 重复）、l_007（验证纪律，与系统提示重叠）
- l_002/l_012 统一为"失败先查参数再重试，同参勿连试逾一"
- l_003 测试数更新为 237 个/~70s

**已改（系统提示词 prompts.py）**
- "工具"段新增工具分工规则（read_file/gr


## 2026-12-20 17:39

- src/agent/tools.py

完成。`shell_session` 的 `poll` 输出现在会显示命令和日志路径，格式如：

```
会话: sh1 · cd /Users/user/tools/Agent && python3 -m unittest test_agent -q
状态: running · 已运行 45s
日志: /private/tmp/acat_bg_logs/shell_xxx.log
(新输出...


## 2026-12-20 17:45

- src/agent/cli.py
- src/agent/ui.py

改好了，237 个测试全过。现在 `shell_session` 成功时会直接在屏幕上显示返回内容（状态、命令、日志路径、输出），其他工具保持安静模式不变。

改动两处：
- `cli.py`：`tool_result` 调用传入工具名
- `ui.py`：`shell_session` 成功时打印返回的前几行

你再开个 acat 跑 `sleep 30 && echo done` + poll


## 2026-12-20 21:02

- src/agent/cli.py

全套 237 个测试通过（102s）。

## 已改内容（仅 `src/agent/cli.py`）

1. **修崩溃（约 633 行，`run_turn` 串行工具结果处）**：调用 `note_tool_result` 时加了 `and fargs is not None`，与并行分支的写法一致。
2. **防御性兜底（253 行 `note_tool_result` 开头）**：加了 `f


## 2026-12-20 21:13

- src/agent/tool_index.py
- src/agent/machine.py
- src/agent/cli.py
- src/agent/session.py

这 8 项都已改完，全套 237 个测试通过（耗时 106 秒）。

### 拆分（第 1 条）

- **`cli.py` 1577 → 887 行**，拆出两个新模块：
  - `cli_args.py`（396 行）：`DEFAULT_*` 常量、models.json 与 profile 读写、`_parse_tool_arguments`、argparse 定义、`parse_args`



## 2026-12-20 21:13 代码结构拆分与健壮性/性能小修

- 拆分：cli.py 1577→887 行，新增 cli_args.py（参数与 profile）、cli_commands.py（斜杠命令与状态跟踪）；tools.py 1686→1153 行，新增 tools_fs.py（文件类工具）；原文件重新导出全部旧名字，导入路径不变。
- 修复 run_turn 在工具参数非法 JSON（fargs=None）时 note_tool_result 崩溃；tracker 内部加 fargs 兜底。
- llm.py：_approx_tokens 系数提为常量且可由 cfg 覆盖；_request_with_retry 的 ValueError（非 JSON 截断）不再重试；_probe_context 失败路径记日志。
- tool_index.py：index_output 先查再删，避免每次空 DELETE。
- session.py：_write_json_atomic 写后 flush+fsync。
- tools_fs.py：_oob_error 同名文件提示注明“仅按文件名匹配”。
- cli.py：web 作用域标志回写收进 _merge_parallel_state。
- machine.py 更新过时注释。
- 验证：ruff 未定义名检查通过；237 测试全过。


## 2026-12-20 21:26 结构优化：拆 tools_shell、拆测试、Config dataclass

- tools.py 1153→647 行，再有 shell 相关（run_shell/shell_session/危险命令拦截/后台会话）拆入 tools_shell.py（558 行），原文件重新导出全部名字。
- 修复测试偶发失败真因：web_read._firecrawl_key 在 cfg.firecrawl_api_key="" 时仍回退读环境变量，导致测试泄漏真实 key 去请求 Firecrawl；改为仅当 cfg 缺少该字段时才读环境变量。全套测试 100s→53s。
- test_agent.py 4960 行拆为 tests/ 下 7 个模块（test_files/test_profile/test_memory/test_skills/test_model/test_ui_cli/test_misc）+ tests/_support.py；test_agent.py 保留为兼容入口。
- 新增 src/agent/config.py：Config dataclass 显式声明全部选项字段与运行状态字段及默认值；parse_args()/main() 返回 Config，支持动态属性。
- 新增 2 个回归测试（Config dataclass、firecrawl key 不泄漏）。239 测试全过。

## 2026-12-20 21:27

- src/agent/config.py
- src/agent/cli_args.py
- src/agent/cli.py

三项都做完了，全套 **239 个测试通过（53 秒）**，已提交 `a7e3f6d`。

### 1. `tools.py` 再拆分
- `tools.py` 从 1153 行减到 **647 行**，shell 相关代码（`run_shell`、`shell_session`、危险命令拦截、后台会话管理）已拆入 `tools_shell.py`（558 行），与 `tools_fs.py` 对


## 2026-12-20 21:40 界面改进：输入提示符高亮、按终端宽度截断、/max 命令

- ui.py：TTY 且开启颜色时输入提示符改为深青底亮白字（PROMPT_BG/PROMPT_FG），输入行上方加暗色细分隔线（prompt_separator()）；--no-color/非 TTY 仍为纯文本 `acat ❯ `。
- ui.py：新增 _term_width/_text_width/_clip_width（CJK 按 2 列计）；工具参数（原 200/80 字符）、结果预览（原 160）、错误摘要、搜索标题、进展播报（原 120）改为按终端宽度动态截断。
- cli.py + ui.py：新增 /max [N] 命令，查看/设置 cfg.max_steps（正整数，上限 1000），立即生效并写入 /status、/help、Tab 补全；docs/usage.md 同步。
- 清理死代码：Terminal.last_saved_path、cont_prompt()、_inline_markdown()、_md_line() 及其测试断言。
- 测试：新增 test_prompt_color_highlight_and_separator、test_slash_max_commands；241 测试全过。

## 2026-12-20 22:21 界面/搜索体验与提示词精简

- ui.py + tools_shell.py：run_shell 启动后立刻打印 `--> log: 路径`，完成后用 ANSI 光标上移把该行原地改写为 `✓   log: 路径`（非 TTY 退回另起一行）；删掉工具图标 ⚙️🌐📖 等（TOOL_ICONS/tool_icon）。
- ui.py + llm.py：回答区改为方案 B —— 回答上下各一条暗色分隔线（answer_rule()，宽 20~80 列），流式与非流式一致。
- skills/_http_search.py：TIMEOUT 8→15；_searxng_search.py 复用该常量；web_search.py SEARCH_DEADLINE 8→20（须大于单次超时，原来 deadline 等于 timeout 导致慢后端必超时）；SearXNG 0 结果时带出 unresponsive_engines 原因；全后端失败时提示“全部搜索源不可用”。
- 提示词精简（输出已承载的规则删掉）：web_search PROMPT 613→257 字，web_read 205→146，context7 147→75，vision 138→85；web_search 结果末尾固定加一句“要引用的页面先用 web_read 打开，回答写 S 编号”。技能提示词合计 1475→1363 字。
- 测试：241 全过。

## 2026-12-20 23:13 UI 细节打磨

- ui.py：truecolor 补齐 TRUE_GREEN/TRUE_RED/TRUE_DIM；参考来源区 [S#] 青色加粗、标题/URL 按终端宽度截断并悬挂缩进；/help 有 rich 时改青色边框表格面板；启动面板配置值按宽度截断；推理/临时输出标题前加旋转符号；brief 工具行打印写法简化。
- ui.py + llm.py：分隔线统一青色（CYAN），宽度自适应 `max(20, 终端列数-2)`；新增 print_rule()/take_prompt_separator() 去重（刚画过隔线时不重复画）；去掉回答前多余空行。
- ui.py：输入框/底栏样式保留 git HEAD 实现（prompt_continuation、bottom-toolbar 浅灰配色）。
- token 用量：底栏常驻单行显示不变；/status 新增「上次用量」3 行展示（llm._format_usage_lines：用量/缓存/上下文），cfg 新增 _last_elapsed。
- 测试：243 全过。


## 2026-12-20 23:36 终端配色统一

- ui.py：输入区去掉语法高亮（删 PygmentsLexer/MarkdownLexer 导入），输入框恢复默认样式；底栏改用深青配色，并按 truecolor/256 色分别给样式并显式指定 color_depth（避免十六进制被近似成灰）。
- markdown.py：代码块自注册无高亮主题 `acat-plain`（#f0f0f0 浅灰底、#333333 统一深灰字），行内代码 #e6e6e6 底深灰字；其余 Markdown 渲染（标题、加粗、斜体、列表符号、链接、引用、分隔线、表格、kbd）统一只加粗/斜体/下划线，不再染色。
- 测试：tests.test_ui_cli 59 个通过。


## 2026-12-20 23:43 底栏新格式 + 提示符微调

- ui.py：提示符目录名为 Agent 时显示为 `Acat ❯`；上下文剩余不足 50% 时提示符色块背景变深红（48;5;88），恢复后回深青。
- ui.py + llm.py：底栏改为 `tokens: 总数 | 速度（缓存 %） | 上下文 剩余% | 模型 | 目录`；`_usage_bar_line` 按终端宽度从右往左省略（目录→模型→速度/缓存段），保留 tokens 与上下文百分比；提示符变红改成解析 `上下文 xx%`。
- 测试：tests.test_model / tests.test_ui_cli 共 117 个通过。

## 2026-12-21 00:03 自动快照 /undo 与插话

- 新增 `src/agent/snapshots.py`：`write_file`/`edit_file` 落盘前把目标文件原始内容（新建文件记「原本不存在」）存到 `<temp_root>/acat_snapshots/<项目名>-<sha1前8位>/NNNNNN.json + .bak`；按项目根目录隔离、重启可撤销，每项目保留最近 200 个；恢复用原子写，只允许恢复当前项目根目录内文件。
- `tools_fs.py`：`_write_file`/`_edit_file` 写前调用 `snapshots.save()`；快照失败时结果附说明。`run_shell` 改的文件不在快照内。
- `cli.py`：新增 `/undo`（撤销最近一次）与 `/undo N`（撤 N 次），逐条打印恢复结果；`ui.py` `/help` 加 `/undo`。
- `prompts.py`：`# 工具` 段末尾加一句，文件改错/不满意/Ctrl+C 中断后提示用户输入 `/undo`（或 `/undo N`）恢复（`run_shell` 的改动不在快照内）。
- 新增 `src/agent/interject.py` + `cli.py`：任务执行期间后台线程按行读终端输入（select+os.read，非 TTY 自动停用）；`run_turn` 每步开头 `_drain_interjections()` 把插话作为 user 消息注入，`_run_turn_with_interject()` 在本轮结束后若还有插话则自动续跑下一轮；`ui.interject()` 显示「📝 已注入插话」，`/help` 增加提示。正在流式输出的那一步仍用 Ctrl+C 打断。
- 测试：`tests/test_files.py` 加快照/撤销 2 例；`tests/test_ui_cli.py` 加插话 4 例、改 `/undo` 断言；全套 250 个通过，ruff 无告警；伪终端实测 `/undo` 与插话均生效。

## 2026-12-21 09:54

- /Users/user/tools/Agent/CHANGELOG.md

已记录完成：

- `~/.Agent/memory.md`：acat 行更新（加了 skill 说明）。
- `CHANGELOG.md`：新增 2026-12-21 条目（big-task-protocol skill）。
- `git commit`：`cee6ff3`（备份完成）。

项目说明文档（README.md）路径仍有效，未动。

要不要我丢一个“大任务:xxx”测试 skill 


## 2026-12-21 10:08 重复调用拦截与连续被拦熔断

- tools.py: 重复失败保护把「真实失败次数」和「拦截次数」分开记（原被拦调用也累加 failed，导致提示"已失败 14 次"实际只失败过 2 次）；新增 BLOCKED_PREFIX 与 is_blocked_result()，拦截文案改为"已实际失败 2 次，这是第 N 次拦截，不要重试，换方法或告知用户"。
- cli.py: run_turn 加连续被拦截计数——连拦 3 次插入系统提醒，连拦 5 次直接中止本轮并提示换模型/换说法；中途有正常调用则清零。
- 测试: test_files 补拦截文案断言；test_model 新增 test_repeated_blocked_calls_abort（10 次重复失败调用在第 7 步中止）。全套 251 个通过。



## 2026-12-21 10:11 自动 CHANGELOG 不再写入对话摘要

- cli.py: 自动追加改为 `_append_changelog(cfg, changed_files, "")`，只记时间与文件列表，不再把回复正文（含问句）写进 CHANGELOG。

## 2026-12-21 10:22 CHANGELOG 只写项目目录

- cli_commands.py: `_project_root_for` 找不到项目根（无 .git 且不在 memory.md 登记路径下）时返回 None，不再退回启动目录；`~/.Agent/skills`、`/tmp` 普通目录不再生成 CHANGELOG。
- 测试: test_misc 原“普通目录也写 CHANGELOG”用例改为不写，新增普通目录不生成 CHANGELOG 用例。全套 252 个通过。

## 2026-12-21 10:28 删除 big-task-protocol 技能

- 删除 `~/.Agent/skills/big-task-protocol.md`（流程多次调整后决定弃用）；`~/.Agent/memory.md` acat 行同步去掉该 skill 说明。

## 2026-12-21 18:18 默认最大步数 60 → 3000

- `cli_args.py`: `DEFAULT_MAX_STEPS` 60 → 3000；`config.py`: `Config.max_steps` 默认 60 → 3000；同步 `docs/usage.md` 与 `tests/test_ui_cli.py` 两处断言。
- 交互模式 `/max` 命令的 1000 上限未改。

## 2026-12-22 14:05 修复批处理任务上下文不自动压缩

- `llm.py`: `_compact_history` 原先只按“用户轮次”切分，单条用户消息的批处理任务（如 auto_scan 一次性 prompt）轮次永远 ≤ keep_turns，直接返回 False，读源码多了撑爆上下文（实测 133k > 131k 报 HTTP 400）。
- 新增单次任务模式：`len(user_idxs) <= 1` 时保留 system + 任务消息 + 最近 `SINGLE_TURN_TAIL`(8) 条，中间历史压成摘要插在任务消息之后；切点跳过 `role=tool`，避免 tool 消息脱离 assistant tool_calls 开头。
- 全套测试（test_model 58 + test_ui_cli 64）通过。

## 2026-12-22 14:05

- /Users/user/tools/Agent/CHANGELOG.md

## 2026-12-23 22:28

- 大文件拆分：ui.py (1333行) → ui.py (1036行) + ui_input.py (297行，_Input 交互输入)；cli.py (997行) → cli.py (136行) + cli_turn.py (391行) + cli_chat.py (391行)。
- 修复拆分遗漏：ui_input.py 缺 `import atexit`，导致历史文件保存回调注册被静默吞掉、CLI 历史不再写入；补 import 后 252 测试全过（251 通过 1 跳过）。

## 2026-12-23 22:28

- /Users/user/tools/Agent/CHANGELOG.md
- /Users/user/tools/Agent/docs/usage.md

## 2026-12-23 22:31

- src/agent/prompts.py

## 2026-12-23 22:38

- src/agent/memory.py
- src/agent/skills/learn.py
- src/agent/prompts.py

## 2026-12-23 22:47

- /Users/user/tools/Agent/LICENSE
- /Users/user/tools/Agent/README.md

## 2026-12-23 22:49

- /Users/user/tools/Agent/LICENSE
- /Users/user/tools/Agent/README.md

## 2026-12-26 00:47

- /Users/user/tools/Agent/CHANGELOG.md

## 2026-12-26 00:50

- /Users/user/tools/Agent/src/agent/cli_args.py
- /Users/user/tools/Agent/src/agent/config.py
- /Users/user/tools/Agent/src/agent/ui.py
- /Users/user/tools/Agent/docs/usage.md
- /Users/user/tools/Agent/tests/test_model.py
- /Users/user/tools/Agent/tests/test_ui_cli.py

## 2026-12-26 00:51

- /Users/user/tools/Agent/CHANGELOG.md

## 2026-12-26 00:52

- /Users/user/tools/Agent/src/agent/llm.py
- /Users/user/tools/Agent/src/agent/ui.py
- /Users/user/tools/Agent/CHANGELOG.md
