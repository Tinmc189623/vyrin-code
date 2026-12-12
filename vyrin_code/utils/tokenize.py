"""token 计数与历史截断：tiktoken 优先，失败时按字符数兜底。"""

from __future__ import annotations

from typing import Any, Sequence

import tiktoken
from loguru import logger

# 各编码对应的缓存，避免每次重复加载
_ENCODER_CACHE: dict[str, tiktoken.Encoding] = {}


def _get_encoding(model: str) -> tiktoken.Encoding:
    """按模型名取编码器，识别不到时退回 cl100k_base。"""
    if model in _ENCODER_CACHE:
        return _ENCODER_CACHE[model]
    try:
        encoder = tiktoken.encoding_for_model(model)
    except (KeyError, ValueError):
        encoder = tiktoken.get_encoding("cl100k_base")
    _ENCODER_CACHE[model] = encoder
    return encoder


def count_tokens(text: str, model: str) -> int:
    """统计单段文本的 token 数；tiktoken 异常时按 4 字符约 1 token 估算。"""
    if not text:
        return 0
    try:
        return len(_get_encoding(model).encode(text))
    except Exception as exc:  # 离线或编码器缺失时降级，不能让计数打挂会话
        logger.warning("tiktoken 不可用，按字符数兜底计数：{}", exc)
        return max(1, len(text) // 4)


def count_message(message: dict[str, Any], model: str) -> int:
    """统计一条对话消息的 token 量（内容 + 工具调用参数都计入）。"""
    parts: list[str] = [str(message.get("role", ""))]
    content = message.get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text", "")))
    for call in message.get("tool_calls", []) or []:
        func = call.get("function", {})
        parts.append(str(func.get("name", "")))
        parts.append(str(func.get("arguments", "")))
    if message.get("thinking"):
        parts.append(str(message["thinking"]))
    return count_tokens("\n".join(parts), model)


def truncate_history(
    messages: Sequence[dict[str, Any]], model: str, context_limit: int
) -> list[dict[str, Any]]:
    """超出上下文上限时，保留系统消息，从最旧开始丢弃普通历史消息。

    tool 结果消息与其调用一并丢弃，避免出现悬空的 tool_call_id。
    """
    total = sum(count_message(m, model) for m in messages)
    if total <= context_limit:
        return list(messages)

    system_msgs = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    kept: list[dict[str, Any]] = []
    # 从最新的一条往回留，直到再加一条就超上限为止
    for message in reversed(rest):
        candidate = [message, *kept]
        if sum(count_message(m, model) for m in candidate) > context_limit:
            break
        kept = candidate
    # 丢弃被截断区间里悬空的 tool 消息：tool 必须能在 kept 里找到对应 assistant 调用
    kept_ids = {
        call.get("id")
        for m in kept
        for call in m.get("tool_calls", []) or []
    }
    kept = [m for m in kept if m.get("role") != "tool" or m.get("tool_call_id") in kept_ids]
    return system_msgs + kept
