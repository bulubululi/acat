"""长期记忆文件：~/.Agent/memory.md 项目导航 + lessons.jsonl 踩坑库 + skills 技能库。"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import time

from .fscache import read_text

_STOP = {
    "the", "and", "for", "with", "this", "that", "you", "are", "can", "how",
    "what", "please", "need", "have", "has", "was", "were", "will", "would",
    "should", "could", "about", "there", "then", "than", "when", "where",
    "which", "who", "why", "from", "into", "your", "our", "not", "but", "all",
    "any", "use", "using",
    "一个", "一下", "这个", "那个", "我们", "你们", "什么", "怎么", "如何",
    "可以", "需要", "请你", "帮我", "现在", "然后", "如果", "因为", "所以",
    "但是", "还是", "就是", "不是", "没有", "以及", "或者", "应该", "是否",
    "进行", "使用", "问题", "功能", "这些", "那些", "这里", "那里", "有没",
    "能否", "麻烦", "谢谢", "请帮", "我想", "我要", "想要", "你能", "不能",
    "的话", "一些", "并且", "而且", "关于",
}


def memory_path() -> str:
    """项目导航文件；ACAT_MEMORY 可改路径，设为空字符串则禁用。"""
    if "ACAT_MEMORY" in os.environ:
        value = os.environ.get("ACAT_MEMORY", "").strip()
        return os.path.expanduser(value) if value else ""
    return os.path.expanduser("~/.Agent/memory.md")


def entries():
    """按条目读取 memory.md（项目导航）；支持每行一条，也支持 `- ` 列表和缩进续行。"""
    path = memory_path()
    if not path:
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return []
    result = []
    current = None
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            if current:
                result.append(current)
                current = None
            continue
        if line.startswith("- "):
            if current:
                result.append(current)
            current = line[2:].strip()
        elif raw[:1] in (" ", "\t") and current is not None:
            current += " " + line.strip()
        else:
            if current:
                result.append(current)
            current = line.strip()
    if current:
        result.append(current)
    return [item for item in result if item.strip()]


def _tokens(text: str):
    lowered = (text or "").lower()
    tokens = set()
    for word in re.findall(r"[a-z][a-z0-9_.+-]{1,}", lowered):
        if word not in _STOP:
            tokens.add(word)
    for run in re.findall(r"[\u4e00-\u9fff]+", lowered):
        if len(run) == 1:
            tokens.add(run)
        else:
            for index in range(len(run) - 1):
                pair = run[index:index + 2]
                if pair not in _STOP:
                    tokens.add(pair)
    return tokens


# ---------------------------------------------------------------------------
# 踩坑库 lessons.jsonl
# ---------------------------------------------------------------------------

LESSONS_FILE = "lessons.jsonl"
MAX_LESSON_CHARS = 200
MAX_LESSONS_INJECTED = 5
MAX_LESSON_TOTAL_CHARS = 800
# 简单敏感信息过滤：API key / token / 密码形态的字符串不入库。
_SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd)\s*[:=]\s*\S+"),
    re.compile(r"\b(sk|pk|ghp|gho|ghu|ghs|ghr|xox[baprs]|AIza)[-_][A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),  # 长 base64 形态
]


def lessons_path() -> str:
    """踩坑库文件路径；ACAT_LESSONS 可改路径，设为空字符串则禁用。"""
    if "ACAT_LESSONS" in os.environ:
        value = os.environ.get("ACAT_LESSONS", "").strip()
        return os.path.expanduser(value) if value else ""
    return os.path.expanduser(os.path.join("~/.Agent", LESSONS_FILE))


def contains_secret(text: str) -> bool:
    return any(p.search(text) for p in _SECRET_PATTERNS)


def _lesson_key(rule: str) -> str:
    """去重键：规则前 40 字符的小写归一化，防止同类报错刷屏。"""
    return re.sub(r"\s+", " ", (rule or "").lower())[:40]


def load_lessons():
    path = lessons_path()
    if not path:
        return []
    result = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and item.get("rule"):
                    result.append(item)
    except OSError:
        return []
    return result


def append_lesson(rule: str, scope: str = "", trigger=None,
                  status: str = "active", source: str = "manual",
                  pinned: bool = False) -> str:
    """写入一条踩坑 lesson；返回状态字符串。去重、敏感词过滤在此完成。
    status: active=可被召回；candidate=待人工确认，不注入系统提示。
    source: manual=learn 工具写入；auto=纠错/排障自动落盘。
    pinned: 手动锁定，衰减删除时跳过。"""
    path = lessons_path()
    if not path:
        raise ValueError("踩坑库已禁用（ACAT_LESSONS 为空）")
    rule = (rule or "").strip()
    if not rule:
        raise ValueError("内容为空")
    if len(rule) > MAX_LESSON_CHARS:
        rule = rule[:MAX_LESSON_CHARS].rstrip() + "…"
    if contains_secret(rule):
        return "skipped_secret"
    key = _lesson_key(rule)
    lessons = load_lessons()
    for item in lessons:
        if _lesson_key(item.get("rule", "")) == key:
            return "duplicate"
    def _lesson_num(item):
        try:
            return int(str(item.get("id", "")).rsplit("_", 1)[-1])
        except ValueError:
            return 0
    max_id = max((_lesson_num(i) for i in lessons), default=0)
    entry = {
        "id": f"l_{max_id + 1:03d}",
        "scope": scope or "",
        "type": "pitfall",
        "rule": rule,
        "trigger": trigger or [],
        "hits": 0,
        "status": status if status in ("active", "candidate") else "active",
        "source": source if source in ("manual", "auto") else "manual",
        "pinned": bool(pinned),
        "updated_at": time.strftime("%Y-%m-%d"),
    }
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return "written"


def recall_lessons(cfg, query: str, limit: int = MAX_LESSONS_INJECTED) -> str:
    """按 scope 过滤（当前 root 优先，global 兜底）后走关键词打分，
    返回注入文本；无结果返回空串。预算：limit 条 / MAX_LESSON_TOTAL_CHARS 字。"""
    lessons = [item for item in load_lessons()
               if item.get("status", "active") == "active"]
    if not lessons:
        return ""
    root = getattr(cfg, "root", "") or ""
    scoped = []
    for item in lessons:
        scope = (item.get("scope") or "").strip()
        if not scope or scope == "global":
            scoped.append((0, item))  # global 兜底，优先级低
        elif root and (scope in root or root in scope):
            scoped.append((2, item))  # 当前 repo 命中
        else:
            scoped.append((1, item))  # 其他 scope，次优先
    query_tokens = _tokens(query)
    scored = []
    for priority, item in scoped:
        entry_tokens = _tokens(item.get("rule", ""))
        score = len(query_tokens & entry_tokens)
        if score >= 1:
            scored.append((priority + score, item))
    if not scored:
        return ""
    scored.sort(key=lambda pair: (-pair[0],))
    parts = ["# 相关踩坑经验（按需召回）",
             "以下为历史纠错/环境坑经验，仅作参考；与当前指令冲突时以当前指令为准。"]
    used = 0
    hit_ids = []
    for _score, item in scored[:limit]:
        if used >= MAX_LESSON_TOTAL_CHARS:
            break
        text = item["rule"]
        if len(text) > MAX_LESSON_CHARS:
            text = text[:MAX_LESSON_CHARS].rstrip() + "…"
        remaining = MAX_LESSON_TOTAL_CHARS - used
        if len(text) > remaining:
            text = text[:remaining] + "…"
        parts.append("- " + text)
        used += len(text)
        hit_ids.append(item.get("id"))
    if hit_ids:
        touch_lessons(hit_ids)
    return "\n".join(parts)


LESSON_DECAY_DAYS = 30

# ---------------------------------------------------------------------------
# 项目级教训：写在项目 AGENTS.md 的「## 历史教训」节，不进 lessons.jsonl
# ---------------------------------------------------------------------------

PROJECT_LESSONS_HEADER = "## 历史教训"


def find_project_root(path: str) -> str | None:
    """从 path 向上找最近的 .git 目录；找不到返回 None。"""
    if not path:
        return None
    full = os.path.realpath(os.path.expanduser(path))
    parent = os.path.dirname(full) if os.path.isfile(full) else full
    while True:
        if os.path.exists(os.path.join(parent, ".git")):
            return parent
        up = os.path.dirname(parent)
        if up == parent:
            return None
        parent = up


def append_project_lesson(root: str, rule: str) -> bool:
    """把一条教训追加到 <root>/AGENTS.md 的「## 历史教训」节。返回是否成功。"""
    if not root:
        return False
    path = os.path.join(root, "AGENTS.md")
    stamp = time.strftime("%Y-%m-%d")
    line = f"- {stamp}: {rule.strip()}"
    try:
        text = ""
        if os.path.exists(path):
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        lines = text.splitlines()
        # 已有该节：追加到节末尾（下一个 ## 标题或文件尾之前）
        if PROJECT_LESSONS_HEADER in lines:
            idx = lines.index(PROJECT_LESSONS_HEADER)
            end = len(lines)
            for i in range(idx + 1, len(lines)):
                if lines[i].startswith("## "):
                    end = i
                    break
            # 跳过节内空行，插在最后一个非空行后
            insert = end
            while insert > idx + 1 and not lines[insert - 1].strip():
                insert -= 1
            lines.insert(insert, line)
        else:
            if lines and lines[-1].strip():
                lines.append("")
            lines.extend([PROJECT_LESSONS_HEADER, "", line, ""])
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def read_project_lessons(root: str) -> str:
    """读取项目 AGENTS.md「## 历史教训」节文本；无则返回空串。"""
    if not root:
        return ""
    path = os.path.join(root, "AGENTS.md")
    text = read_text(path)
    if text is None:
        return ""
    lines = text.splitlines()
    if PROJECT_LESSONS_HEADER not in lines:
        return ""
    idx = lines.index(PROJECT_LESSONS_HEADER)
    out = []
    for line in lines[idx + 1:]:
        if line.startswith("## "):
            break
        if line.strip():
            out.append(line)
    if not out:
        return ""
    return "# 项目历史教训（AGENTS.md）\n" + "\n".join(out)


