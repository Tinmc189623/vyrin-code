"""WebSocket 全双工通道：文本帧载荷为单个 SOAP 1.2 Envelope XML。"""

from __future__ import annotations

from typing import Any

from .. import piyanxiang
from ...config import AppConfig
from ...exceptions import LLMRequestError
from ..types import TokenCallback
from .aggregate import Aggregator


def _ws_url(base_url: str) -> str:
    """把 http/https 端点派生为 ws/wss 地址，保留请求路径。"""
    if base_url.startswith("http://"):
        return "ws://" + base_url[len("http://"):]
    if base_url.startswith("https://"):
        return "wss://" + base_url[len("https://"):]
    return base_url


async def send_websocket(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """建立 WebSocket 连接，发送 Envelope 并逐帧聚合响应。"""
    try:
        import websockets
    except ImportError as exc:
        raise LLMRequestError(599, "WebSocket 通道需要 websockets 库（uv add websockets）") from exc

    envelope = piyanxiang.build_envelope(config, messages, stream=True, tools=tools)
    ws_url = _ws_url(config.protocol.base_url)
    headers: dict[str, str] = {}
    if config.protocol.api_key.strip():
        headers["Authorization"] = f"Bearer {config.protocol.api_key}"

    agg = Aggregator()
    async with websockets.connect(
        ws_url,
        additional_headers=headers,
        open_timeout=config.generation.timeout,
        ping_interval=20,
    ) as ws:
        await ws.send(envelope)
        async for raw in ws:
            if not raw:
                continue
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            if piyanxiang.is_fault(raw):
                code, message = piyanxiang.parse_fault(raw)
                detail = message or raw[:500]
                raise LLMRequestError(400, f"{code}: {detail}" if code else detail)
            chunk = piyanxiang.parse_response(raw)
            await agg.add(chunk, on_token)
            if chunk["is_end"]:
                break
    return agg
