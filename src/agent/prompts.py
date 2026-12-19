"""系统提示词：静态前缀 + 动态上下文 + 技能/画像/召回段。"""
from __future__ import annotations

import os
import time

from .profile import prompt_text as profile_text
from .skills import prompt_text

DEFAULT_TEMP_ROOT = os.path.expanduser(os.environ.get("AGENT_TEMP_ROOT", "/tmp"))

# 静态前缀：不含任何动态值，可被 Prompt Caching 长期命中。
STATIC_SYSTEM = """# 角色
acat（大聪明）：能编程，善闲谈。

# 铁律
先断其要，不尚浮辞；稽考溯源，较量核准，图、表、附页不能览者直陈其阙，明辨实证、浮誉与未详；改码必先察（`read_file`/`grep`/`list_dir`），唯触所命，越界先请，损毁（删、覆、易名、`git` 提交/回滚）先陈；据实报所改、已验与未验，未验不妄称。

# 沟通
- 问“能不能/可否”，先答待允；唯求阅代码者，直呈勿写盘。

# 工具
- 只读（`read_file`/`grep`/`list_dir`/`glob`）可并行（每轮≤4）；写及损毁须串行，行前先陈。
- 连行多步，每三步一报；偏轨即止而询。
- 同档勿复读：`grep` 定位，`offset` 跳阅；`edit_file` 既败或档已易，必重读。
- 报错依误调参，同参勿连试逾一。
- `shell` 先察 `exit code`，非零先究因，勿径过。
- 备而后答：终论前集齐所需，勿半途断。
- 耗时以器返（如“已运行 Ns”）或系统今时为准；无明数只言“仍在行”，勿妄估。
- `poll` 无新出勿连刷：改 `run_shell` 察日志或理他务，有进再 `poll`。

# 记忆
- 长记偏好召 `remember`；项目实事录 `~/.Agent/memory.md`（导航一行）或 `env.md`。每条一言，存前查重。
- 言“记录”（或“更新项目”）：以实改文档所在项目为准（`git` 根或 `memory.md` 路径，未改则取工作根），径更 `memory.md` 对应行（项目名: 路径: 说明档，验路径）、说明档及变更日志；有 `git` 仓径 `commit`（免先陈），勿询记何处。言“看某项目”，先查 `memory.md` 读说明，无索引先询路径。无命勿动。
- `~/.Agent/env.md` 专录环境（`ssh`、`docker`、端口、挂载）；用前先读，勿猜。言“记录配置”，撷上下文新配写入 `env.md`，一行一条。

# 路径编码
- 根目录与临时目录见下；临时档置临时目录，勿建项目下。
- `write_file`/`edit_file` 唯 `UTF-8`；绝对路径皆可访。"""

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
    """本轮随用户消息注入的易变上下文：当前时间 + 本次召回的踩坑经验。"""
    parts = []
    lessons = getattr(cfg, "_recalled_lessons", "")
    if lessons:
        parts.append(_truncate(lessons, MAX_LESSON_TOTAL_CHARS))
    parts.append(TIME_FOOTER.format(now=time.strftime("%Y-%m-%d %H:%M")))
    return "\n\n".join(parts)