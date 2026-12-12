"""技能工具：列出可用技能、读取技能正文、按模板创建新技能。"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from ..skills import Skill, create_skill, discover, find_skill, load_body
from .base import BaseTool, ToolContext

_VALID_SOURCES = ("user", "project", "extra")


def _skill_size(skill: Skill) -> tuple[int, int]:
    """返回技能正文的行数与字节数；读取失败归零，不影响列表输出。"""
    try:
        body = load_body(skill)
        return len(body.splitlines()), len(body.encode("utf-8"))
    except OSError:
        return 0, 0


class ListSkillsTool(BaseTool):
    """列出已扫描到的全部技能：名称、简介、来源、路径与规模。"""

    name: ClassVar[str] = "list_skills"
    description: ClassVar[str] = "列出当前环境可用的技能，返回名称、简介、来源、路径与正文规模；需要具体步骤时再用 read_skill 读取正文。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {},
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        skills = discover(ctx.config)
        if not skills:
            return "当前未发现可用技能。"
        lines = [f"共 {len(skills)} 个技能："]
        for skill in skills:
            line_count, byte_count = _skill_size(skill)
            desc = skill.description or "（无简介）"
            lines.append(
                f"- {skill.name} [{skill.source}]"
                f"（{skill.file}，{line_count} 行 / {byte_count} B）：{desc}"
            )
        return "\n".join(lines)


class ReadSkillArgs(BaseModel):
    """read_skill 入参校验模型。"""

    name: str = Field(description="技能名称，需与 list_skills 列出的名称一致")


class ReadSkillTool(BaseTool):
    """按名称读取技能正文，返回可直接遵循的操作步骤。"""

    name: ClassVar[str] = "read_skill"
    description: ClassVar[str] = "读取指定技能的正文内容（SKILL.md 步骤说明），用于按技能流程完成任务。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "技能名称"},
        },
        "required": ["name"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ReadSkillArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.name.strip():
            raise ToolArgumentError("name 不能为空")

        skill = find_skill(ctx.config, parsed.name)
        if skill is None:
            raise ToolError(f"未找到技能：{parsed.name}")
        if not skill.file.is_file():
            raise ToolError(f"技能文件缺失：{skill.file}")

        body = load_body(skill)
        if not body.strip():
            return f"技能 {skill.name} 正文为空。"

        header = (
            f"📖 技能：{skill.name}\n"
            f"来源：{skill.source}\n"
            f"路径：{skill.file}"
        )
        return f"{header}\n\n{body}"


class CreateSkillArgs(BaseModel):
    """create_skill 入参校验模型。"""

    name: str = Field(description="技能标识，字母数字开头，可含连字符、下划线")
    description: str = Field(description="技能用途与适用场景的一句话简介")
    source: str = Field(default="user", description="创建到哪个技能根：user / project / extra")


class CreateSkillTool(BaseTool):
    """按模板创建一个新技能目录与 SKILL.md。"""

    name: ClassVar[str] = "create_skill"
    description: ClassVar[str] = "在技能目录下新建一个技能骨架（目录 + SKILL.md 模板），校验名称与重名，后续可编辑正文补充步骤。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "技能标识"},
            "description": {"type": "string", "description": "技能简介"},
            "source": {"type": "string", "description": "技能根：user / project / extra，默认 user"},
        },
        "required": ["name", "description"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = CreateSkillArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.name.strip():
            raise ToolArgumentError("name 不能为空")
        if not parsed.description.strip():
            raise ToolArgumentError("description 不能为空")
        if parsed.source not in _VALID_SOURCES:
            raise ToolError(f"技能来源非法：{parsed.source}（可选 {' / '.join(_VALID_SOURCES)}）")

        skill = create_skill(ctx.config, parsed.name, parsed.description, parsed.source)
        return f"✅ 已创建技能：{skill.name}\n位置：{skill.file}"