def list_lessons(status: str = "candidate"):
    """按状态列出 lessons。"""
    return [item for item in load_lessons()
            if item.get("status", "active") == status]


# 命中计数先攒在内存里：每轮对话都全量重写 lessons.jsonl 太浪费，
# 等真正要写盘（改条目时）或进程退出时再一并落盘。
_PENDING_HITS: dict[str, dict[str, int]] = {}


def _apply_pending_hits(items, path: str) -> None:
    """把攒下的命中次数合并进 items（原地修改）。"""
    pending = _PENDING_HITS.pop(path, None)
    if not pending:
        return
    for item in items:
        count = pending.pop(item.get("id"), 0)
        if count:
            item["hits"] = item.get("hits", 0) + count
            item["updated_at"] = time.strftime("%Y-%m-%d")


def _rewrite_lessons(items):
    """原子写: 先写临时文件再 rename, 防止异常退出写坏 jsonl。"""
    path = lessons_path()
    if not path:
        return
    _apply_pending_hits(items, path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(item, ensure_ascii=False) + "\n" for item in items)
    os.replace(tmp, path)


def flush_pending_hits() -> None:
    """把攒下的命中计数写入 lessons.jsonl（进程退出时自动调用）。"""
    path = lessons_path()
    if not path or path not in _PENDING_HITS:
        return
    try:
        items = load_lessons()
        if items:
            _rewrite_lessons(items)
    except OSError:
        pass


