"""gRPC 通道：PiyanMessageService 的一元调用与双向流式，信封字节放进 message。"""

from __future__ import annotations

import re
from typing import Any

from .. import piyanxiang
from ...config import AppConfig
from ...exceptions import LLMRequestError
from ..types import TokenCallback
from .aggregate import Aggregator

# 规范固定的 gRPC 服务名与方法
SERVICE = "PiyanMessageService"
UNARY_METHOD = f"/{SERVICE}/SendMessage"
STREAM_METHOD = f"/{SERVICE}/StreamMessage"


def _target(base_url: str) -> str:
    """从端点提取 host:port，去掉 scheme 与请求路径。"""
    rest = re.sub(r"^https?://", "", base_url).split("/", 1)[0]
    if not rest:
        raise LLMRequestError(599, "gRPC 通道端点缺少 host:port")
    return rest


def _metadata(config: AppConfig) -> list[tuple[str, str]]:
    """鉴权令牌映射到 gRPC metadata。"""
    if not config.protocol.api_key.strip():
        return []
    return [("auth_token", config.protocol.api_key.strip())]


async def _call(
    config: AppConfig,
    envelope: str,
    stream: bool,
    on_token: TokenCallback | None,
) -> Aggregator:
    """通过一元或双向流方法发送信封，聚合返回分片。"""
    try:
        import grpc
    except ImportError as exc:
        raise LLMRequestError(599, "gRPC 通道需要 grpcio 库（uv add grpcio）") from exc

    agg = Aggregator()
    payload = envelope.encode("utf-8")
    metadata = _metadata(config)
    serializer = lambda body: body
    deserializer = lambda body: body

    def _handle(resp: bytes) -> dict[str, Any]:
        """解码 gRPC 信封，识别业务 Fault 并映射为请求异常。"""
        text = resp.decode("utf-8", errors="replace")
        if piyanxiang.is_fault(text):
            code, message = piyanxiang.parse_fault(text)
            detail = message or text[:500]
            raise LLMRequestError(400, f"{code}: {detail}" if code else detail)
        return piyanxiang.parse_response(text)

    try:
        async with grpc.aio.insecure_channel(_target(config.protocol.base_url)) as channel:
            if stream:
                stub = channel.stream_stream(
                    STREAM_METHOD,
                    request_serializer=serializer,
                    response_deserializer=deserializer,
                )
                await stub.write(payload, metadata=metadata)
                async for resp in stub:
                    chunk = _handle(resp)
                    await agg.add(chunk, on_token)
                    if chunk["is_end"]:
                        break
            else:
                call = channel.unary_unary(
                    UNARY_METHOD,
                    request_serializer=serializer,
                    response_deserializer=deserializer,
                )
                resp = await call(payload, metadata=metadata)
                chunk = _handle(resp)
                await agg.add(chunk, on_token)
    except grpc.RpcError as exc:
        raise LLMRequestError(599, f"gRPC 调用失败：{exc.code().name if hasattr(exc, 'code') else ''} {exc.details() if hasattr(exc, 'details') else exc}") from exc

    return agg


async def send_grpc(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """gRPC 一元调用（SendMessage）。"""
    envelope = piyanxiang.build_envelope(config, messages, stream=False, tools=tools)
    return await _call(config, envelope, False, on_token)


async def send_grpc_stream(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """gRPC 双向流式（StreamMessage）。"""
    envelope = piyanxiang.build_envelope(config, messages, stream=True, tools=tools)
    return await _call(config, envelope, True, on_token)
