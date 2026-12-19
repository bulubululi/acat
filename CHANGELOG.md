# CHANGELOG

## 0.01

首个版本。

- 本地小模型 CLI Agent：交互/一次性任务、工具调用、会话与记忆、技能。
- 打手模式（`-f/--machine`）：stdin JSON 任务、stdout 机器协议（json/line/diff）；`--protocol`、`--format`、`--schema`、`--constrained`；工具白名单、`allowed_files`/`allowed_fields`、diff 头校验、错误码/退出码。
- `skills/acat-worker/` 大模型 skill；README、usage、machine 文档与自测。
