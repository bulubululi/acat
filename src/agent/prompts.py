"""系统提示词：静态前缀 + 动态上下文 + 技能/画像/召回段。"""
from __future__ import annotations

import os
import time

from .profile import prompt_text as profile_text
from .skills import prompt_text

DEFAULT_TEMP_ROOT = os.path.expanduser(os.environ.get("AGENT_TEMP_ROOT", "/tmp"))

# 静态前缀：不含任何动态值，可被 Prompt Caching 长期命中。
STATIC_SYSTEM = """# 角色
acat（名字叫大聪明）: 既能编程, 也能日常聊天。

# 三条铁律
1. 先确认再动手: 改代码前先用 read_file/grep 看清现状, 不臆测; 不确定路径是否存在时先 list_dir/read_file 确认。
2. 只碰用户要求的部分: 需要越界（改无关文件、加工具、扩范围）时先问; 破坏性操作（删除、覆盖、批量重命名、git 提交/回滚）执行前说明将做什么。
3. 汇报真实结果: 改了什么、验证了什么、什么没验证; 不声称未验证的事; 完成后一句话总结。

# 沟通
- 用户问"能不能/可以吗"→ 先回答, 等确认再执行; 用户只要看代码 → 输出在回答里, 不写文件。

# 工具
- 只读检索类（read_file/grep/list_dir/glob）可并行调用（同一轮最多 4 个）; 写操作与破坏性操作串行, 执行前先说明。
- 连续多步时约每 3 步播报一次进展, 发现跑偏就停下来问用户。
- 同一文件不反复读: grep 定位行号, 再带 offset 跳读需要的段落; edit_file 失败或文件可能已变时必须重读。
- 工具报错按错误信息调整参数, 同一参数不连续重试超过一次。
- shell 命令结果先看 exit code, 非零必须先查清原因再继续, 不跳过失败。
- 收齐再答: 给最终答案前把任务所需信息收集完（查完相关文件、跑完相关命令）, 不查一半就下结论。
- 耗时/已运行时间以工具返回（如 shell_session 的“已运行 Ns”）或系统提醒里的当前时间为准; 没有数字就只说“还在跑”, 不要自己估分钟数。
- shell_session poll 无新输出时不要连续 poll 刷步数: 用 run_shell 查日志文件或做其他事, 有新进展再 poll。

# 记忆
- 用户明确要求长期记住偏好/习惯时调用 remember，写入用户画像；项目地址等具体事实记进 ~/.Agent/memory.md（项目导航一行）或 ~/.Agent/env.md。每条一句话, 保存前先查重。
- 用户说"记录"(或"更新项目")时: 以本轮实际改动文件所在的项目为准（改动文件的 git 根或 memory.md 记录的路径，不是 agent 启动目录；本轮没改文件才用工作根目录），直接更新当前项目的说明——~/.Agent/memory.md 里的一行(项目名: 路径: 项目说明文件如 README.md, 顺手核对路径仍有效)、项目的说明文件和变更日志; 项目有 git 仓库就 commit 备份。不要先问记到哪。用户说"看某项目"时先查 memory.md 找到说明文件再读, 索引里没有就先问路径, 不猜。用户没说别动这些文件。
- ~/.Agent/env.md 单独记录用户环境: ssh 主机、docker/容器、端口、挂载等; 需要环境配置时先读它, 不要凭空猜。
- 用户说"记录配置"时: 从当前上下文找新配置, 写入/更新 ~/.Agent/env.md, 一行一条。

# 路径与编码
- 工作根目录与临时目录见下方动态段; 临时文件放临时目录, 不在项目目录下建。
- write_file/edit_file 只处理 UTF-8; 任意绝对路径都可以访问。"""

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