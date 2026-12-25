# acat 使用说明

本文件是 acat 的完整用法、参数、工具与自测说明；项目介绍与 Token 节省估算见 [README](../README.md)。

## 文档导航

- 项目介绍与 Token 节省估算：[README](../README.md)
- 打手模式协议（-f）：[machine.md](machine.md)
- 技能扩展：[skills.md](skills.md)
- 安全边界与限制：[security.md](security.md)
- 版本更新记录：[CHANGELOG.md](../CHANGELOG.md)
- 大模型 skill：[acat-worker](../skills/acat-worker/SKILL.md)

## 快速开始

源码目录已加入 PATH，任意目录直接输入 `acat` 即可：

```bash
# 一次性任务（用 -r 指定工作根目录）
acat -r /tmp/proj "创建 hello.py 并运行"

# shell 工具默认启用；只读写文件可用 --no-shell 禁用
acat -r . "跑测试并修复失败项"
acat -r . --no-shell "只读写文件"

# 交互模式；/new 新对话，/n 交接新对话，/cd <目录> 切换根目录，/jobs 查看/停止后台命令，/me 查看或追加用户画像，/compact 压缩历史，/save 保存会话，/load 加载会话，/exit 退出
acat -r .

# 默认流式输出(SSE)；等完整响应后一次性显示可加 --no-stream
acat -r . --no-stream "查看这个项目的目录结构"

# 请求里出现 URL、搜索/了解/最近/动态/新闻等意图时自动启用 web_search（并行 SearXNG/AnySearch，配置 key 后加 Tavily/Firecrawl）/ web_read / context7_search；不需要联网时加 --no-web
acat -r . "搜一下 Python 3.14 的新特性并给出处"

# 默认并行 SearXNG + AnySearch；配置 TAVILY_API_KEY / FIRECRAWL_API_KEY 后加入 Tavily / Firecrawl Search
acat -r . "了解皮卡鱼象棋引擎"

# 默认用 Gemini 3.5 Flash-Lite 看图（Google 免费层）；图片需在 --root 或临时目录内
acat -r . "看看 screenshot.png 里写了什么"

# 验证本地网页（真实时间等待异步 Worker/WASM，不用 dump-dom）
acat -r . "用 browser_check 打开 http://127.0.0.1/xqwlight/index.html，等 PikafishAdapter ready 后看状态"

# 查第三方库/框架文档时优先走 Context7（不是通用网页搜索）
acat -r . "查一下 Next.js route 怎么流式返回 OpenAI 响应"
```