atexit.register(flush_pending_hits)


def touch_lessons(ids):
    """命中注入的条目累加 hits 计数；写盘延后到 flush_pending_hits。"""
    path = lessons_path()
    if not path or not ids:
        return
    pending = _PENDING_HITS.setdefault(path, {})
    for lesson_id in ids:
        if not lesson_id:
            continue
        pending[lesson_id] = pending.get(lesson_id, 0) + 1


def promote_lesson(lesson_id: str) -> str:
    """candidate 转正为 active；提炼噪声、去重、密钥检查。"""
    items = load_lessons()
    target = None
    for item in items:
        if item.get("id") == lesson_id:
            target = item
            break
    if target is None:
        return "not_found"
    if target.get("status") == "active":
        return "already_active"
    rule = target.get("rule", "")
    # 提炼：去掉"用户纠错（…）:"前缀，压缩到 80 字内
    rule = re.sub(r"^用户纠错（[^）]*）:\s*", "", rule)
    if len(rule) > 80:
        rule = rule[:80].rstrip() + "…"
    if contains_secret(rule):
        return "skipped_secret"
    key = _lesson_key(rule)
    for item in items:
        if item is not target and item.get("status") == "active" \
                and _lesson_key(item.get("rule", "")) == key:
            target["status"] = "duplicate"
            target["updated_at"] = time.strftime("%Y-%m-%d")
            _rewrite_lessons(items)
            return "duplicate"
    target["rule"] = rule
    target["status"] = "active"
    target["updated_at"] = time.strftime("%Y-%m-%d")
    _rewrite_lessons(items)
    return "promoted"


