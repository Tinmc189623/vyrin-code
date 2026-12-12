"""Piyanxiang 传输通道分发：按配置 channel 选择 http2 / sse / websocket / webrtc / grpc。"""

from __future__ import annotations

from typing import Any, Sequence

from ...config import AppConfig
from ..types import ChatResult, TokenCallback
from . import grpc, http, websocket, webrtc


async def piyanxiang_send(
    config: AppConfig,
    messages: Sequence[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> ChatResult:
    """按协议通道发送一轮请求，聚合返回 ChatResult；tools 随请求报文下发工具定义。"""
    channel = config.protocol.channel
    if channel == "sse":
        agg = await http.send_sse(config, messages, on_token, tools)
    elif channel == "websocket":
        agg = await websocket.send_websocket(config, messages, on_token, tools)
    elif channel == "grpc":
        agg = await grpc.send_grpc(config, messages, on_token, tools)
    elif channel == "webrtc":
        agg = await webrtc.send_webrtc(config, messages, on_token, tools)
    else:
        agg = await http.send_http2(config, messages, on_token, tools)
    return agg.to_result()