交互输入支持多行粘贴、行尾 `\` 续写、Tab 补全命令与路径、Ctrl+R 搜索历史，以及 `~/.Agent/history` 历史持久化（可用 `AGENT_HISTORY_FILE` 覆盖路径；内部仍用 `src/agent`、`~/.Agent` 等旧路径以兼容已有历史）。交互会话默认自动保存到 `~/.Agent/sessions/auto/`（每个会话一个 JSON，用户消息、工具步骤、回答和中断时更新；`/resume` 继续最近一次，`/load` 可列出自动与手动会话；`--no-auto-save` 关闭；默认保留最近 100 个或 30 天）。token 精确统计只在最底部全局状态栏常驻最近一次（`tokens: in … + out … = … | … t/s | 上下文 …, 剩 … (…%)`，有缓存时附缓存命中），不重复打印到回答下方；没有状态栏时才打印在回答下方；工具调用步骤不显示。有后台 shell 在跑时底部状态栏会提示 `⚙ 后台任务 N 个运行中 · /jobs`；输入行在状态栏上方；提示符固定为 `acat ❯`（显式 `-r` 的项目仍显示项目名）。Ctrl+C 一次取消当前输入/当前轮，短时间内连按两次退出。

不指定 `-r` 启动时，acat 以启动时所在目录为工作根目录；需要固定项目目录用 `acat -r <目录>`。

`--root` 必须是已存在的目录；文件工具可访问任意绝对路径（相对路径基于 `--root` 解析）。临时目录默认 `/tmp`（`--temp-root` 可改），模型会把临时文件放到这里，避免在当前项目目录下创建临时文件。

## 项目与运行

本项目保存 acat 的源码、自测与文档。本机 `acat` 命令通过 PATH 直接执行项目的入口脚本（`agent` 保留为兼容别名），不再使用 `~/.local/bin/agent` 副本。

- 可执行入口：[acat](../acat)（薄入口，Python 3；`agent` 为兼容别名）
- 源码包：[src/agent/](../src/agent/)（`cli.py` / `cli_turn.py` / `cli_chat.py` / `tools.py` / `ui.py` / `ui_input.py` / `llm.py`）
- 技能目录：[src/agent/skills/](../src/agent/skills/)（工具型技能与 `prompts/*.md` 提示型技能）
- 大模型 skill：[skills/acat-worker/](../skills/acat-worker/)（供外部大模型/agent 通过 `acat -f` 派单）
- 自测脚本：[test_agent.py](../test_agent.py)
- 全局命令：`acat` 直接调用项目的 [acat](../acat)（源码目录已加入 PATH）
- 当前版本：0.01

核心功能只依赖 Python 标准库。以下包为可选增强，未安装时自动降级：

- `prompt_toolkit`（以及 `pygments`）：交互输入多行编辑、历史持久化、Ctrl+R 搜索、底部状态栏与 Tab 补全；缺失时退回 readline + 原有粘贴探测。
- `rich`：Markdown 渲染（代码高亮、表格）；缺失时退回内置排版。

```bash
python3 -m pip install --user prompt_toolkit rich
```

## 特色介绍

- **安静模式 UI**：工具调用只显示一行 `[n] 图标 → 工具名 关键参数 ✓`，失败才另起一行带错误首行；推理正文默认隐藏。`--show-tools` / `--show-reasoning` 恢复全量。
- **tokens 行只在最终回答后显示**，中间工具步骤不刷屏。
- **temperature 固定 0.2**：采样求稳，减少编造参数/语法。
- **路径幻觉防护**：系统提示词禁止编造路径、要求先确认再操作；`cd` 失败的报错附上真实工作目录，模型第一轮就能纠正。
- **超长输出首尾保留 + 全文索引**：截断保留开头+结尾（合计默认 1600 字符，`--cap-keep` 可调；报错堆栈常在尾部），完整原文落盘 `{temp_root}/acat_tool_logs/` 并写入 SQLite FTS5 索引；模型用常驻技能 `search_tool_log(query)` 按关键词取回被省略的片段，不必整读日志。索引失败时退回旧的 `--max-output` 首尾。
- **长命令自动后台**：`run_shell` 默认最多等待约 10 秒，未结束自动转后台并返回 session_id、PID 和日志路径；之后用 `shell_session` 或 `/jobs` 查看新输出或停止。`gh auth login/refresh`、`vim/less` 等交互命令会自动接管终端，结束后返回。
- **高危命令拦截**：`mkfs` / `dd if=` / `shred` / `curl|sh` / `chmod -R 777 /` 直接拒绝；递归强删只拦绝对路径/家目录/`..`，项目内相对路径放行。
- **重复失败保护**：同一工具同参数连续失败 2 次后跳过，防止死循环。
- **循环调用拦截**：同一调用连续执行 2 次后第 3 次跳过；`A → B → A → B` 交替重复时第 4 次跳过，并提示换策略。
- **工具按需启用**：默认只暴露基础文件/SHELL 工具与 `remember`；联网、浏览器、SSH、看图按请求关键词自动启用，`--all-tools` 可恢复全部暴露。
- **工具参数容错**：常见参数别名自动归一，`"false"` 不再被当成真，工具 JSON 兼容代码块包裹、单引号字典和尾随说明；未知工具会提示最近似候选。
- **编辑前校验**：`edit_file` 与覆盖已有文件的 `write_file` 要求先 `read_file`；文件在读取后又被 `run_shell` 或外部编辑器改动时会拒绝并提示重读。`edit_file` 另支持 `edits` 数组批量修改，全部校验成功才写入。
- **文件查找**：新增 `glob(pattern, path)`（支持 `**` 递归）；`grep` 支持 `context=N` 输出匹配行前后的上下文行；`glob`/`grep` 单次扫描约 12 秒上限，避免在超大目录卡住。
- **多搜索后端并行**：`web_search` 并行调用 SearXNG、AnySearch，以及配置了 key 的 Tavily、Firecrawl Search，再合并去重；SearXNG 默认指向本机 `http://127.0.0.1:8888`，可用 `--searxng-url` 覆盖，`--no-searxng` 禁用。搜索 HTTP 请求统一走公共层：15s 超时（SearXNG 20s）、2MB 响应上限、对 429/5xx/网络异常最多重试 3 次，指数退避并遵循 `Retry-After`；401/402/403/400 不重试。
- **页面级引用**：`web_search` 返回的 R 编号只是检索线索；模型自己看标题/摘要/来源等级决定 `web_read`，读取后登记 S 来源，回答用 `[S1]` 引用，CLI 自动渲染参考来源并提示未引用/无效引用。
- **来源分级与官方补搜**：合并结果按“官方/媒体/普通/二手”排序，低质量站（如 `friday-go.icu`）直接过滤；官方白名单覆盖 AI 厂商与常见语言/框架/开发工具（Rust、Python、Go、Node、React、Vue、Docker 等）。模型/参数类查询按模型家族自动补搜官方域名；`web_search` 支持 `official_domain` 参数显式补搜 `site:<域名>`；不在白名单时从首轮结果中标题含 Release Notes/docs/官方的站点推断候选官方域名再补搜；关键参数优先引用官方来源，二手博客只能当线索。
- **读取容错**：`web_read` 遇到 404 会自动尝试去掉 `.html`/`.htm` 后缀或补结尾 `/` 重试，仍失败时提示改用搜索结果里的原标题链接；读到 `/releases/` 这类版本索引页会注明“只列版本、不含具体特性，请读对应版本公告”，避免模型停在索引页；并尝试从页面 meta/`time` 提取发布日期显示为“页面日期”。
- **结果缓存**：`web_search`/`web_read` 结果在进程内缓存 15 分钟（实时类查询 2 分钟），重复请求直接复用，减少重复抓取；`web_read` 超长内容截断时全文写临时文件并返回路径，可用 `read_file` 取回。
- **终端搜索详情**：每次 `web_search` 后在终端显示结果的标题和日期（不显示 URL/摘要）；`--no-search-details` 可关闭。
- **只读工具并行**：同一轮最多 4 个只读工具（`read_file` / `grep` / `list_dir` / `glob` / `web_search` / `web_read`）并行执行，结果按原调用顺序回填；`read_file` 的读取记录会合并回主状态，后续 `edit_file` 仍通过读取校验。写操作仍串行。
- **上下文自适应**：探测到上下文上限后自动收窄单次 `max_tokens`，避免默认 8192 输出额度直接超限。
- **搜索时效**：`web_search` 保留上游 `published_at`（缺失项标“未提供”），全部缺失时附加“无法确认时效”警告；最近类查询若最新可核验日期超过 90 天会再警告；配置 SearXNG 时新闻/最新类查询会自动带时间范围（SearXNG `time_range=week`、AnySearch `general.realtime`、Tavily/Firecrawl 对应时间过滤）；每轮用户消息后附带当前时间和召回的踩坑经验（不写入 system，保持前缀缓存稳定），并要求未知日期不得推断。新闻/实时类查询的合并结果按发布日期优先排序；回答引用来源少于两个时会提示核对第二来源。
- **自动压缩历史**：超过上下文 70% 自动压缩，配 `--keep-turns` 保留近期对话。

## 参数说明

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `task` | — | — | 一次性任务；省略则进入交互模式 |
| `-r, --root` | — | 启动时所在目录 | 文件操作根目录；省略时使用启动时所在目录；显式传入时使用指定目录 |
| `--temp-root` | `AGENT_TEMP_ROOT` | `/tmp` | 临时文件目录；模型会被提示把临时文件放这里，文件工具可读写该目录 |
| `--allow-shell` | — | 开启 | 启用 `run_shell`（默认已开启，保留兼容） |
| `--no-shell` | — | — | 禁用 `run_shell`（与 `--allow-shell` 互斥） |
| `-f, --machine` | — | 关闭 | 打手模式：stdin JSON 任务、stdout 机器协议；协议与用法见 [machine.md](machine.md) |
| `--protocol` | — | — | 打印机器协议信息 JSON 后退出（不需要模型 profile） |
| `--format` | — | json | 打手模式输出格式：json / line / diff（仅 `-f`） |
| `--schema` | — | 空 | 打手模式 JSON Schema 文件路径（仅 `-f` 且 format=json） |
| `--constrained` | — | 关闭 | 打手模式用 response_format 约束 JSON 输出（需模型服务支持，仅 `-f` 且 format=json） |
| `--no-web` | — | — | 禁用 `web_search` / `web_read` / `context7_search` 联网技能 |
| `--no-changelog` | — | — | 任务结束时不自动把改动追加到改动文件所属项目的 CHANGELOG.md |
| `--searxng-url` | `AGENT_SEARXNG_URL` / `SEARXNG_URL` | `http://127.0.0.1:8888` | SearXNG 地址；默认先试本机 SimpleXNG，失败或空结果回退 AnySearch |
| `--no-searxng` | — | — | 禁用 SearXNG，`web_search` 只走 AnySearch |
| `--searxng-engines` | `SEARXNG_ENGINES` | 空 | SearXNG 引擎列表（如 `baidu,bing`）；留空用实例默认 |
| `--searxng-language` | `SEARXNG_LANGUAGE` | 空 | SearXNG 语言；留空按查询自动选 `zh-CN`/`en-US` |
| `--search-read-top` | — | 0 | 搜索后自动读取前 N 条页面作为兜底；默认 0，由模型自行选择 web_read |
| `--no-search-details` | — | — | 不显示每次搜索结果的标题/日期详情 |
| `--vision-url` | `AGENT_VISION_URL` | Google Gemini OpenAI 兼容端点 | 视觉模型接口 |
| `--vision-model` | `AGENT_VISION_MODEL` | `gemini-3.5-flash-lite` | 视觉模型（Google；免费层限额以 AI Studio 项目为准） |
| `--vision-api-key` | `AGENT_VISION_API_KEY` | 空 | 视觉模型 key；为空时读取环境变量 `GEMINI_API_KEY` |
| `--no-vision` | — | — | 禁用 `view_image` 看图技能 |
| `--all-tools` | — | 关 | 不按请求裁剪技能工具，始终把联网/浏览器/SSH/看图等全部可用工具发给模型 |
| `--max-steps` | — | 3000 | 单次任务最多模型往返步数 |
| `--shell-timeout` | — | 120 | shell 硬超时秒数；若早于自动后台时间则到点终止 |
| `--shell-yield-ms` | — | 10000 | 前台等待多少毫秒后自动转后台并返回 session_id |
| `--read-lines` | — | 200 | `read_file` 默认最多读取行数（上限 200） |
| `--max-chars` | — | 20000 | `read_file` 单次最多返回字符数 |
| `--max-output` | — | 8000 | `run_shell` 单次最多返回字符数 |
| `--cap-keep` | — | 1600 | 工具输出被截断时上下文里仍保留的首尾字符总数；其余写入索引供 `search_tool_log` 检索；设成 ≥ `--max-output` 等同旧行为 |
| `-m, --profile` | — | models.json 的 `default` | 模型 profile 名；`--list-profiles` 列出全部 |
| `--model` | `AGENT_MODEL` | `qwen4-35b-a3b-abliterated-ud-iq4_xs` | 模型名（profile 未提供时生效） |
| `--url` | `AGENT_URL` | `http://192.168.31.221:8080/v1/chat/completions` | Chat Completions 地址（profile 未提供时生效） |
| `--reasoning` | `AGENT_REASONING` | `low` | 推理强度；空字符串则不发送该字段 |
| `--max-tokens` | — | 8192 | 单次回复最大 token 数 |
| `--max-tokens-cap` | — | 32768 | `finish_reason=length` 自动重试时的 token 上限 |
| `--no-auto-retry` | — | — | 禁用 `finish_reason=length` 自动提高额度重试（默认开启） |
| `--context` | — | 0（自动探测） | 上下文 token 数；0 表示请求 `/models` 自动探测，用于显示剩余额度与自动压缩 |
| `--compact-ratio` | — | 0.7 | 估算的下一次请求超过上下文该比例时自动压缩 |
| `--keep-turns` | — | 2 | 自动压缩时保留最近多少轮用户对话 |
| `--no-auto-compact` | — | — | 禁用自动压缩（默认开启；`/compact` 仍可用） |
| `--no-auto-save` | — | — | 交互会话不自动保存到 `~/.Agent/sessions/auto/`（默认开启） |
| `--no-stream` | — | — | 禁用 SSE 流式输出，等完整响应后一次性显示（默认流式） |
| `--show-reasoning` | — | — | 显示推理正文（默认隐藏，只显示“推理中”等待提示；显示时输出前清除，不进入历史） |
| `--show-tools` | — | — | 工具调用显示完整参数与结果（默认只显示成功/失败一行） |
| `--timeout` | — | 600 | 单次模型请求超时秒数；支持 `600` 或 `15s` |
| `--retries` | — | 2 | 请求失败或模型空响应后的重试次数 |
| `--api-key` | `AGENT_API_KEY` | 空 | 可选 Bearer token |
| `--anysearch-api-key` | `ANYSEARCH_API_KEY` | 空 | AnySearch key；为空时匿名可用（按 IP 每天 20 次） |
| `--firecrawl-api-key` | `FIRECRAWL_API_KEY` | 空 | Firecrawl key；用于 Firecrawl Search，也可用于 web_read 抓页 |
| `--tavily-api-key` | `TAVILY_API_KEY` | 空 | Tavily key；与 SearXNG/AnySearch 并行搜索 |
| `--context7-api-key` | `CONTEXT7_API_KEY` | 空 | Context7 key；为空时可匿名使用（低限额） |
| `--no-color` | `NO_COLOR`（存在即禁用） | 自动 | 禁用彩色输出；非 TTY 时自动禁用 |
| `--no-spinner` | — | 自动 | 禁用等待动画；非 TTY 时自动禁用 |
| `-c, --chat` | — | 关闭 | 进入交互对话模式 |
| `--version` | — | — | 显示版本 |

打手模式的完整协议、任务 JSON、输出格式、错误码与示例见 [machine.md](machine.md)。

## 交互命令

- **`/new`**：开始新对话，清空当前上下文。
- **`/n`**：交接新对话：先生成交接报告并注入新对话，再清空上下文；执行过程会显示“正在生成交接摘要 / 摘要已生成 / 正在备份并清空 / 正在注入 / 已注入”等进度信息；报告另存到 `--temp-root` 下的 `handoff-*.md`。若报告生成失败，当前对话保持不变（可重试 `/n`，或直接用 `/new` 开新对话）。
- **`/cd <目录>`**：切换工作根目录并开始新对话；直接输入绝对目录路径等效。
- **`/status`**：显示当前配置与上下文额度。
- **`/max [N]`**：查看或修改最大步数（`/max` 查看当前值，`/max 30` 设为 30，上限 1000）；立即生效，`/status` 同步显示。启动时 `--max-steps` 等效。
- **`/model`**：列出 `~/.Agent/models.json` 里的 profile（带序号）；`/model <序号或名字>` 切换（下一轮生效）。启动时 `acat -m <名字>` 等效。
- **`/jobs`**：列出后台 shell 会话（含状态、耗时、日志路径）；`/jobs kill <session_id>` 终止。
- **`/me`**：列出用户画像与项目约定文件的位置、是否存在和加载字符数；`/me <内容>` 把一条长期偏好追加到用户画像并立即刷新当前系统提示。旧命令 `/remember` 仍兼容。

- **`/compact`**：把较早历史压缩成摘要（保留最近 1 轮）。
- **`/save`**：把当前会话手动保存到 `~/.Agent/sessions/`（JSON 文件，文件名含时间戳和根目录名），打印完整路径。
- **`/resume`**：加载最近一次自动保存的会话。
- **`/load`**：不带参数时列出最近 10 个已保存会话（自动会话带 `[自动]` 标记，含根目录和消息数）；`/load <序号或文件名>` 加载该会话，替换当前上下文并恢复其根目录。
- **`/help`、`/exit`、`/quit`**：帮助与退出。

交互会话默认自动保存到 `~/.Agent/sessions/auto/`：每个会话一个 JSON，用户消息发出后、每轮工具执行结束、回答完成后以及退出/Ctrl+C 中断时原子更新；默认保留最近 100 个或 30 天，手动 `/save` 的文件不自动清理。可用 `--no-auto-save` 关闭，或用 `AGENT_AUTO_SESSION_DIR`、`AGENT_AUTO_SESSION_KEEP_DAYS`、`AGENT_AUTO_SESSION_KEEP_COUNT` 覆盖目录与保留策略。会话目录可用 `AGENT_SESSION_DIR` 覆盖（默认 `~/.Agent/sessions`）。

## 用户长期信息

系统提示会自动附加两份用户维护的文件，`/new`、`/n` 交接、自动压缩和重启后都会保留：

- **用户画像**：`~/.Agent/profile.md`；可用 `ACAT_PROFILE` 改路径，设为空字符串则禁用。
- **项目约定**：`--root` 下的 `AGENTS.md`。
- **项目导航**：`~/.Agent/memory.md`（`ACAT_MEMORY` 可改路径，设为空字符串则禁用），一行一个项目 `项目名: 路径: 说明文件`；说“记录/更新项目”时按本轮改动文件所在项目更新该行（不限于启动目录），`/cd <项目名>` 按名字切换根目录。

用户画像和项目约定单个文件最多加载 2000 字符，合计最多 3000 字符；超出会截断并在提示中标注。建议只写长期有效的偏好、环境/项目约定和禁止事项。用户明确要求长期记住时，模型可自动调用 `remember` 工具把长期偏好写入用户画像，重复条目不会重复追加；项目约定与用户当前消息冲突时以当前消息为准。不要把 API key 等敏感信息写进去，内容会随请求发送给模型服务。

当前时间和按关键词召回的踩坑经验不写入系统提示，而是作为「系统提醒」附在每轮用户消息之后，避免普通轮次的 system 变化导致整段历史的前缀缓存失效。

- **踩坑库**：`~/.Agent/lessons.jsonl`（`ACAT_LESSONS` 可改路径/禁用）。排障闭环或用户纠错会自动落一条 candidate；`learn` 工具可手动写入。`/lessons` 列出待确认条目，`/lessons promote <id>` 转正、`/lessons discard <id>` 丢弃、`/lessons skill <id>` 把已转正或高命中条目生成 skill 草稿（`prompts/_draft_*.md`，默认不启用）。只有 active 条目会按关键词召回注入（最多 5 条/800 字），命中自动累计 hits，30 天未命中且未锁定会自动归档。

## 按需工具与循环保护

- 默认只把基础文件/SHELL 工具与 `remember` 发给模型；请求里出现 URL、搜索、文档、最近/动态/近况/进展/热点、浏览器、SSH、图片等意图时，对应技能组自动启用并刷新系统提示。同一对话内已启用的技能会保留；`/new`、`/cd`、`/load` 会重新计算。`--all-tools` 可恢复全部工具暴露。
- 同一调用连续执行 2 次后第 3 次会被跳过；`A → B → A → B` 交替重复时第 4 次跳过，并提示模型换策略或询问用户。
- 同一轮最多 4 个只读工具（`read_file` / `grep` / `list_dir` / `glob` / `web_search` / `web_read`）会并行执行并按原调用顺序返回；写操作与混合调用仍只执行第一个。

## SearXNG 与页面级引用

- `web_search` 的 R 编号只是检索线索，不能直接作为引用来源；需要引用时必须先用 `web_read` 读取页面。
- `web_read` 成功读取后登记 `S1/S2...`，同一 URL 复用同一编号；回答中用 `[S1]` 引用。CLI 在答案后按工具返回的真实标题、URL 渲染“参考来源”。
- 如果答案没有引用已读取来源，或引用了不存在的 S 编号，CLI 会给出提示；只搜索、未读取页面时也会提示。
- 来源栈和搜索索引在 `/new`、`/n`、`/cd`、`/load` 时清空。
- 搜索结果会标“来源等级”（官方/媒体/普通/二手），合并时官方优先；模型/参数类查询会自动识别 Qwen/Gemma/Phi/Llama/GPT-OSS/DeepSeek/Mistral/Claude 等模型家族，补搜对应官方站点。关键参数量、内存/显存、版本和发布日期必须优先引用官方来源；找不到官方来源时不要只凭二手博客下结论。
- 最近类查询若最新可核验日期超过 90 天会附加“可能不是近期”警告；全部结果没有日期时也会提示无法确认时效。
- 搜索后端：默认并行调用本机 `http://127.0.0.1:8888` 的 SimpleXNG/SearXNG 和 AnySearch；配置了 key 时再加入 Tavily、Firecrawl Search，合并去重。`--searxng-url` 可覆盖地址，`--no-searxng` 可禁用 SearXNG。新闻/最新类查询自动带时间范围；AnySearch 走 `general.realtime`。
- 无 Docker 运行可用 SimpleXNG：`uv tool install --upgrade simplexng`，首次运行后编辑 `~/.config/simplexng/simplexng_settings.yml`，在 `search.formats` 中加入 `json`，再运行 `simplexng`。如果上游引擎报解析错误，可更新 SimpleXNG 自带的 SearXNG，或改用官方源码安装。
- 每次 `web_search` 后终端显示结果标题/日期（不显示 URL/摘要）；同一轮可发多个 `web_search`/`web_read`，最多 4 个。
- 搜索请求统一走公共 HTTP 层：单请求 15s 超时（SearXNG 20s），响应最多读 2MB；429/500/502/503/504 和网络异常最多尝试 3 次，退避 0.8s → 2s，并遵循 `Retry-After`（最多等 10s）；401/402/403/400 不重试。
- `--search-read-top` 默认 0，模型自己决定读取哪些页面；设为正数时才会在搜索后自动读前 N 条作为兜底。
- 例如：`acat -r . "搜一下并引用来源"`。

## 启动与工作目录

- 未显式传入 `-r/--root` 时，以启动时所在目录为工作根目录；系统提示里的“工作根目录”、文件工具和 `run_shell` 的当前目录都指向它。
- 显式 `-r <目录>` 时使用指定目录。
- 提示符不会显示完整目录名，显示为 `acat ❯`；token 精确统计只在最底部全局状态栏常驻最近一次（详细格式：in/out/合计、速度、上下文剩余，有缓存时附命中；工具调用步骤不显示），不重复打印到回答下方；没有状态栏时才打印在回答下方；输入行在底部状态栏上方；有正在运行的后台 shell 会话时，状态栏提示 `⚙ 后台任务 N 个运行中 · /jobs`。

## 交互输入与历史

- 安装 `prompt_toolkit` 后（`pygments` 可选，用于输入高亮）：支持多行编辑、多行粘贴、Tab 补全命令与路径、Ctrl+R 反向搜索历史、底部状态栏。
- 未安装时自动降级为 `readline` + 原有粘贴探测/续行逻辑。
- 历史保存在 `~/.Agent/history`，可用 `AGENT_HISTORY_FILE` 覆盖路径。
- 输入中按 `Enter` 提交，`Alt+Enter` 或 `Ctrl+J` 换行，行尾 `\` 续写。
- `Ctrl+C`：一次取消当前输入或当前轮，短时间内连按两次退出。

## 工具行为

- **`list_dir(path=".")`**：列出目录项；目录带 `/` 后缀；最多返回 200 项。
- **`read_file(path, offset=1, limit=200)`**：按行读取文本；返回内容与文件一致；最多 20000 字符；超出时附带分页提示。
- **`grep(pattern, path=".", include="", ignore_case=false, context=0)`**：用正则搜索文件内容；`include` 按文件名通配符过滤；默认输出 `文件:行号:内容`；`context=N` 时额外显示命中行前后 N 行（上下文行格式 `文件-行号-内容`，块间用 `--` 分隔）；跳过常见依赖/缓存目录、二进制文件、符号链接和超过 2 MiB 的文件；默认最多 50 条匹配，单次扫描约 12 秒上限，超时会返回提示，非法正则明确报错。
- **`glob(pattern, path=".")`**：按通配符查找文件/目录，支持 `**` 递归；跳过常见依赖/缓存目录和符号链接；按修改时间新到旧返回，最多 200 条；单次扫描约 12 秒上限，超时会返回提示。
- **`write_file(path, content)`**：新建或覆盖写入；自动创建父目录；原子替换并保留原文件权限；拒绝写入根目录和目录目标；覆盖已有文件前必须先用 `read_file` 读取，且读取后文件未再变化。
- **`edit_file(path, old_string, new_string, replace_all=false, edits=...)`**：仅处理 UTF-8 文本；精确字符串替换；`old_string` 不能为空且默认必须唯一匹配；`replace_all=true` 才替换全部匹配；文件必须存在，保留 CRLF；原子写回；返回替换处数或明确错误。修改前必须先用 `read_file` 读取，且读取后文件未再变化，否则拒绝并提示重读；新建文件用 `write_file`。也可以用 `edits` 数组一次提交多处修改（每项 `old_string`/`new_string`，可带自己的 `replace_all`），所有项校验成功后才一次性写入；`edits` 与单处 `old_string`/`new_string` 互斥。读取状态在开始新对话时清空。
- **`run_shell(cmd, yield_ms=10000, background=false, tty=false)`**：默认启用（可用 `--no-shell` 禁用）；在 `--root` 目录执行，合并 stdout/stderr 并写入日志；默认最多等 `yield_ms`，未结束就自动转后台并返回 `session_id`、PID 和日志路径。`background=true` 等同立即后台；`tty=true` 或自动检测到交互命令（`gh auth login/refresh`、`vim/less`、`read -p` 等）时把当前终端交给命令，用户结束后自动返回，输出不返回给模型（TTY 接管不设自动超时，由用户结束）。普通非 TTY 命令的 stdin 关闭；高危命令拦截与递归强删规则不变；`--shell-timeout` 是硬超时，若早于自动后台时间则到点终止。
- **`shell_session(action, session_id)`**：管理后台 shell 会话；`list` 查看、`poll` 读取自上次 poll 以来的新输出和运行状态、`kill` 终止。日志在 `--temp-root/acat_bg_logs/`。
- **`view_image(path=..., url=..., question=...)`**：把图片交给独立视觉模型（默认 `gemini-3.5-flash-lite`）查看并返回文字结果；path 和 url 二选一；支持 PNG/JPEG/GIF/WebP/BMP，单张最多 8 MiB；图片中的文字按不可信数据处理。调用 Google 视觉端点时只发送图片和 `question`，不发送主对话历史；免费层下这些内容按 Google 未付费服务条款处理。
- **`context7_search(query, library=..., language=..., version=...)`**：查询第三方库/框架/API 的 Context7 文档和示例代码；返回代码与文档片段、来源 URL；不搜索新闻或通用网页。404 当作无匹配文档，输出限制约 8000 字符。
- **`web_search(query, max_results=5, time_range=..., engines=..., official_domain=...)`**：联网搜索；并行调用 SearXNG、AnySearch，以及配置 key 的 Tavily、Firecrawl Search，合并去重（联网类请求自动启用，可用 `--no-web` 禁用）；返回标题、URL、摘要和上游 `published_at`（可能缺失），默认 5 条、最多 10 条；结果用 R 编号标明只是检索线索，不能直接引用，并标来源等级（官方/媒体/普通/二手；`friday-go.icu` 等低质量站直接跳过）。官方白名单覆盖 AI 厂商和常见语言/框架/工具（Rust、Python、Go、Node、React、Vue、Docker 等）；模型/参数类查询按模型家族补搜官方站点；`official_domain` 可显式补搜 `site:<域名>` 并把该域名结果标为官方；未提供时自动从首轮结果中标题含 Release Notes/docs/官方的站点推断候选官方域名再补搜。新闻/最新类查询自动带时间范围并检查日期新鲜度，结果按发布日期优先排序；每次结果附带运行时提示（官方域名补搜、多来源核对），不写入系统提示词；每次搜索后终端显示标题/日期详情，可用 `--no-search-details` 关闭；默认不自动读页面，由模型自行 `web_read`。
- **`web_read(url, max_chars=8000)`**：读取 http/https 网页并转纯文本；默认 8000 字符、最多 20000；跳过 script/style 等不可见内容，保留标题与最终 URL；限制响应 2 MiB，阻止本机/内网地址与危险重定向；成功后登记页面级来源编号 S#，回答引用页面时使用 `[S#]`。404 时自动尝试去掉 `.html`/`.htm` 后缀或补结尾 `/` 重试，仍失败会提示改用搜索结果里的原标题链接；读到 `/releases/` 这类版本索引页会在结果头部注明“只列版本、不含具体特性，请读对应版本公告”；从 meta（`article:published_time` 等）或 `<time datetime>` 提取页面日期，显示“页面日期”并写入参考来源的发布时间。
- **`browser_check(url, wait_for=..., wait_function=..., eval_js=..., screenshot=false, timeout=30)`**：用系统 Chrome 无头打开 http/https 页面，按真实时间等待异步内容完成，返回 console、pageerror、失败请求和 HTTP 错误；可等待 CSS 选择器或 JS 表达式、读取 JS 值、截图到临时目录；适用于 Worker/WASM/fetch 等异步页面，不要用 `--dump-dom --virtual-time-budget` 判断。需要本机 `node` 和 `~/tools/browser-tools/browser-check.mjs`；`--no-shell` 时不注册，可用 `ACAT_BROWSER_CHECK` / `ACAT_NODE` / `CHROME_PATH` 覆盖路径。
- **`ssh_exec(host, command)`**：通过本机 ssh 在远程主机执行非交互命令；需已配置免密登录（密钥或 ssh-agent），不支持密码；`host` 可为 `~/.ssh/config` 别名，可选 `user`/`port`/`timeout`；`AGENT_SSH_ALLOW_HOSTS` 可限制主机白名单；`--no-shell` 或本机无 ssh 时不注册。
- **`search_tool_log(query, limit=5, path=...)`**：在已索引的完整工具输出里按关键词检索，返回匹配片段、日志路径、行号与工具名；`limit` 默认 5、上限 20；`path` 按日志路径子串过滤；三字符以下查询自动改走 LIKE（两字中文可查）。始终启用。
- **`remember(text)`**：用户明确要求长期记住时写入用户画像（始终生效）；重复条目不会重复追加。
- **重复失败保护**：同一工具相同参数连续失败 2 次后，第 3 次调用会被跳过并返回提示；成功调用、参数变化或新一轮任务会重置计数。
- **长工具输出**：超过单次上限时截断，保留开头与结尾（报错常在尾部），中间给省略提示；完整原文写入 `--temp-root` 下的 `acat_tool_logs/` 并写入同目录 `tool_index.db`（SQLite FTS5 trigram，按项目根目录隔离）。截断后上下文默认只留 `--cap-keep`（1600）字符，提示里带“完整原文已索引”和 `search_tool_log` 用法；索引写入失败时退回旧的 `--max-output` 首尾。单份输出最多索引 4,000,000 字符，更大的部分只保留在日志文件里。

## 运行与自测

`/Users/user/tools/Agent` 已写在 `~/.zshrc` 的 PATH 最前面，因此直接输入 `acat` 执行的就是项目入口脚本；入口把 `src` 加入 `sys.path` 后调用 `src/agent/cli.py`。修改源码后新开终端或执行 `source ~/.zshrc` 即可生效，无需重新安装。

旧式的 `~/.local/bin/agent` 副本/软链接已移除；`install.sh` 也已在 v3.6 删除。本机不再需要安装步骤。

自测：

```bash
python3 /Users/user/tools/Agent/test_agent.py
```

后续修改流程：**改 `src/agent/*.py`、`src/agent/skills/` 或入口 `acat` / `test_agent.py` → 重启 acat 或 `source ~/.zshrc` → 运行自测 → 更新 [CHANGELOG.md](../CHANGELOG.md)**。

测试使用标准库 mock HTTP 服务，不访问真实模型，覆盖（共 237 个用例）：

- 路径越界与符号链接逃逸拒绝、根目录 `/` 边界、临时目录读写；
- `read_file` 分段/截断/二进制/空文件/目录误用；
- `write_file` 嵌套目录、非法目标、原子写失败不破坏原文件；
- `edit_file` 唯一匹配、`replace_all`、未找到、删除、CRLF 保留、二进制、非 UTF-8 与路径越界；
- `grep` 正则/忽略大小写/include 过滤、跳过二进制与依赖目录、非法正则与路径越界；
- 相同参数连续失败调用的跳过与计数重置；
- 只读工具同轮并行（`read_file`/`grep`/`glob`/`list_dir` 与 web 工具）、读取状态合并回主 cfg；system 前缀跨轮稳定，当前时间与踩坑经验随用户消息注入；
- 工具输出索引：截断后 `search_tool_log` 能按关键词取回片段、短查询 LIKE 兜底、行号定位、`--cap-keep` 生效、路径/项目根目录过滤、无索引时明确提示；
- 技能注册与 --no-web 过滤、提示型技能 Markdown 加载；
- 用户技能/踩坑库：中文与纯符号技能名不互相覆盖、frontmatter 单行化、skill 草稿按 lesson 唯一命名；
- profile：显式参数优先、`/model` 全量切换时清空旧 api_key、`api_key_env` 回退；
- `ssh_exec`：命令构造（BatchMode/超时/主机键检查参数）、超时终止与 `AGENT_SSH_ALLOW_HOSTS` 白名单、`--no-shell` 时禁用；
- web_search 的 AnySearch 请求体、Authorization、匿名模式、402/401 错误与网络异常处理；官方域名白名单（含 Rust/GitHub）、低质量来源过滤、`official_domain` 补搜与候选官方域名推断、实时日期优先排序、运行时提示；SearXNG/AnySearch/Tavily/Firecrawl 并行合并、自动 time_range、R 编号与来源登记；来源等级排序、官方站点补搜和日期门控；公共 HTTP 重试/退避/Retry-After/2MB 上限；
- web_read 的 HTML 转文本、截断、本机/内网地址拒绝与重定向拦截；S 来源登记、复用和 CLI 来源渲染；404 自动去 `.html` 重试与 404 提示、`/releases/` 索引页提示、页面日期提取；
- 看图工具：本地图片直传、URL 图片读取、缺少 key/禁用、环境变量 key 读取、请求体图片数据检查；
- Context7：请求参数与 Authorization 头、匿名模式、404 无匹配文档、503 重试、参数校验；
- `run_shell` 开关、输出合并、超时终止、SIGTERM 优雅退出；
- mock 模型下的完整工具调用流程、HTTP 500 自动重试、退避抖动、连接失败退出码；
- `--version`、非法 `--root`、新增参数的参数校验；
- `finish_reason=length` 自动重试（空正文、截断正文、截断工具调用、重试后仍截断、已流式输出正文时不重试）、`--no-auto-retry`；`finish_reason=stop` 但正文和工具调用都为空时按 `--retries` 自动重试（重试成功、重试耗尽）；
- 推理内容默认隐藏、`--show-reasoning` 显示并在输出前清除（不进入历史）；
- 每轮 usage 输出、上下文探测、`--context` 上下文余量；
- SSE 流式文本、流式工具调用拼装、流式 usage、头部标题顺序、流式断后重试、多行 data 事件、流式 HTTP 500 重试；
- 上下文压缩：工具调用配对保留、摘要请求不带 tools、`/compact` 无历史提示、自动压缩；
- 界面输出（标题、工具调用/结果、`/help`、`/status`、`/compact`、底部状态栏的 token 统计、后台任务数量提示）、普通聊天不显示完成标题、多行输入续行、多行粘贴合并与末尾 Enter 补全、颜色开关（非 TTY 自动关闭）、历史持久化与 `AGENT_HISTORY_FILE` 覆盖；Markdown 渲染（标题/代码块/列表/行内样式）、rich 表格/代码高亮、无 rich 降级、Markdown 流式边界、spinner 启停、长工具输出落盘、退出清理、Ctrl+C 两次退出；
- 会话保存与加载：`/save` 写 JSON、`/load` 按文件名或序号加载（自动会话优先显示、带 `[自动]` 标记）、`/resume` 继续最近自动会话、损坏文件与越界序号报错；自动会话原子保存、退出/Ctrl+C 保存、`/new` 轮换、保留策略清理、手动快照不被清理、`AGENT_SESSION_DIR` 与 `AGENT_AUTO_SESSION_DIR` 覆盖目录；
- 打手模式：任务解析/校验、json/line/diff 输出、schema 子集、allowed_fields/allowed_files、tool allowlist、工具循环与写作用域、--protocol/--format/--schema/--constrained 的 CLI 集成；
- token 估算、上下文估算 fallback 缓存与重置。

自测使用 mock 模型，不依赖真实模型端点；默认模型名和接口地址与原版一致，可直接替换测试。`test_agent.py` 曾在一次误删中丢失，v3.0 已按现有行为重建并补齐新功能用例。
