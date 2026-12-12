"""WebRTC DataChannel 通道：信道名 piyan，载荷为单个 SOAP 1.2 Envelope XML。"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .. import piyanxiang
from ...config import AppConfig
from ...exceptions import LLMRequestError
from ..types import TokenCallback
from .aggregate import Aggregator

# 规范固定的 DataChannel 名称
CHANNEL_NAME = "piyan"


async def _exchange_signaling(config: AppConfig, offer_sdp: str) -> str:
    """通过 HTTP 控制通道交换 SDP offer/answer；TODO: 对接服务端实际信令报文格式。"""
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if config.protocol.api_key.strip():
        headers["Authorization"] = f"Bearer {config.protocol.api_key}"
    payload = {"type": "offer", "sdp": offer_sdp}
    async with httpx.AsyncClient(timeout=config.generation.timeout) as client:
        resp = await client.post(config.protocol.base_url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    answer_sdp = data.get("sdp", "")
    if not answer_sdp:
        raise LLMRequestError(599, "WebRTC 信令响应缺少 answer SDP")
    return answer_sdp


async def send_webrtc(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """建 PeerConnection 与 DataChannel，发送信封并聚合回执消息。"""
    try:
        from aiortc import RTCDataChannel, RTCPeerConnection, RTCSessionDescription
    except ImportError as exc:
        raise LLMRequestError(599, "WebRTC 通道需要 aiortc 库（uv add aiortc）") from exc

    envelope = piyanxiang.build_envelope(config, messages, stream=True, tools=tools)
    pc = RTCPeerConnection()
    queue: asyncio.Queue[str] = asyncio.Queue()

    def _bind(channel: RTCDataChannel) -> None:
        @channel.on("message")
        def _on_message(message: str) -> None:
            queue.put_nowait(message)

    @pc.on("datachannel")
    def _on_datachannel(channel: RTCDataChannel) -> None:
        _bind(channel)

    channel = pc.createDataChannel(CHANNEL_NAME)
    _bind(channel)

    try:
        await pc.setLocalDescription(await pc.createOffer())
        answer_sdp = await _exchange_signaling(config, pc.localDescription.sdp)
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer_sdp, type="answer"))
        await channel.send(envelope)

        agg = Aggregator()
        while True:
            try:
                raw = await asyncio.wait_for(queue.get(), timeout=config.generation.timeout)
            except asyncio.TimeoutError:
                break
            if piyanxiang.is_fault(raw):
                code, message = piyanxiang.parse_fault(raw)
                detail = message or raw[:500]
                raise LLMRequestError(400, f"{code}: {detail}" if code else detail)
            chunk = piyanxiang.parse_response(raw)
            await agg.add(chunk, on_token)
            if chunk["is_end"]:
                break
        return agg
    finally:
        await pc.close()
