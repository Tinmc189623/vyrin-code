"""大模型接口客户端：HTTPX 异步请求 + 流式解析，支持 OpenAI 兼容、Anthropic Messages、Ollama 原生与 Piyanxiang Message V1.2 XML 四套协议。"""

from __future__ import annotations

import asyncio
from typing import Any, Sequence

import httpx
import orjson
from loguru import logger

from ..config import AppConfig
from ..exceptions import LLMRequestError
from . import piyanxiang
from .transport import piyanxiang_send
from .types import ChatResult, TokenCallback, ToolCall


def _friendly_llm_error(status: int, body: str) -> LLMRequestError:
    """非 200 响应体若是 SOAP Fault，解析错误码并补可读说明；普通错误体原样保留。

    JSON 报文误打到 Piyanxiang XML 端点时，服务端回 XML_PARSE_FAILED；这里把这一类
    常见错配直接翻译成“provider 与端点协议不匹配”的提示，避免只抛出整段 XML 报文。
    """
    if piyanxiang.is_fault(body):
        code, message = piyanxiang.parse_fault(body)
        detail = message or body[:500]
        if code == "XML_PARSE_FAILED":
            detail += "；通常是 provider 与端点协议不匹配：当前以 JSON 报文打到了 Piyanxiang XML 端点，请把 provider 改为 piyanxiang。"
        return LLMRequestError(status, f"{code}: {detail}" if code else detail)
    return LLMRequestError(status, body[:500])

# Anthropic Messages API 要求的协议版本头
ANTHROPIC_VERSION = "2023-06-01"


def _parse_tool_arguments(raw_args: str) -> dict[str, Any]:
    """解析工具参数 JSON 串；解析失败时原样包进 _raw 字段回灌模型。"""
    try:
        parsed: dict[str, Any] = orjson.loads(raw_args) if raw_args else {}
        if not isinstance(parsed, dict):
            parsed = {"value": parsed}
        return parsed
    except orjson.JSONDecodeError:
        logger.warning("工具参数 JSON 解析失败，原样回传：{}", raw_args[:200])
        return {"_raw": raw_args}


def _to_anthropic_messages(
    messages: Sequence[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """把内部 OpenAI 风格历史转成 Anthropic Messages 请求结构。

    system 消息抽离到顶层 system 字段；assistant 的工具调用转成 tool_use 块；
    tool 结果消息转成携带 tool_result 块的 user 消息。
    """
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []

    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            if isinstance(content, str) and content:
                system_parts.append(content)
            continue

        if role == "user":
            out.append({"role": "user", "content": content if isinstance(content, str) else str(content)})
            continue

        if role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                out.append(
                    {"role": "assistant", "content": content if isinstance(content, str) else str(content)}
                )
                continue

            blocks: list[dict[str, Any]] = []
            if isinstance(content, str) and content:
                blocks.append({"type": "text", "text": content})
            for call in tool_calls:
                func = call.get("function", {})
                parsed = _parse_tool_arguments(str(func.get("arguments", "{}")))
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": call.get("id", ""),
                        "name": func.get("name", ""),
                        "input": parsed,
                    }
                )
            out.append({"role": "assistant", "content": blocks})
            continue

        if role == "tool":
            out.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": msg.get("tool_call_id", ""),
                            "content": msg.get("content", ""),
                        }
                    ],
                }
            )

    return "\n".join(system_parts), out


