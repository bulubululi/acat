# CHANGELOG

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

