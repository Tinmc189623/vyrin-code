"""MCP 连接抽象：统一 initialize / tools/list / tools/call / close 接口。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

# 协商使用的协议版本，覆盖最常见的本地与旧版 server
PROTOCOL_VERSION = "2024-11-05"
CLIENT_NAME = "vyrin-code"


@dataclass(slots=True)
class McpToolDescription:
    """tools/list 发现到的单个工具：原始名、描述与入参 JSON Schema。"""

    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(slots=True)
class McpResourceDescription:
    """resources/list 发现到的单个资源：URI、名称、简介与 MIME 类型。"""

    uri: str
    name: str
    description: str
    mime_type: str


@dataclass(slots=True)
class McpPromptDescription:
    """prompts/list 发现到的单个提示模板：名称、简介与参数定义。"""

    name: str
    description: str
    arguments: list[dict[str, Any]]


class McpConnection(ABC):
    """单个 MCP server 的连接，按传输方式实现具体收发。"""

    @abstractmethod
    async def initialize(self) -> None:
        """完成 JSON-RPC 握手，交换协议版本与能力。"""

    @abstractmethod
    async def list_tools(self) -> list[McpToolDescription]:
        """调用 tools/list 发现 server 暴露的工具。"""

    @abstractmethod
    async def list_resources(self) -> list[McpResourceDescription]:
        """调用 resources/list 发现 server 暴露的资源。"""

    @abstractmethod
    async def read_resource(self, uri: str) -> str:
        """调用 resources/read 读取指定资源内容。"""

    @abstractmethod
    async def list_prompts(self) -> list[McpPromptDescription]:
        """调用 prompts/list 发现 server 暴露的提示模板。"""

    @abstractmethod
    async def get_prompt(self, name: str, arguments: dict[str, Any]) -> str:
        """调用 prompts/get 取提示模板渲染后的消息文本。"""

    @abstractmethod
    async def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        """调用 tools/call，返回抽取后的文本结果。"""

    @abstractmethod
    async def close(self) -> None:
        """释放连接与子进程等资源。"""