def _to_ollama_messages(
    messages: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把内部 OpenAI 风格历史转成 Ollama /api/chat 消息数组。

    system/user 直接保留；assistant 的工具调用转成 tool_calls（arguments 还原为对象）；
    tool 结果消息转成 tool 角色，携带 tool_call_id 与工具名。
    """
    out: list[dict[str, Any]] = []
    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")

        if role == "system":
            out.append({"role": "system", "content": content if isinstance(content, str) else str(content)})
            continue

        if role == "user":
            out.append({"role": "user", "content": content if isinstance(content, str) else str(content)})
            continue

        if role == "assistant":
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": content if isinstance(content, str) else str(content),
            }
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                converted: list[dict[str, Any]] = []
                for call in tool_calls:
                    func = call.get("function", {})
                    raw_args = func.get("arguments", "{}")
                    if isinstance(raw_args, dict):
                        arguments = raw_args
                    else:
                        arguments = _parse_tool_arguments(str(raw_args))
                    converted.append(
                        {"function": {"name": func.get("name", ""), "arguments": arguments}}
                    )
                entry["tool_calls"] = converted
            out.append(entry)
            continue

        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "content": msg.get("content", ""),
                    "tool_call_id": msg.get("tool_call_id", ""),
                    "name": msg.get("name", ""),
                }
            )

    return out


class LLMClient:
    """封装两套协议的对话接口，对外暴露一轮对话调用。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._max_attempts = max(1, self.config.generation.retries)

    async def chat(
        self,
        messages: Sequence[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: TokenCallback | None = None,
    ) -> ChatResult:
        """发起一轮流式对话，自动对网络抖动与 5xx 做指数退避重试。"""
        last_error: Exception | None = None
        provider = self.config.protocol.provider
        if provider == "anthropic":
            handler = self._anthropic_chat_once
        elif provider == "ollama":
            handler = self._ollama_chat_once
        elif provider == "piyanxiang":
            handler = self._piyanxiang_chat_once
        else:
            handler = self._openai_chat_once
        for attempt in range(self._max_attempts):
            try:
                return await handler(messages, tools, on_token)
            except httpx.TransportError as exc:
                last_error = exc
                logger.warning("网络传输错误（第 {} 次）：{}", attempt + 1, exc)
            except LLMRequestError as exc:
                if exc.status_code < 500:
                    raise  # 4xx 是请求本身的问题，重试无意义
                last_error = exc
                logger.warning("接口 {} 错误（第 {} 次）：{}", exc.status_code, attempt + 1, exc.detail)
            if attempt < self._max_attempts - 1:
                await asyncio.sleep(2 ** attempt)
        raise LLMRequestError(599, f"重试 {self._max_attempts} 次后仍失败：{last_error}")

    async def _openai_chat_once(
        self,
        messages: Sequence[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: TokenCallback | None,
    ) -> ChatResult:
        """单次请求：流式读取 OpenAI 兼容 SSE 并聚合 delta。"""
        gen = self.config.generation
        payload: dict[str, Any] = {
            "model": self.config.protocol.model,
            "messages": list(messages),
            "stream": True,
            "stream_options": {"include_usage": True},
            "max_tokens": gen.max_tokens,
            "tool_choice": "auto",
        }
        if gen.temperature is not None:
            payload["temperature"] = gen.temperature
        if gen.top_p is not None:
            payload["top_p"] = gen.top_p
        if gen.stop_sequences:
            payload["stop"] = gen.stop_sequences
        if gen.thinking_effort is not None:
            payload["reasoning_effort"] = gen.thinking_effort
        if tools:
            payload["tools"] = tools

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        if self.config.protocol.api_key.strip():
            headers["Authorization"] = f"Bearer {self.config.protocol.api_key}"
        url = self.config.protocol.base_url

        content = ""
        finish_reason: str | None = None
        result_usage: dict[str, int] = {}
        thinking_parts: list[str] = []
        # 按 tool_call index 聚合增量参数（OpenAI 流式协议下参数是分片返回的）
        call_slots: dict[int, dict[str, str]] = {}

        async with httpx.AsyncClient(
            http2=True,
            timeout=self.config.generation.timeout,
            headers=headers,
        ) as client:
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    raise _friendly_llm_error(
                        resp.status_code, body.decode("utf-8", errors="replace")
                    )

                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = orjson.loads(data)
                    except orjson.JSONDecodeError:
                        logger.debug("跳过无法解析的 SSE 片段：{}", data[:120])
                        continue

                    usage = chunk.get("usage")
                    if usage:
                        result_usage["prompt_tokens"] = usage.get("prompt_tokens", 0)
                        result_usage["completion_tokens"] = usage.get("completion_tokens", 0)

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    delta = choice.get("delta") or {}
                    finish_reason = choice.get("finish_reason") or finish_reason

                    piece = delta.get("content")
                    if piece:
                        content += piece
                        if on_token is not None:
                            result = on_token(piece)
                            if hasattr(result, "__await__"):
                                await result

                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    if reasoning:
                        thinking_parts.append(str(reasoning))

                    for raw_call in delta.get("tool_calls") or []:
                        index = raw_call.get("index", 0)
                        slot = call_slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        if raw_call.get("id"):
                            slot["id"] = raw_call["id"]
                        function = raw_call.get("function") or {}
                        if function.get("name"):
                            slot["name"] = function["name"]
                        if function.get("arguments"):
                            slot["arguments"] += function["arguments"]

        tool_calls: list[ToolCall] = []
        for slot in call_slots.values():
            raw_args = slot["arguments"]
            tool_calls.append(
                ToolCall(
                    id=slot["id"],
                    name=slot["name"],
                    arguments=_parse_tool_arguments(raw_args),
                    raw_arguments=raw_args,
                )
            )

        thinking = "".join(thinking_parts).strip() or None
        return ChatResult(
            content=content, tool_calls=tool_calls, finish_reason=finish_reason, usage=result_usage, thinking=thinking
        )

    async def _ollama_chat_once(
        self,
        messages: Sequence[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: TokenCallback | None,
    ) -> ChatResult:
        """单次请求：流式读取 Ollama /api/chat 的 ndjson 响应，聚合文本与工具调用。"""
        gen = self.config.generation
        options: dict[str, Any] = {"num_predict": gen.max_tokens}
        if gen.temperature is not None:
            options["temperature"] = gen.temperature
        if gen.top_p is not None:
            options["top_p"] = gen.top_p
        if gen.top_k is not None:
            options["top_k"] = gen.top_k
        if gen.stop_sequences:
            options["stop"] = gen.stop_sequences

        payload: dict[str, Any] = {
            "model": self.config.protocol.model,
            "messages": _to_ollama_messages(messages),
            "stream": True,
            "options": options,
        }
        if gen.thinking_enabled is not None:
            payload["think"] = gen.thinking_enabled
        if tools:
            payload["tools"] = tools

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.config.protocol.api_key.strip():
            headers["Authorization"] = f"Bearer {self.config.protocol.api_key}"
        url = self.config.protocol.base_url

        content = ""
        finish_reason: str | None = None
        result_usage: dict[str, int] = {}
        thinking_parts: list[str] = []
        call_slots: list[dict[str, Any]] = []

        async with httpx.AsyncClient(
            http2=True,
            timeout=self.config.generation.timeout,
            headers=headers,
        ) as client:
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    raise _friendly_llm_error(
                        resp.status_code, body.decode("utf-8", errors="replace")
                    )

                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        chunk = orjson.loads(line)
                    except orjson.JSONDecodeError:
                        logger.debug("跳过无法解析的 Ollama 片段：{}", line[:120])
                        continue

                    if "prompt_eval_count" in chunk:
                        result_usage["prompt_tokens"] = chunk["prompt_eval_count"]
                    if "eval_count" in chunk:
                        result_usage["completion_tokens"] = chunk["eval_count"]
                    if chunk.get("done_reason"):
                        finish_reason = chunk["done_reason"]

                    message = chunk.get("message") or {}
                    piece = message.get("content")
                    if piece:
                        content += piece
                        if on_token is not None:
                            result = on_token(piece)
                            if hasattr(result, "__await__"):
                                await result

                    thinking = message.get("thinking")
                    if thinking:
                        thinking_parts.append(str(thinking))

                    for call in message.get("tool_calls") or []:
                        function = call.get("function") or {}
                        raw_args = function.get("arguments")
                        if isinstance(raw_args, str):
                            arguments = _parse_tool_arguments(raw_args)
                        elif isinstance(raw_args, dict):
                            arguments = raw_args
                        else:
                            arguments = {}
                        call_slots.append(
                            {
                                "id": call.get("id") or f"call-{len(call_slots)}",
                                "name": function.get("name", ""),
                                "arguments": arguments,
                            }
                        )

                    if chunk.get("done"):
                        break

        tool_calls: list[ToolCall] = []
        for slot in call_slots:
            raw_arguments = orjson.dumps(slot["arguments"]).decode("utf-8")
            tool_calls.append(
                ToolCall(
                    id=slot["id"],
                    name=slot["name"],
                    arguments=slot["arguments"],
                    raw_arguments=raw_arguments,
                )
            )

        thinking = "".join(thinking_parts).strip() or None
        return ChatResult(
            content=content, tool_calls=tool_calls, finish_reason=finish_reason, usage=result_usage, thinking=thinking
        )

    async def _piyanxiang_chat_once(
        self,
        messages: Sequence[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: TokenCallback | None,
    ) -> ChatResult:
        """Piyanxiang 通道分发：按配置 channel 选择传输方式并聚合一轮结果。"""
        return await piyanxiang_send(self.config, messages, on_token, tools)

    async def _anthropic_chat_once(
        self,
        messages: Sequence[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_token: TokenCallback | None,
    ) -> ChatResult:
        """单次请求：流式读取 Anthropic Messages SSE，聚合文本块与 tool_use 块。"""
        system_text, anth_messages = _to_anthropic_messages(messages)
        gen = self.config.generation
        payload: dict[str, Any] = {
            "model": self.config.protocol.model,
            "max_tokens": gen.max_tokens,
            "messages": anth_messages,
            "stream": True,
        }
        if gen.temperature is not None:
            payload["temperature"] = gen.temperature
        if gen.top_p is not None:
            payload["top_p"] = gen.top_p
        if gen.top_k is not None:
            payload["top_k"] = gen.top_k
        if gen.stop_sequences:
            payload["stop_sequences"] = gen.stop_sequences
        thinking_block = gen.anthropic_thinking()
        if thinking_block is not None:
            payload["thinking"] = thinking_block
        if system_text:
            payload["system"] = system_text
        if tools:
            payload["tools"] = tools

        headers = {
            "x-api-key": self.config.protocol.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
            "accept": "text/event-stream",
        }
        url = self.config.protocol.base_url

        content = ""
        finish_reason: str | None = None
        result_usage: dict[str, int] = {}
        # index -> 内容块状态（text 或 tool_use）
        blocks: dict[int, dict[str, Any]] = {}
        event_type: str | None = None

        async with httpx.AsyncClient(
            http2=True,
            timeout=self.config.generation.timeout,
            headers=headers,
        ) as client:
            async with client.stream("POST", url, json=payload) as resp:
                if resp.status_code != 200:
                    body = await resp.aread()
                    raise _friendly_llm_error(
                        resp.status_code, body.decode("utf-8", errors="replace")
                    )

                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("event:"):
                        event_type = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = orjson.loads(data)
                    except orjson.JSONDecodeError:
                        logger.debug("跳过无法解析的 SSE 片段：{}", data[:120])
                        continue

                    content, finish_reason, blocks, result_usage = await self._handle_anthropic_event(
                        event_type, chunk, blocks, content, finish_reason, result_usage, on_token
                    )
                    if event_type == "message_stop":
                        break

        tool_calls: list[ToolCall] = []
        for slot in blocks.values():
            if slot.get("type") != "tool_use":
                continue
            raw_args = slot["input_json"]
            tool_calls.append(
                ToolCall(
                    id=slot["id"],
                    name=slot["name"],
                    arguments=_parse_tool_arguments(raw_args),
                    raw_arguments=raw_args,
                )
            )

        thinking_text = "".join(
            slot.get("thinking", "") for slot in blocks.values() if slot.get("type") == "thinking"
        ).strip() or None

        return ChatResult(
            content=content, tool_calls=tool_calls, finish_reason=finish_reason,
            usage=result_usage, thinking=thinking_text,
        )

    @staticmethod
    async def _handle_anthropic_event(
        event_type: str | None,
        chunk: dict[str, Any],
        blocks: dict[int, dict[str, Any]],
        content: str,
        finish_reason: str | None,
        usage: dict[str, int],
        on_token: TokenCallback | None,
    ) -> tuple[str, str | None, dict[int, dict[str, Any]], dict[str, int]]:
        """处理单个 Anthropic SSE 事件，返回更新后的文本、结束原因、块表与用量。"""
        if event_type == "message_start":
            message = chunk.get("message") or {}
            finish_reason = message.get("stop_reason") or finish_reason
            meta = message.get("usage") or {}
            if "input_tokens" in meta:
                usage["input_tokens"] = meta["input_tokens"]

        elif event_type == "content_block_start":
            index = chunk.get("index", 0)
            block = chunk.get("content_block") or {}
            blocks[index] = {
                "type": block.get("type"),
                "id": block.get("id", ""),
                "name": block.get("name", ""),
                "input_json": "",
                "thinking": "",
            }

        elif event_type == "content_block_delta":
            index = chunk.get("index", 0)
            delta = chunk.get("delta") or {}
            slot = blocks.get(index)
            if slot is None:
                return content, finish_reason, blocks, usage
            if "text_delta" in delta:
                piece = delta["text_delta"]
                content += piece
                if on_token is not None:
                    result = on_token(piece)
                    if hasattr(result, "__await__"):
                        await result
            elif "thinking_delta" in delta:
                slot["thinking"] += delta["thinking_delta"]
            elif "partial_json" in delta:
                slot["input_json"] += delta["partial_json"]

        elif event_type == "message_delta":
            delta = chunk.get("delta") or {}
            finish_reason = delta.get("stop_reason") or finish_reason
            meta = chunk.get("usage") or {}
            if "output_tokens" in meta:
                usage["output_tokens"] = meta["output_tokens"]

        elif event_type == "error":
            err = chunk.get("error") or {}
            raise LLMRequestError(
                err.get("status", 500),
                str(err.get("message", "Anthropic 返回错误事件")),
            )

        return content, finish_reason, blocks, usage
