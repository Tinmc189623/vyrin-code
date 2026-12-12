"""技能子包：扫描技能目录、解析元数据、读取正文并按模板创建技能。"""

from .manager import (
    Skill,
    create_skill,
    discover,
    discover_roots,
    find_skill,
    load_body,
)

__all__ = [
    "Skill",
    "create_skill",
    "discover",
    "discover_roots",
    "find_skill",
    "load_body",
]
