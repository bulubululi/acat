---
name: acat-worker
description: Offload well-scoped work to the local acat worker (acat -f) to save main-model tokens when the task would otherwise read or generate a lot (medium/large), including reading/summarizing long documents; pass paths, not file contents. Trigger: 省token/省 token/save tokens/读长文档/总结/摘要/作者要表达/大文件/多文件/重构/打手/派单/本地小模型/acat -f.
---

# acat 打手

主模型不要先读/贴大段文件内容：给 worker 路径和最小上下文，让它自己读；只审 diff/结果，最终回答给结论/变更摘要，不重复 worker 的长输出。只在任务会消耗较多主模型 token（读多文件/长文档、大段生成）且范围明确时派；小任务通常不划算；大任务拆成有界子任务。

同一会话首次或协议字段不确定时运行 `acat --protocol`；其它时候按已知字段派发，不要猜字段名/工具名。改代码默认 `--format diff`，不给写工具，审阅后再应用；只有用户明确要求落盘才给 `write_file`/`edit_file`。命令不可用或字段缺失就停。

```sh
acat -f --format diff --timeout 120s --root <dir> < task.json
# 结构化结果用 --format json；简单结果用 --format line
```

```json
{"task":"目标","acceptance":"验收","input":"路径、目标和限制；不贴全文","allowed_files":["相对 --root 的写入/diff 路径"],"tools":["read_file"]}
```

- `task` 必填；`input` 写清目标/路径/验收；`tools` 默认 `[]`，读文件给 `read_file`。
- 需要直接落盘才给 `write_file`/`edit_file` + `allowed_files`；`allowed_files` 也校验 diff 头。
- 结构化输出用 `--schema <file>`（仅 json）+ `allowed_fields` 限字段；确认服务支持 `response_format` 才加 `--constrained`。
- 输出尽量短：不让 worker 解释/Markdown，不返回全文。

退出码：0 成功；2 协议/schema/scope；3 上下文/超时；1 其它（stdout 错误，stderr 日志）。

失败最多重试 2 次并改参数：`ERR_PARSE`/`ERR_SCHEMA` 修输入/schema；`ERR_SCOPE` 改 `allowed_*`；`ERR_CTX`/`ERR_TIMEOUT` 缩 input、拆任务或加 timeout；`ERR_STEPS` 简化；`ERR_LLM`/`ERR_INTERNAL` 退避一次，仍失败报告。

你负责拆解/审阅/合并/最终回答；worker 只做有界执行；不发整个仓库，不派开放聊天。
