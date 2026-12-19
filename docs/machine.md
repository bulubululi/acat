# acat 打手模式协议

面向大模型/脚本的机器接口：通过 stdin 喂结构化任务，stdout 只输出机器协议结果，日志走 stderr。协议版本固定，具体版本以 `acat --protocol` 输出为准。

## 1. CLI

```sh
acat -f [--format <json|line|diff>] [--schema <PATH>] [--constrained] [TASK]
acat --protocol
```

- `-f, --machine`：打手模式。一次性运行，不进交互模式，不保存会话。
- `--protocol`：打印协议信息 JSON 后退出；不需要 `-f`，也不需要模型 profile。
- `--format <json|line|diff>`：输出格式，缺省 `json`；只能和 `-f` 一起用。
- `--schema <PATH>`：JSON Schema 文件路径；只能和 `-f` 一起用，且仅 `--format json` 有效；文件必须是 JSON 对象。
- `--constrained`：用 `response_format` 约束模型输出（需模型服务支持）；只能和 `-f` 一起用，且仅 `--format json` 有效。
  - 有 `--schema` 时传 `{"type":"json_schema","json_schema":{"name":"acat_output","schema":...}}`；
  - 无 schema 时传 `{"type":"json_object"}`。
- `--timeout`：支持 `600` 或 `15s` 两种写法（秒）。
- 已有参数照常生效：`-r/--root`、`-m/--profile`、`--model/--url/--reasoning/--api-key`、`--max-steps`、`--max-tokens`、`--no-web`、`--no-shell`、`--no-vision` 等。模型配置路径通过环境变量 `ACAT_MODELS` 或默认 `~/.Agent/models.json` 指定。

## 2. 任务来源

- 有位置参数 `TASK`：TASK 当普通任务文本，其它字段取默认值。
- 无位置参数：从 stdin 读一个 JSON 任务文档。

### stdin 任务 JSON

```json
{
  "task": "必填，目标",
  "input": "可选，最小上下文切片",
  "allowed_files": ["可选，相对 --root 的允许写入路径"],
  "allowed_fields": ["可选，输出 JSON 顶层对象允许出现的键"],
  "acceptance": "可选，验收标准",
  "tools": ["可选，允许使用的工具名；缺省 []"]
}
```

规则：
- `task` 必填且非空；`protocol` 可选，若提供必须等于 `acat --protocol` 输出的 `protocol` 字段。
- 未知字段报错（ERR_PARSE）。
- `tools` 缺省为空数组 = 不向模型提供任何工具；空工具列表时请求不发送 tools 字段。
- `tools` 含 `write_file` 或 `edit_file` 时，`allowed_files` 必须非空。
- 任务文档不接收 format/schema/max_tokens/timeout，这些用 CLI 参数。

## 3. 输出协议

成功 exit 0，stdout 只有结果（日志只走 stderr）：

| format | 成功输出 | 失败输出 |
|---|---|---|
| json | 紧凑单行 JSON 值（模型最终内容必须是合法 JSON；有 schema 时校验） | `{"ok":false,"error":"ERR_...","message":"..."}` |
| line | `OK\t<转义文本>`（转义 `\\` `\t` `\n` `\r`） | `FAIL\tERR_...\t<转义后的 message>` |
| diff | unified diff 原样输出（必须含 `--- `、`+++ `、`@@ ` 行） | `FAIL\tERR_...\t<转义后的 message>` |

