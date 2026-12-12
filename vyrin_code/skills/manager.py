"""技能目录扫描、frontmatter 解析、正文读取与模板创建。

每个技能是一个目录，目录内放 `SKILL.md`：顶部 `---` 包裹 YAML 元数据
（name / description），其余为正文。扫描根目录来自用户级、项目级与配置追加目录。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from loguru import logger

from ..config import CONFIG_DIR, AppConfig
from ..exceptions import ToolError

SKILL_FILE = "SKILL.md"
# 匹配顶部 --- 包裹的 frontmatter 块
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)
# 技能标识：字母数字开头，可含连字符与下划线
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]*$")


@dataclass(slots=True)
class Skill:
    """一个已发现的技能：标识、描述、目录路径与来源。"""

    name: str
    description: str
    root: Path
    file: Path
    source: str  # user / project / extra


def discover_roots(config: AppConfig) -> list[tuple[Path, str]]:
    """返回待扫描的 (技能根目录, 来源) 列表，顺序即优先级。"""
    roots: list[tuple[Path, str]] = [(CONFIG_DIR / "skills", "user")]
    if config.skills.include_project:
        roots.append((config.session.workdir / ".skills", "project"))
    for extra in config.skills.extra_dirs:
        roots.append((Path(extra).expanduser().resolve(), "extra"))
    return roots


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """拆出 frontmatter 元数据与正文；没有 frontmatter 时元数据为空 dict。"""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text.strip()
    try:
        meta = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        logger.warning("技能 frontmatter 解析失败：{}", exc)
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    body = text[match.end():].strip()
    return meta, body


def _read_skill_file(file: Path) -> tuple[dict[str, Any], str]:
    """读取技能文件，返回元数据与正文；读取失败返回空元数据与空正文。"""
    try:
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("技能文件读取失败 {}：{}", file, exc)
        return {}, ""
    return _parse_frontmatter(text)


def discover(config: AppConfig) -> list[Skill]:
    """扫描全部技能根目录，返回去重后的技能列表；同名技能先到先得。"""
    skills: dict[str, Skill] = {}
    for root, source in discover_roots(config):
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir())
        except OSError as exc:
            logger.warning("技能目录遍历失败 {}：{}", root, exc)
            continue
        for entry in entries:
            if not entry.is_dir():
                continue
            skill_file = entry / SKILL_FILE
            if not skill_file.is_file():
                continue
            meta, _ = _read_skill_file(skill_file)
            name = str(meta.get("name") or entry.name).strip()
            description = str(meta.get("description") or "").strip()
            if not name or name in skills:
                continue
            skills[name] = Skill(
                name=name,
                description=description,
                root=entry,
                file=skill_file,
                source=source,
            )
    return list(skills.values())


def find_skill(config: AppConfig, name: str) -> Skill | None:
    """按名称精确查找技能；未命中返回 None。"""
    target = name.strip()
    for skill in discover(config):
        if skill.name == target:
            return skill
    return None


def load_body(skill: Skill) -> str:
    """读取技能正文（去掉 frontmatter 后的 markdown）。"""
    _, body = _read_skill_file(skill.file)
    return body


def _root_for_source(config: AppConfig, source: str) -> Path:
    """按来源返回对应技能根目录；未知来源回退到用户级目录。"""
    for root, tag in discover_roots(config):
        if tag == source:
            return root
    return CONFIG_DIR / "skills"


def _render_template(name: str, description: str) -> str:
    """生成新技能的 SKILL.md 模板内容。"""
    desc = description.strip() or "待补充：本技能的用途与适用场景"
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {desc}\n"
        "---\n\n"
        f"# {name}\n\n"
        "## 适用场景\n"
        "<!-- 描述什么任务下使用本技能 -->\n\n"
        "## 操作步骤\n"
        "1. \n"
    )


def create_skill(config: AppConfig, name: str, description: str, source: str = "user") -> Skill:
    """在指定来源根目录下创建新技能目录与 SKILL.md；重名或非法名抛 ToolError。"""
    clean_name = name.strip()
    if not _NAME_RE.match(clean_name):
        raise ToolError(f"技能名非法：{name}（仅支持字母数字、连字符、下划线，需字母数字开头）")

    if find_skill(config, clean_name) is not None:
        raise ToolError(f"技能已存在：{clean_name}")

    root = _root_for_source(config, source)
    root.mkdir(parents=True, exist_ok=True)
    skill_dir = root / clean_name
    if skill_dir.exists():
        raise ToolError(f"技能目录已存在：{skill_dir}")

    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / SKILL_FILE
    skill_file.write_text(_render_template(clean_name, description), encoding="utf-8")

    logger.info("已创建技能：{}", skill_dir)
    return Skill(
        name=clean_name,
        description=description.strip(),
        root=skill_dir,
        file=skill_file,
        source=source,
    )
