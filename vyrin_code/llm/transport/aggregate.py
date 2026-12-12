"""Piyanxiang 分片聚合：把各通道返回的 PiyanChunk / PiyanResponse 归并成一轮结果。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .. import piyanxiang
from ..types import ChatResult, TokenCallback, ToolCall


@dataclass(slots=True)
class _PartialBuffer:
    """单次工具调用的入参分片缓冲：按序号累积增量片段，末帧整体解析。"""

    name: str
    parts: list[tuple[str, str]] = field(default_factory=list)

    def append(self, seq: str, fragment: str) -> None:
        """追加一片入参增量；seq 用于断线重排与去重。"""
        self.parts.append((seq, fragment))

    def build_arguments(self) -> dict[str, Any]:
        """按序号拼接全部片段，整体解析为入参结构（不逐片解析）。"""
        ordered = sorted(self.parts, key=lambda p: p[0])
        fragment = "".join(p[1] for p in ordered)
        return piyanxiang.xml_to_args(fragment)


@dataclass(slots=True)
class Aggregator:
    """累加文本、思考分片、工具/搜索/资源调用，输出一轮 ChatResult。"""

    content: str = ""
    thinking_parts: list[str] = field(default_factory=list)
    tool_calls: list[ToolCall] = field(default_factory=list)
    search_calls: list[dict[str, Any]] = field(default_factory=list)
    resource_calls: list[dict[str, Any]] = field(default_factory=list)
    seen_tool: set[str] = field(default_factory=set)
    finish_reason: str | None = None
    _partial: dict[str, _PartialBuffer] = field(default_factory=dict)

    @staticmethod
    def _public_call(call: dict[str, Any]) -> dict[str, Any]:
        """剔除解析内部使用的分片私有键，只保留 ToolCall 构造字段。"""
        return {
            "id": call["id"],
            "name": call["name"],
            "arguments": call["arguments"],
            "raw_arguments": call["raw_arguments"],
        }

    def _admit_tool(self, call: dict[str, Any]) -> None:
        """去重后加入一条已完整解析的工具调用。"""
        if call["id"] in self.seen_tool:
            return
        self.seen_tool.add(call["id"])
        self.tool_calls.append(ToolCall(**self._public_call(call)))

    def _flush_partials(self) -> None:
        """把累积的入参分片整体解析成工具调用，末帧统一产出。"""
        for key, buf in self._partial.items():
            arguments = buf.build_arguments()
            if not arguments:
                continue
            call_id = f"partial-{buf.name}"
            if call_id in self.seen_tool:
                continue
            raw_arguments = piyanxiang.args_to_xml(arguments)
            self.seen_tool.add(call_id)
            self.tool_calls.append(
                ToolCall(
                    id=call_id,
                    name=buf.name,
                    arguments=arguments,
                    raw_arguments=raw_arguments,
                )
            )
        self._partial.clear()

    async def add(self, chunk: dict[str, Any], on_token: TokenCallback | None) -> None:
        """并入单个响应分片；文本增量实时回推给流式回调。"""
        if chunk["content"]:
            self.content += chunk["content"]
            if on_token is not None:
                result = on_token(chunk["content"])
                if hasattr(result, "__await__"):
                    await result
        if chunk.get("thinking"):
            self.thinking_parts.append(chunk["thinking"])

        for call in chunk["tool_calls"]:
            partial = call.get("_args_partial")
            key = call.get("id") or call.get("name")
            if partial is not None:
                # 分片尚未补齐：先入缓冲，完整参数随末帧冲刷。
                buf = self._partial.setdefault(key, _PartialBuffer(name=call["name"]))
                buf.append(str(call.get("_seq", "")), partial)
                if call["arguments"]:
                    self._admit_tool(call)
                continue
            self._admit_tool(call)

        for call in chunk["search_calls"]:
            self.search_calls.append(call)
        for call in chunk["resource_calls"]:
            self.resource_calls.append(call)

        if chunk["is_end"] or chunk["status"] == "success":
            self._flush_partials()
            self.finish_reason = "stop"

    def to_result(self) -> ChatResult:
        """聚合完成后组装 ChatResult。"""
        self._flush_partials()
        thinking = "".join(self.thinking_parts).strip() or None
        return ChatResult(
            content=self.content,
            tool_calls=self.tool_calls,
            finish_reason=self.finish_reason,
            thinking=thinking,
            search_calls=self.search_calls,
            resource_calls=self.resource_calls,
        )
