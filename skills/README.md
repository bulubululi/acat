# Skills

## acat-worker

给大模型/agent 指挥本地 `acat` 打手模式（`-f`）用的 skill。

- `acat-worker/SKILL.md`：技能正文，含派发规则、错误处理、边界。
- `acat-worker/agents/openai.yaml`：OpenAI/Codex 风格的 skill UI 元数据（可选）。

安装：把整个 `acat-worker/` 目录（入口是 `SKILL.md`；`agents/openai.yaml` 是可选 UI 元数据）放到对应 agent 的 skills 目录；DSH 则随 agent preset / bundle 的 `skills/` 提供并安装到 profile。Claude Code、Codex 等可直接复制目录到各自的 skills 目录。

使用前提：`acat` 在 PATH 中；本机 `acat` 在 `/Users/user/tools/Agent`，已加入 PATH。第一次派发前运行 `acat --protocol` 检查协议字段。协议与用法见 [machine.md](../docs/machine.md)。

项目介绍与 Token 节省估算见 [主页 README](../README.md)；特色介绍与完整使用说明见 [docs/usage.md](../docs/usage.md)。
