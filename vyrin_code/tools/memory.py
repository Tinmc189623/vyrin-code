"""项目记忆工具：列出、读取、写入、删除当前项目的记忆条目。"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from ..memory import delete_entry, list_entries, read_entry, write_entry
from .base import BaseTool, ToolContext


class ListMemoryTool(BaseTool):
    """列出当前项目全部记忆条目：名称、更新时间与正文规模。"""

    name: ClassVar[str] = "list_memory"
    description: ClassVar[str] = "列出当前工作目录对应项目的全部记忆条目，返回名称、更新时间与正文规模。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {},
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        entries = list_entries(ctx.config)
        if not entries:
            return "当前项目暂无记忆条目。"
        lines = [f"共 {len(entries)} 条记忆："]
        for entry in entries:
            try:
                size = entry.file.stat().st_size
            except OSError:
                size = 0
            lines.append(f"- {entry.name}（{entry.updated_at}，{size} B）")
        return "\n".join(lines)


class ReadMemoryArgs(BaseModel):
    """read_memory 入参校验模型。"""

    name: str = Field(description="记忆条目名称")


class ReadMemoryTool(BaseTool):
    """按名称读取一条项目记忆的正文。"""

    name: ClassVar[str] = "read_memory"
    description: ClassVar[str] = "按名称读取一条项目记忆的正文内容。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "记忆条目名称"}},
        "required": ["name"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ReadMemoryArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc
        body = read_entry(ctx.config, parsed.name)
        return f"📝 记忆：{parsed.name.strip()}\n\n{body}"


class WriteMemoryArgs(BaseModel):
    """write_memory 入参校验模型。"""

    name: str = Field(description="记忆条目名称")
    content: str = Field(description="记忆正文")


class WriteMemoryTool(BaseTool):
    """写入或覆盖一条项目记忆；同名条目被替换。"""

    name: ClassVar[str] = "write_memory"
    description: ClassVar[str] = "写入或覆盖一条项目记忆；同名条目会被替换，正文用于记录本项目的偏好、约定与累积要点。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "记忆条目名称"},
            "content": {"type": "string", "description": "记忆正文"},
        },
        "required": ["name", "content"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = WriteMemoryArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc
        if not parsed.content.strip():
            raise ToolArgumentError("content 不能为空")
        entry = write_entry(ctx.config, parsed.name, parsed.content)
        return f"✅ 已写入记忆条目：{entry.name}\n位置：{entry.file}"


class DeleteMemoryArgs(BaseModel):
    """delete_memory 入参校验模型。"""

    name: str = Field(description="待删除记忆条目名称")


class DeleteMemoryTool(BaseTool):
    """按名称删除一条项目记忆。"""

    name: ClassVar[str] = "delete_memory"
    description: ClassVar[str] = "按名称删除一条项目记忆。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "待删除记忆条目名称"}},
        "required": ["name"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = DeleteMemoryArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc
        if not delete_entry(ctx.config, parsed.name):
            raise ToolError(f"未找到记忆条目：{parsed.name}")
        return f"🗑 已删除记忆条目：{parsed.name.strip()}"