def discard_lesson(lesson_id: str) -> str:
    """直接删除一条 lesson。"""
    items = load_lessons()
    kept = [item for item in items if item.get("id") != lesson_id]
    if len(kept) == len(items):
        return "not_found"
    _rewrite_lessons(kept)
    return "deleted"


def decay_lessons(days: int = LESSON_DECAY_DAYS) -> int:
    """删除超过 days 天未命中且非 pinned 的条目，返回删除数。"""
    items = load_lessons()
    today = time.time()
    kept = []
    count = 0
    for item in items:
        if item.get("status") == "active" and not item.get("pinned"):
            try:
                updated = time.mktime(time.strptime(
                    item.get("updated_at", ""), "%Y-%m-%d"))
            except ValueError:
                kept.append(item)
                continue
            if today - updated > days * 86400:
                count += 1
                continue
        kept.append(item)
    if count:
        _rewrite_lessons(kept)
    return count


def _draft_prompts_dir() -> str:
    """skill 草稿目录（测试可替换）。"""
    return os.path.join(os.path.dirname(__file__), "skills", "prompts")


def make_skill_draft(lesson_id: str) -> str:
    """把一条 lesson 生成 skill 草稿（prompts/_draft_*.md，默认不启用）。
    要求: 已转正（active）或命中 >= 3 次。"""
    items = load_lessons()
    target = None
    for item in items:
        if item.get("id") == lesson_id:
            target = item
            break
    if target is None:
        return "not_found"
    if target.get("status") != "active" and target.get("hits", 0) < 3:
        return "not_ready"
    rule = target.get("rule", "").strip()
    if not rule:
        return "empty_rule"
    # 文件名带 lesson id：中文规则不再全部落到同一个 draft，重复生成也可识别。
    lesson_slug = _slugify(str(lesson_id))
    name = _slugify(rule)[:30].rstrip("-")
    path = os.path.join(_draft_prompts_dir(),
                        f"_draft_{lesson_slug}_{name}.md")
    if os.path.exists(path):
        return "exists"
    triggers = "、".join(target.get("trigger") or []) or "（无）"
    content = (
        f"<!-- draft: 由 lesson {lesson_id} 生成，未启用；"
        f"确认有效后去掉文件名前缀 _ 即可生效 -->\n"
        f"# 草稿规则: {rule}\n\n"
        f"- 来源: lessons.jsonl（hits={target.get('hits', 0)}，"
        f"updated_at={target.get('updated_at', '?')}）\n"
        f"- 触发关键词: {triggers}\n"
    )
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


# ---------------------------------------------------------------------------
# 用户技能库 ~/.Agent/skills/*.md
# ---------------------------------------------------------------------------

SKILLS_DIR = "skills"
MAX_SKILL_CHARS = 2000
MAX_SKILLS_INJECTED = 2
MAX_SKILL_TOTAL_CHARS = 1200


def skills_dir() -> str:
    """用户技能目录；ACAT_SKILLS 可改路径，设为空字符串则禁用。"""
    if "ACAT_SKILLS" in os.environ:
        value = os.environ.get("ACAT_SKILLS", "").strip()
        return os.path.expanduser(value) if value else ""
    return os.path.expanduser(os.path.join("~/.Agent", SKILLS_DIR))


def _clean_line(value, limit=None) -> str:
    """压平成单行并去首尾空白，避免 frontmatter/名称里混入换行。"""
    text = " ".join(str(value or "").split())
    if limit is not None:
        text = text[:limit].rstrip()
    return text


def _slugify(name: str) -> str:
    """文件名 slug：保留 Unicode 字母数字；无可用字符时用稳定 hash 区分。"""
    raw = _clean_line(name).lower()
    slug = re.sub(r"[^\w]+", "-", raw).replace("_", "-")
    slug = re.sub(r"-+", "-", slug).strip("-")[:40].strip("-")
    if slug:
        return slug
    digest = hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:8]
    return f"skill-{digest}"


