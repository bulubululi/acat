# 技能扩展

技能目录在 [`src/agent/skills/`](../src/agent/skills/)。用法与工具列表见 [参数、工具与自测](usage.md)。

## 扩展技能

工具型技能放在 `src/agent/skills/`，文件名不以 `_` 开头，导出：

```python
TOOL = {...}                 # OpenAI function schema
def run(args, cfg) -> str:   # 工具实现；出错时返回以“错误:”开头的字符串
def available(cfg) -> bool:  # 可选，默认可用
PROMPT = "..."               # 可选，可用时追加到系统提示
```

启动时自动发现技能模块，合并进 `tools.TOOLS`；`chat` 会按 `tool_specs(cfg)` 只发送当前可用的工具。提示型技能直接写 Markdown 到 `src/agent/skills/prompts/`，示例见 `_example.md`；`web_search.py`、`web_read.py`、`context7.py`、`vision.py`、`ssh_exec.py` 和 `remember.py` 是工具型技能参考。

注意：技能默认按需启用，`remember`、`search_tool_log` 与基础工具常驻，其余技能由请求关键词触发；详见 [参数与工具](usage.md)。
