"""跨协议共享的数据结构：工具调用、对话结果与流式回调类型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass(slots=True)
class ToolCall:
    """模型发起的一次工具调用。"""

    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str


@dataclass(slots=True)
class ChatResult:
    """一轮对话的完整结果：文本内容、待执行工具调用、思考块与 token 用量。"""

    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    thinking: str | None = None
    search_calls: list[dict[str, Any]] = field(default_factory=list)
    resource_calls: list[dict[str, Any]] = field(default_factory=list)


TokenCallback = Callable[[str], Awaitable[None] | None]