模型输出若被 ``` 代码围栏包住，会自动剥掉。

### 退出码

| 退出码 | 含义 | 错误码 |
|---|---|---|
| 0 | 成功 | — |
| 1 | 其它失败 | ERR_LLM、ERR_STEPS、ERR_INTERNAL |
| 2 | 协议/Schema/范围错误 | ERR_PARSE、ERR_SCHEMA、ERR_SCOPE |
| 3 | 上下文超限或超时 | ERR_CTX、ERR_TIMEOUT |

### 错误码含义

- `ERR_PARSE`：任务 JSON、参数、schema 文件、输出结构解析失败
- `ERR_SCHEMA`：输出不符合 `--schema`
- `ERR_SCOPE`：违反 allowed_files / allowed_fields / task.tools
- `ERR_CTX`：上下文超限
- `ERR_TIMEOUT`：超时
- `ERR_LLM`：模型调用失败
- `ERR_STEPS`：达到最大步数
- `ERR_INTERNAL`：其它内部错误

## 4. 提示词结构

- 系统提示固定（与任务/格式无关，便于 KV Cache 复用）：
  `你是机器执行器：只输出任务要求的格式，不寒暄不解释不用代码块，只调用允许的工具，不编造；失败按约定错误码输出。`
- 用户消息由固定段落组成：`TASK:`、`INPUT:`（可选）、`SCOPE:`（allowed_files/allowed_fields，可选）、`ACCEPT:`（可选）、`OUTPUT: <format>`、格式要求、`SCHEMA: <紧凑 JSON>`（可选）。
- 不注入 profile/memory/skills/lessons/时间提醒；不保留历史，每次都是从空历史开始的一次性运行；不自动压缩；不保存会话或写 CHANGELOG。
- 不读 profile 的 reasoning 设置（除非显式 `--reasoning`）。
- 输出前会去掉模型可能包上的 ``` 代码围栏。

## 5. 工具与作用域

- 工具列表 = 从当前可用的 18 个内置工具按 `task.tools` 过滤；未知工具或被当前开关禁用的工具 → ERR_PARSE。
- `--no-web` 移除 web_search / web_read / context7_search；`--no-shell` 移除 run_shell / shell_session / ssh_exec / browser_check；`--no-vision` 移除 view_image。过滤在 task.tools 选择之前执行。
- `allowed_files` 对 `write_file`/`edit_file` 的目标路径强制校验（把目标解析到 `--root` 内后做路径前缀匹配），越权 → ERR_SCOPE，整次运行失败（退出码 2）。
- diff 格式用 `allowed_files` 校验 `---`/`+++` 头里的路径（去掉 a/ b/ 前缀，`/dev/null` 跳过）；`allowed_files` 为空时 diff 不做路径限制。
- `allowed_fields` 校验 JSON 输出：顶层对象（或顶层数组里的对象）的键必须在 allowed_fields 内，否则 ERR_SCOPE。
- 模型调用未在 `task.tools` 中的工具 → ERR_SCOPE。
- 其它工具（run_shell 等）不做路径范围约束，由调用方决定是否允许。

## 6. Schema 校验子集

支持关键字：`type`（string 或数组）、`required`、`properties`、`items`（单个 schema，不实现元组 items）、`enum`、`const`、`additionalProperties`（bool）。其它关键字（$schema/title/description/default/format 等）忽略。schema 文件必须是 JSON 对象。校验失败 → ERR_SCHEMA，错误信息含路径。

## 7. --protocol

`acat --protocol` 输出单行 JSON 后退出，字段：protocol、acat、implementation、formats、task_schema、tools、tools_note、gates、schema_keywords、errors、exit_codes、output、system_prompt、constrained_output。

- 当前实现：`implementation="acat-py"`，`acat` 字段填当前 acat 版本。
- `gates` 包含 `no_web`、`no_shell`、`no_vision`。

## 8. 非目标（v1）

- 不实现 HTTP/MCP 服务封装（先用 subprocess）。
- 不做 GBNF / sampling-layer 级硬约束（只有可选 response_format）。
- 不保存打手会话，不写 ~/.Agent 中的记忆/会话文件。

## 9. 示例

```sh
# 查看协议
acat --protocol

# 默认 json；stdin 传任务
echo '{"task":"只回复 OK"}' | acat -f --no-web --no-shell

# line
echo '{"task":"只回复 OK"}' | acat -f --format line --no-web --no-shell
# OK	OK

# JSON + schema + 限额
acat -f --format json --schema ./extract.schema.json --max-tokens 512 --timeout 15s < task.json

# 采样层结构化约束
acat -f --constrained --schema ./extract.schema.json < task.json

# diff（allowed_files 校验头部路径）
echo '{"task":"把 x.rs 的 old 改成 new","allowed_files":["x.rs"]}' | acat -f --format diff --no-web
```
