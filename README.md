# acat

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MITNC--1.0-blue)](LICENSE)

[中文](#acat) | [English](#english)

acat 是面向本地跑的小模型（llama.cpp/Ollama/vLLM 等 OpenAI 兼容后端）做了优化的 CLI Agent，也可作为大模型打手。

## Token 节省估算

以下是主模型侧的粗估（不是实测账单，也不代表总成本；worker 本地 token 不计入主模型 API 用量）。口径：只比较任务增量，不含两边共有的固定提示、工具；token 为多文件、多轮累计读取量；主模型思考 token 未单独估算；用 worker 含 skill、协议查询、结果审阅和最终回答，假设一次派单成功（重试、逐行复核会降低节省）。

| 任务规模 | 典型节省（估计） | 不用 worker 时，主模型消耗的 token | 用 worker 时，主模型消耗的 token |
|---|---|---|---|
| 中等：单个或少量文件、约 100–300 行、累计读 5k–20k token | 约 5k–15k，约 40%–60% | 8k–25k | 3k–10k |
| 大型：多文件、约 500–1000 行、累计读 30k–100k token | 约 20k–70k，约 40%–65% | 40k–120k | 15k–45k |
| 纯读取/摘要大文档 | 80%–95% | 20k–100k+ | 1k–3k |

节省来自：worker 本地读文件，不把大段内容送进主模型；主模型不重做代码生成。前提是给 worker 文件路径或最小上下文，让它自己读；大任务拆成有界子任务；主模型只审 diff/结果。若主模型必须把全文贴进 `input` 或逐行重做审阅，比例会降到 20%–40%。skill 约 700 tokens、协议查询约 500 tokens，对中大型任务基本可忽略。按费用看，生成类任务通常更划算，因为省下的是输出 token。

**反向情况**：任务太小、worker 失败重试，或按总 token 或总耗时算账时，额外开销可能盖过节省，反而更慢更贵。

## 如何让你的大模型使用

1. 把整个 `skills/acat-worker/` 目录（入口是 `SKILL.md`）放到大模型/Agent 的 skills 目录（安装见 [skills/README.md](skills/README.md)）。
2. 大模型读取 skill 后，会先运行 `acat --protocol`，了解任务格式、可用工具和错误码。
3. 大模型把范围明确的任务按 JSON 交给 `acat -f`；acat 在本地执行，只返回机器协议结果。
4. 大模型负责拆解、审阅、合并和最终回答；具体派单命令、schema 与错误处理见 [skills/acat-worker/SKILL.md](skills/acat-worker/SKILL.md)。

**示例 1（代码任务，Hermes 自动派单，实测）**：

```sh
mkdir -p ~/.hermes/skills/autonomous-ai-agents
cp -R skills/acat-worker ~/.hermes/skills/autonomous-ai-agents/
hermes chat --skills acat-worker
```

用户输入（很短，没有提 acat）：

> 把 `config.py` 的 docstring 翻成中文，省点 token。

Hermes 读取 acat-worker skill 后，判断这是需要读/改整个文件的中等任务，自动执行：

1. 运行 `acat --protocol`。
2. 自己写任务（不是用户给的 JSON）：

```json
{"task":"把 config.py 中所有顶层函数的 docstring 翻译成中文（保留函数签名、代码逻辑、注释之外的任何内容不变；模块 docstring 也译成中文）","input":"文件 config.py（当前目录）。只改 docstring 文本，不改任何代码、不改 test_config.py。输出 unified diff。","acceptance":"diff 只含 docstring 行的改动，config.py 可正常 import，python3 -m unittest 通过。","allowed_files":["config.py"],"tools":["read_file"]}
```

3. 调用：

```sh
acat -f --format diff --timeout 180s --root . < task.json
```

4. 审阅返回的 diff：发现 diff 不完整，改用 `acat -f --format line` + `edit_file` 让 worker 只改 `config.py`；再运行 `python3 -m unittest`：7 项通过。

最终回答只给变更摘要，不重复全文。

注：用户只说一句，Hermes 补全了范围、验收、文件和工具；主模型只派单和审阅，worker 读写整个 `config.py`。小任务按上面的“反向情况”通常不划算。

**示例 2（读长文档，Hermes 自动派单，实测）**：

用户输入（很短，不提 acat）：

> 读 `/tmp/随想.txt`，作者要表达什么？省点 token。

Hermes 读取 acat-worker skill 后，自动：

1. 运行 `acat --protocol`。
2. 自己写任务：

```json
{"task":"总结 /tmp/随想.txt 作者要表达什么","acceptance":"中文不超过200字，给出核心观点和结论，不要markdown","input":"文件 /tmp/随想.txt，请完整阅读后总结","tools":["read_file"]}
```

3. 调用：

```sh
acat -f --format line --timeout 180s --root /tmp < task.json
```

4. worker 在本地读完整文件，只返回约 200 字摘要；主模型没有读 24KB 原文，只拿摘要回答。

摘要：作者以散文诗体随感写孩子、快乐、岁月、金钱、爱情、朋友等人生课题，核心是达观从容：接受岁月流逝，把伤心当修补生命的养分，不怨天尤人、尽心而为，做自己的主角，在亲情/友情/爱情中守住分寸与真诚，最终归于平凡简单、乐命自在。

> 嫌手动配置 skill 麻烦：直接把本仓库（或仓库路径）交给支持读本地文件、执行命令的 AI/Agent，让它自己读 `README.md`、`docs/` 和 `skills/`，先跑 `acat --protocol`，再按说明调用。前提是本地模型可用；本地模型推荐 Qwen 系列。

---

<a id="english"></a>

# acat (English)

[中文](#acat) | English

acat is a CLI Agent optimized for small local models (OpenAI-compatible backends such as llama.cpp, Ollama, and vLLM) and can also act as a worker for larger models.

## Token Savings Estimate

The table below is a rough estimate for the main-model side (not a measured bill, and not total cost; worker-local tokens are not counted as main-model API usage). Scope: only the incremental task cost is compared; fixed system prompts and tool definitions shared by both sides are excluded. Token counts are cumulative reads across multiple files and turns; main-model thinking tokens are not estimated separately. The “with worker” column includes the skill, protocol query, result review, and final answer, and assumes one successful dispatch (retries and line-by-line re-review reduce savings).

| Task size | Typical savings (estimate) | Main-model tokens without worker | Main-model tokens with worker |
|---|---|---|---|
| Medium: one or a few files, ~100–300 lines, cumulative read of 5k–20k tokens | ~5k–15k, ~40%–60% | 8k–25k | 3k–10k |
| Large: multiple files, ~500–1000 lines, cumulative read of 30k–100k tokens | ~20k–70k, ~40%–65% | 40k–120k | 15k–45k |
| Reading/summarizing a large document | 80%–95% | 20k–100k+ | 1k–3k |

Savings come from the worker reading files locally instead of sending large chunks to the main model, and from the main model not redoing code generation. This assumes the worker is given file paths or minimal context and reads the files itself, large tasks are split into bounded subtasks, and the main model only reviews diffs/results. If the main model must paste the full text into `input` or redo the review line by line, savings drop to 20%–40%. The skill is about 700 tokens and the protocol query about 500 tokens, negligible for medium and large tasks. In cost terms, generation tasks are usually more worthwhile because the saved tokens are output tokens.

**Reverse cases**: when the task is too small, the worker fails and retries, or you count total tokens or total time, the extra overhead may outweigh the savings, making it slower and more expensive.

## How to Use It with Your LLM

1. Put the entire `skills/acat-worker/` directory (entry point: `SKILL.md`) into your LLM/Agent's skills directory (installation: [skills/README.md](skills/README.md)).
2. After reading the skill, the LLM first runs `acat --protocol` to learn the task format, available tools, and error codes.
3. The LLM sends a well-scoped task as JSON to `acat -f`; acat executes locally and returns only the machine-protocol result.
4. The LLM handles decomposition, review, merging, and the final answer; for dispatch commands, schema, and error handling, see [skills/acat-worker/SKILL.md](skills/acat-worker/SKILL.md).

**Example 1 (code task, Hermes auto-dispatch, verified)**:

```sh
mkdir -p ~/.hermes/skills/autonomous-ai-agents
cp -R skills/acat-worker ~/.hermes/skills/autonomous-ai-agents/
hermes chat --skills acat-worker
```

User input (very short, does not mention acat):

> Translate the docstrings in `config.py` into Chinese; save tokens.

After reading the acat-worker skill, Hermes recognizes this as a token-heavy whole-file task and automatically:

1. Runs `acat --protocol`.
2. Writes the task itself (the user did not provide this JSON):

```json
{"task":"Translate the docstrings of all top-level functions in config.py into Chinese (keep function signatures and code logic unchanged; translate the module docstring too)","input":"File config.py (current directory); only change docstrings; do not edit test_config.py; output a unified diff","acceptance":"The diff only changes docstring lines; config.py imports normally; python3 -m unittest passes","allowed_files":["config.py"],"tools":["read_file"]}
```

3. Calls:

```sh
acat -f --format diff --timeout 180s --root . < task.json
```

4. Reviews the returned diff: finds it incomplete, then switches to `acat -f --format line` + `edit_file` so the worker edits only `config.py`; then runs `python3 -m unittest`: all 7 tests pass.

Final answer gives only the change summary and does not repeat the full output.

Note: the user said one sentence; Hermes filled in the scope, acceptance criteria, files, and tools. The main model only dispatches and reviews; the worker reads and writes the whole `config.py`. Tiny tasks usually do not pay off (see “Reverse cases” above).

**Example 2 (long-document reading, Hermes auto-dispatch, verified)**:

User input (very short, does not mention acat):

> Read `/tmp/随想.txt` and explain what the author is trying to say; save tokens.

After reading the acat-worker skill, Hermes automatically:

1. Runs `acat --protocol`.
2. Writes its own task:

```json
{"task":"Summarize /tmp/随想.txt and explain what the author is trying to say","acceptance":"Chinese, at most 200 characters, core ideas and conclusion, no Markdown","input":"Read /tmp/随想.txt in full and summarize","tools":["read_file"]}
```

3. Calls:

```sh
acat -f --format line --timeout 180s --root /tmp < task.json
```

4. The worker reads the full file locally and returns only a ~200-character summary; the main model does not read the 24KB original and answers from the summary.

Summary: The essays reflect on children, happiness, time, money, love, friendship, and other life subjects. The core message is equanimity: accept the passing of time, turn grief into nourishment for life, do not blame the world, do your best, be the protagonist of your own life, keep sincerity and boundaries in family, friendship, and love, and finally return to simplicity and living at peace with fate.

> If manually setting up the skill is a hassle: give this repository (or its path) directly to an AI/Agent that can read local files and execute commands, and let it read `README.md`, `docs/`, and `skills/`, run `acat --protocol`, and then follow the instructions. A local model must be available; Qwen models are recommended for local use.

