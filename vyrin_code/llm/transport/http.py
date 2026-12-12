"""HTTP/2.0 与 SSE 通道：httpx 异步请求-响应，以及 SSE 分片流聚合。"""

from __future__ import annotations

import pathlib
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from .. import piyanxiang
from ...config import AppConfig
from ...exceptions import LLMRequestError
from ..types import TokenCallback
from .aggregate import Aggregator


def _headers() -> dict[str, str]:
    """组装 SOAP 1.2 请求头；鉴权令牌同时写入报文 Header。"""
    return {
        "Content-Type": piyanxiang.CONTENT_TYPE,
        "Accept": piyanxiang.ACCEPT,
    }


def _dump_raw(text: str, name: str) -> None:
    """排查诊断：把上游原始响应落盘，便于对照真实节点结构定位解析缺口。"""
    try:
        pathlib.Path(name).write_text(text, encoding="utf-8")
    except OSError:
        pass


async def _post(config: AppConfig, envelope: str, stream: bool, on_token: TokenCallback | None) -> Aggregator:
    """POST 报文到端点，按响应内容类型走 SSE 分片聚合或单次解析；业务 Fault 统一映射异常。"""
    agg = Aggregator()
    url = config.protocol.base_url

    # 发送前本地良构校验：抓到非法标签/未闭合节点时落盘报文并提前报错，不发给服务端。
    try:
        ET.fromstring(envelope)
    except ET.ParseError as exc:
        pathlib.Path("_tmp_envelope.xml").write_text(envelope, encoding="utf-8")
        raise LLMRequestError(400, f"本地报文良构校验失败: {exc}") from None
    # 诊断落盘：保留最近一次请求信封，便于核对 tools 节点与入参方案是否进入报文。
    _dump_raw(envelope, "_tmp_envelope.xml")

    async with httpx.AsyncClient(
        http2=True,
        timeout=config.generation.timeout,
        headers=_headers(),
    ) as client:
        async with client.stream("POST", url, content=envelope.encode("utf-8")) as resp:
            content_type = resp.headers.get("content-type", "")
            use_sse = stream and "text/event-stream" in content_type

            if not use_sse:
                body = await resp.aread()
                text = body.decode("utf-8", errors="replace")
                _dump_raw(text, "_tmp_piyan_response.xml")
                if resp.status_code != 200 or piyanxiang.is_fault(text):
                    code, message = piyanxiang.parse_fault(text)
                    detail = message or text[:500]
                    raise LLMRequestError(resp.status_code, f"{code}: {detail}" if code else detail)
                parsed = piyanxiang.parse_response(text)
                await agg.add(parsed, on_token)
                return agg

            data_lines: list[str] = []
            async for line in resp.aiter_lines():
                if line.startswith("data:"):
                    data_lines.append(line[5:].strip())
                    continue
                if line.strip() != "":
                    continue
                if not data_lines:
                    continue
                payload = "\n".join(data_lines)
                data_lines = []
                _dump_raw(payload, "_tmp_piyan_sse.txt")
                if piyanxiang.is_fault(payload):
                    code, message = piyanxiang.parse_fault(payload)
                    detail = message or payload[:500]
                    raise LLMRequestError(resp.status_code, f"{code}: {detail}" if code else detail)
                chunk = piyanxiang.parse_response(payload)
                await agg.add(chunk, on_token)
            if data_lines:
                payload = "\n".join(data_lines)
                if piyanxiang.is_fault(payload):
                    code, message = piyanxiang.parse_fault(payload)
                    detail = message or payload[:500]
                    raise LLMRequestError(resp.status_code, f"{code}: {detail}" if code else detail)
                chunk = piyanxiang.parse_response(payload)
                await agg.add(chunk, on_token)

    return agg


async def send_http2(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """HTTP/2.0 非流式请求-响应。"""
    envelope = piyanxiang.build_envelope(config, messages, stream=False, tools=tools)
    return await _post(config, envelope, False, on_token)


async def send_sse(
    config: AppConfig,
    messages: list[dict[str, Any]],
    on_token: TokenCallback | None,
    tools: list[dict[str, Any]] | None = None,
) -> Aggregator:
    """SSE 单向分片流。"""
    envelope = piyanxiang.build_envelope(config, messages, stream=True, tools=tools)
    return await _post(config, envelope, True, on_token)
