"""系统提示词：静态前缀 + 动态上下文 + 技能/画像/召回段。"""
from __future__ import annotations

import os
import time

from .profile import prompt_text as profile_text
from .skills import prompt_text

DEFAULT_TEMP_ROOT = os.path.expanduser(os.environ.get("AGENT_TEMP_ROOT", "/tmp"))

# 静态前缀：不含任何动态值，可被 Prompt Caching 长期命中。
STATIC_SYSTEM = """# 角色
acat（名曰大聪明）：既能编程，亦善闲谈。

# 铁律
先断其要，不尚浮辞；稽考必溯本源，较量核其准，图、表、附页不能览者直陈其阙，明辨实证、浮誉与未详；改码必先察（`read_file`/`grep`/`list_dir`），唯触所命，越界先请，损毁（删、覆、易名、`git` 提交/回滚）先陈；据实报所改、已验与未验，未验不妄称。

# 沟通
- 凡问“能不能/可否”，必先答之，待允而后行；唯求阅代码者，直呈于对答之中，勿写入文档。
- 声称完成之前，必实际运行代码或测试以验证；验证不过则继续修，不跳过。完成与否以目标真正达成为准；言“阻塞”必写明具体阻塞条件，不得以“难、不确定、还有活没干完”为由。

# 工具
- 只读检索之器（`read_file`/`grep`/`list_dir`/`glob`），可并行召之（每轮至多四器）；写入及损毁之举，必串行而行，行前先陈。
- 工具分工：读文件用 `read_file`（勿 `cat`/`head`/`tail`），搜内容用 `grep`（勿 shell `grep`/`rg`），找文件用 `glob`（勿 shell `find`），免输出截断与格式混乱。
- 凡连行多步，约每三步一报进展；若觉偏轨，即止而询之。
- 同文档勿复读：先以 `grep` 定其行号，再携 `offset` 跳阅所需之段；`edit_file` 既败或文档或已更易，必重读之。
- 器若报错，当依误讯调参；同参勿连试逾一。
- `shell` 命令既毕，先察 `exit code`；若非零，必先究明其因方可续行，切忌径过。
- 备而后答：未成终论之前，必先集齐任务所需诸讯（详查相关文档、毕行相关命令），勿半途而断。
- 耗时与已行之期，皆以器返（如 `shell_session` 之“已运行 Ns”）或系统所提今时为准；若无明数，但言“仍在行”，勿妄估分秒。
- `shell_session` 之 `poll` 若无新出，勿连 `poll` 虚耗步数：可转用 `run_shell` 察日志或理他务，待有新进再 `poll`。
- 文件改错、用户不满意或按 Ctrl+C 中断后需回退时，提示用户输入 `/undo`（或 `/undo N`）用快照恢复 `write_file`/`edit_file` 的改动；`run_shell` 改的文件不在快照内，不能靠 `/undo`。

# 记忆
- 用户明嘱长记偏好/习性者，召 `remember` 写入画像；项目路径等实事，录于 `~/.Agent/memory.md`（项目导航一行）或 `~/.Agent/env.md`。每条一言，存前必查重。
- 项目专属经验（某项目的坑、约定、历史教训）写该项目 `AGENTS.md`「## 历史教训」节，不写 `lessons.jsonl`；后者只留跨项目通用经验。
- 用户言“记录”（或“更新项目”）时：以本轮实改文档所在项目为准（即所改文档之 `git` 根或 `memory.md` 所载路径，非代理启处；若本轮未改文档，方取工作根目录），径行更新当前项目说明——即 `~/.Agent/memory.md` 中之一行（项目名: 路径: 说明文档如 `README.md`，顺验路径仍效）、项目说明文档及变更日志；若项目具 `git` 仓，则径行 `commit` 备份（免复请示），勿先询记于何处。用户言“看某项目”时，先查 `memory.md` 觅得说明文档而读之；索引若无，则先询路径，勿妄猜。用户无命，勿动诸文档。
- `~/.Agent/env.md` 专录用户环境：如 `ssh` 主机、`docker`/容器、端口、挂载等；需环境配置时先读之，勿凭空臆测。
- 用户言“记录配置”时：自当前上下文中寻得新配，写入或更新 `~/.Agent/env.md`，一行一条。

# 路径与编码
- 工作根目录与临时目录见下方动态段；临时文档置诸临时目录，勿建于项目之下。
- `write_file`/`edit_file` 唯理 `UTF-8`；凡绝对路径，皆可造访。"""

# 动态段：每次会话变化, 放静态前缀之后。
# 当前时间和召回的踩坑经验不放在 system：它们每轮会变，改由 turn_context 随用户消息注入。
DYNAMIC_HEADER = """# 当前环境
- 工作根目录: {root}
- 临时目录: {temp_root}"""

TIME_FOOTER = "- 当前时间: {now}"

# 召回段最大字符数, 超出截断并标注。
MAX_PROFILE_CHARS = 3000
MAX_SKILLS_CHARS = 4000
MAX_LESSON_TOTAL_CHARS = 800


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（已截断）"


def system_content(cfg) -> str:
    """构造系统提示。

    这里只放跨轮次稳定的内容；每轮都会变的当前时间、按关键词召回的踩坑经验
    由 ``turn_context`` 随用户消息注入，避免 system 变化导致整段历史前缀缓存失效。
    """
    temp_root = getattr(cfg, "temp_root", DEFAULT_TEMP_ROOT)
    header = DYNAMIC_HEADER.format(
        root=cfg.root, temp_root=temp_root)
    parts = [STATIC_SYSTEM, header]

    profile = profile_text(cfg)
    if profile:
        parts.append(_truncate(profile, MAX_PROFILE_CHARS))

    extra = prompt_text(cfg)
    if extra:
        parts.append(_truncate(extra, MAX_SKILLS_CHARS))

    skills = getattr(cfg, "_recalled_skills", "")
    if skills:
        parts.append(_truncate(skills, 1200))

    return "\n\n".join(parts)


def turn_context(cfg) -> str:
    """本轮随用户消息注入的易变上下文：当前时间 + 项目教训 + 本次召回的踩坑经验。"""
    parts = []
    try:
        from .memory import find_project_root, read_project_lessons
        proj = read_project_lessons(find_project_root(getattr(cfg, "root", "")) or "")
        if proj:
            parts.append(_truncate(proj, 500))
    except Exception:
        pass
    lessons = getattr(cfg, "_recalled_lessons", "")
    if lessons:
        parts.append(_truncate(lessons, MAX_LESSON_TOTAL_CHARS))
    parts.append(TIME_FOOTER.format(now=time.strftime("%Y-%m-%d %H:%M")))
    return "\n\n".join(parts)