def _parse_skill(path: str):
    """解析技能文件：返回 (meta, body)；meta 来自文件头部 YAML 风格块。"""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None, ""
    meta = {"name": os.path.basename(path)[:-3], "trigger": [],
            "enabled": True}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            head = text[3:end].strip()
            body = text[end + 4:].lstrip("\n")
            for line in head.splitlines():
                if ":" not in line:
                    continue
                key, _, value = line.partition(":")
                key = key.strip().lower()
                value = value.strip()
                if key == "name" and value:
                    meta["name"] = value
                elif key == "trigger" and value:
                    meta["trigger"] = [v.strip() for v in
                                       re.split(r"[,，、]", value) if v.strip()]
                elif key == "enabled":
                    meta["enabled"] = value.lower() not in ("false", "0", "no")
            return meta, body
    return meta, text


def list_skills():
    """列出所有技能文件：[(path, meta, body)]。"""
    directory = skills_dir()
    if not directory:
        return []
    result = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    for name in names:
        if not name.endswith(".md") or name.startswith((".", "_")):
            continue
        path = os.path.join(directory, name)
        meta, body = _parse_skill(path)
        if meta and body.strip():
            result.append((path, meta, body))
    return result


def _skill_path_for(directory: str, name: str) -> str:
    """技能文件路径；不同名字落到同一 slug 时不互相覆盖。"""
    slug = _slugify(name)
    path = os.path.join(directory, f"{slug}.md")
    meta, _body = _parse_skill(path)
    if meta is not None and meta.get("name") != name:
        digest = hashlib.sha1(
            name.encode("utf-8", "replace")).hexdigest()[:8]
        path = os.path.join(directory, f"{slug}-{digest}.md")
    return path


def save_skill(name: str, body: str, trigger=None) -> str:
    """写入/覆盖一个技能文件；返回路径。"""
    directory = skills_dir()
    if not directory:
        raise ValueError("技能库已禁用（ACAT_SKILLS 为空）")
    body = (body or "").strip()
    if not body:
        raise ValueError("内容为空")
    if len(body) > MAX_SKILL_CHARS:
        body = body[:MAX_SKILL_CHARS].rstrip() + "…"
    if contains_secret(body):
        raise ValueError("内容含疑似密钥/token，不入库")
    display_name = _clean_line(name, 120) or _clean_line(body[:20], 120) \
        or "skill"
    triggers = []
    for item in trigger or []:
        text = _clean_line(item, 80)
        if text and text not in triggers:
            triggers.append(text)
    triggers_text = "、".join(triggers[:8])
    path = _skill_path_for(directory, display_name)
    head = (f"---\nname: {display_name}\ntrigger: {triggers_text}\n---\n"
            if triggers_text else f"---\nname: {display_name}\n---\n")
    os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(head + body + "\n")
    return path


def delete_skill(name: str) -> bool:
    """按名字（文件名或 frontmatter name）删除技能；返回是否删除。"""
    for path, meta, _body in list_skills():
        if name in (os.path.basename(path)[:-3], meta.get("name", "")):
            os.remove(path)
            return True
    return False


def recall_skills(query: str, limit: int = MAX_SKILLS_INJECTED) -> str:
    """按关键词从启用的技能里召回；无结果返回空串。"""
    query_tokens = _tokens(query)
    if not query_tokens:
        return ""
    scored = []
    for path, meta, body in list_skills():
        if not meta.get("enabled", True):
            continue
        entry_tokens = _tokens(" ".join(meta.get("trigger") or []))
        score = len(query_tokens & entry_tokens) * 3
        if score < 1:
            score = len(query_tokens & _tokens(body[:200]))
        if score >= 1:
            scored.append((score, path, meta, body))
    if not scored:
        return ""
    scored.sort(key=lambda item: (-item[0], item[1]))
    parts = ["# 相关技能（按需召回）",
             "以下为历史沉淀的操作流程，仅作参考；与当前指令冲突时以当前指令为准。"]
    used = 0
    for _score, _path, meta, body in scored[:limit]:
        if used >= MAX_SKILL_TOTAL_CHARS:
            break
        text = f"## {meta.get('name', _path)}\n{body}"
        remaining = MAX_SKILL_TOTAL_CHARS - used
        if len(text) > remaining:
            text = text[:remaining] + "…"
        parts.append(text)
        used += len(text)
    return "\n\n".join(parts)



