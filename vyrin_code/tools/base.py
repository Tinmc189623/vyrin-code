"""工具抽象基类与注册表：所有文件操作、搜索、Shell 工具都挂在这里。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from loguru import logger

from ..config import AppConfig
from ..exceptions import ToolError


@dataclass(slots=True)
class ToolContext:
    """工具运行时上下文：配置与终端控制台。"""

    config: AppConfig


class BaseTool(ABC):
    """工具基类，子类声明名称、描述与 JSON Schema 入参。"""

    name: ClassVar[str]
    description: ClassVar[str]
    parameters: ClassVar[dict[str, Any]]
    # 短状态/确认类工具豁免输出限额，压缩时保留完整结果；大输出工具置 False 参与折叠
    preserve_output: ClassVar[bool] = False

    @abstractmethod
    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        """执行工具，返回给模型的文本结果。"""

    def openai_schema(self) -> dict[str, Any]:
        """转成 OpenAI function calling 协议要求的结构。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def anthropic_schema(self) -> dict[str, Any]:
        """转成 Anthropic Messages API 要求的工具结构。"""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }


class ToolRegistry:
    """工具注册表：负责注册、查询、按名分发调用。"""

    def __init__(self, ctx: ToolContext) -> None:
        self._ctx = ctx
        self._tools: dict[str, BaseTool] = {}

    def register(self, tool: BaseTool) -> None:
        """登记一个工具实例，重名直接覆盖。"""
        self._tools[tool.name] = tool
        logger.debug("注册工具：{}", tool.name)

    def get(self, name: str) -> BaseTool | None:
        """按名称取工具。"""
        return self._tools.get(name)

    def schemas(self) -> list[dict[str, Any]]:
        """导出全部工具的 function schema，供 OpenAI 协议请求体 tools 字段使用。"""
        return [tool.openai_schema() for tool in self._tools.values()]

    def anthropic_schemas(self) -> list[dict[str, Any]]:
        """导出全部工具的 Anthropic 格式 schema，供 Messages API 请求体使用。"""
        return [tool.anthropic_schema() for tool in self._tools.values()]

    def all_tools(self) -> list[BaseTool]:
        """返回注册表内全部工具实例。"""
        return list(self._tools.values())

    def validate_arguments(self, name: str, arguments: dict[str, Any]) -> str | None:
        """校验必填参数是否齐全；返回缺失/空值的错误说明，通过则返回 None。"""
        tool = self._tools.get(name)
        if tool is None:
            return f"[错误] 未知工具：{name}"
        params = tool.parameters or {}
        required = params.get("required") or []
        missing: list[str] = []
        for key in required:
            val = arguments.get(key)
            if val is None or (isinstance(val, str) and not val.strip()):
                missing.append(key)
        if missing:
            return f"[参数缺失] 工具 {name} 缺少必填参数：{', '.join(missing)}；请补全具体参数后重新调用。"
        return None

    async def dispatch(self, name: str, arguments: dict[str, Any]) -> str:
        """执行指定工具；任何异常都转成文本回灌，不打断 Agent 循环。"""
        tool = self._tools.get(name)
        if tool is None:
            return f"[错误] 未知工具：{name}"
        problem = self.validate_arguments(name, arguments)
        if problem:
            return problem
        try:
            return await tool.run(self._ctx, arguments)
        except ToolError as exc:
            logger.warning("工具 {} 执行失败：{}", name, exc)
            return f"[工具错误] {exc}"
        except Exception as exc:  # 兜底：工具内部异常不能炸掉主循环
            logger.exception("工具 {} 未捕获异常", name)
            return f"[工具异常] {type(exc).__name__}: {exc}"


def resolve_path(ctx: ToolContext, user_path: str) -> Path:
    """把用户/模型给的路径解析为绝对路径：相对路径锚定工作目录。"""
    raw = Path(user_path).expanduser()
    if not raw.is_absolute():
        raw = ctx.config.session.workdir / raw
    return raw.resolve()
