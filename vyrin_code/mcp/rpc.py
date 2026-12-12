"""JSON-RPC 2.0 消息构造与 MCP 调用结果抽取。"""

from __future__ import annotations

from typing import Any

from ..exceptions import ToolError


def build_request(request_id: int, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
    """构造带 id 的 JSON-RPC 请求消息。"""
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def build_notification(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """构造不带 id 的通知消息（无需响应）。"""
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    return message


def parse_response(payload: dict[str, Any]) -> Any:
    """校验 JSON-RPC 响应；协议错误抛 ToolError，正常返回 result 段。"""
    error = payload.get("error")
    if error:
        raise ToolError(f"MCP 错误 {error.get('code')}：{error.get('message')}")
    return payload.get("result")


def extract_text(result: dict[str, Any]) -> str:
    """从 tools/call 结果的 content 数组抽取文本；isError 时标注错误返回。"""
    content = result.get("content") or []
    parts: list[str] = []
    for item in content:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type", ""))
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "image":
            parts.append(f"[image: {item.get('mimeType', 'binary')}]")
        elif kind == "resource":
            parts.append(f"[resource: {item.get('uri', '')}]")
        else:
            parts.append(f"[{kind or 'item'}]")
    body = "\n".join(part for part in parts if part)
    if result.get("isError"):
        return f"[MCP 工具返回错误]\n{body}" if body else "[MCP 工具返回错误]"
    return body or "（无文本输出）"


def extract_resource_contents(result: dict[str, Any]) -> str:
    """从 resources/read 的 contents 数组抽取文本；二进制 blob 标注返回。"""
    contents = result.get("contents") or []
    parts: list[str] = []
    for item in contents:
        if not isinstance(item, dict):
            continue
        if item.get("text") is not None:
            parts.append(str(item["text"]))
        elif item.get("blob") is not None:
            parts.append(f"[binary blob: {item.get('mimeType', 'binary')}]")
        else:
            parts.append(f"[resource: {item.get('uri', '')}]")
    body = "\n".join(part for part in parts if part)
    return body or "（资源无文本内容）"


def extract_prompt_messages(result: dict[str, Any]) -> str:
    """从 prompts/get 的 messages 数组抽取各角色文本，附模板简介。"""
    messages = result.get("messages") or []
    parts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", ""))
        content = msg.get("content")
        text = ""
        if isinstance(content, dict):
            text = str(content.get("text", ""))
        elif isinstance(content, str):
            text = content
        if text:
            parts.append(f"[{role}] {text}" if role else text)
    description = result.get("description")
    header = f"# {description}\n\n" if description else ""
    body = "\n\n".join(parts)
    return header + body if body else "（提示模板无文本内容）"
