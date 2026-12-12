"""分层上下文压缩：每轮调用前依次跑限额折叠、微压缩、思考块裁剪、轻量裁剪，超阈值再做 LLM 摘要。

压缩层级：
1. BudgetReduction：超大工具输出折叠为占位，豁免工具保留完整结果；
2. MicroCompact：保护最近若干轮，更早轮次的工具结果压成引用，尽量保留稳定前缀；
3. Snip：仍超预算时从最旧轮次整段裁剪，清理悬空的 tool 消息；
4. thinking 裁剪：assistant 思考块只保留指定数量；
5. AutoCompact：前几步后仍超阈值，调 LLM 生成结构化摘要替换旧历史。
"""

from __future__ import annotations

from typing import Any, Sequence

from loguru import logger

from ..config import AppConfig
from ..llm.client import LLMClient
from ..tools.base import ToolRegistry
from ..utils.tokenize import count_message


def _split_turns(
    messages: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    """分离 system 消息与按 user 起点切分的对话轮次。"""
    system_msgs: list[dict[str, Any]] = []
    turns: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "system":
            system_msgs.append(msg)
            continue
        if msg.get("role") == "user":
            if current:
                turns.append(current)
            current = [msg]
        else:
            current.append(msg)
    if current:
        turns.append(current)
    return system_msgs, turns


def _fold_output(content: str, limit: int) -> str:
    """超长输出折叠：保留头尾，标注被省略的字符数，需要时可重新读取。"""
    if len(content) <= limit:
        return content
    half = limit // 2
    head = content[:half]
    tail = content[-half:]
    omitted = len(content) - limit
    return f"{head}\n……（中间省略 {omitted} 字符，需要时重新读取）……\n{tail}"


def _serialize(messages: Sequence[dict[str, Any]]) -> str:
    """把历史消息拼成可读文本，供摘要模型阅读。"""
    lines: list[str] = []
    for msg in messages:
        role = msg.get("role", "")
        content = msg.get("content", "")
        if role == "assistant":
            calls = msg.get("tool_calls") or []
            call_text = "、".join(
                f"{c.get('function', {}).get('name', '')}" for c in calls
            )
            lines.append(f"[assistant] {content}")
            if call_text:
                lines.append(f"[assistant 调用工具] {call_text}")
        elif role == "tool":
            lines.append(f"[tool {msg.get('name', '')}] {content}")
        else:
            lines.append(f"[{role}] {content}")
    return "\n".join(lines)


def reduce_budget(
    messages: Sequence[dict[str, Any]],
    config: AppConfig,
    registry: ToolRegistry,
) -> list[dict[str, Any]]:
    """第一层：限额折叠超大工具输出；豁免工具原样保留。"""
    limit = config.generation.tool_output_limit
    out: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") != "tool":
            out.append(msg)
            continue
        tool = registry.get(msg.get("name", ""))
        if tool is not None and tool.preserve_output:
            out.append(msg)
            continue
        folded = _fold_output(str(msg.get("content", "")), limit)
        out.append({**msg, "content": folded})
    return out


def micro_compact(messages: Sequence[dict[str, Any]], config: AppConfig) -> list[dict[str, Any]]:
    """第二层：保护最近若干轮；更早轮次的工具结果压成一行引用，保留消息骨架。"""
    keep = config.generation.keep_recent_rounds
    system_msgs, turns = _split_turns(messages)
    compacted: list[list[dict[str, Any]]] = []
    for idx, turn in enumerate(turns):
        if keep > 0 and idx >= len(turns) - keep:
            compacted.append(turn)
            continue
        folded_turn: list[dict[str, Any]] = []
        for msg in turn:
            if msg.get("role") != "tool":
                folded_turn.append(msg)
                continue
            content = str(msg.get("content", ""))
            size = len(content)
            first_line = next((ln.strip() for ln in content.splitlines() if ln.strip()), "")
            first_line = first_line[:120]
            hint = f"首行：{first_line}" if first_line else "无正文"
            folded_turn.append(
                {
                    **msg,
                    "content": f"[工具结果已折叠：{msg.get('name', '')}；原 {size} 字符，{hint}；需要时重新读取]",
                }
            )
        compacted.append(folded_turn)
    return system_msgs + [msg for turn in compacted for msg in turn]


def trim_thinking(messages: Sequence[dict[str, Any]], config: AppConfig) -> list[dict[str, Any]]:
    """第四层：assistant 思考块只保留最近指定数量，更早的思考块移除。"""
    keep = config.generation.keep_thinking_blocks
    thinking_idx = [
        i for i, msg in enumerate(messages)
        if msg.get("role") == "assistant" and msg.get("thinking")
    ]
    if keep < 1:
        drop = set(thinking_idx)
    else:
        drop = set(thinking_idx[:-keep])
    out: list[dict[str, Any]] = []
    for i, msg in enumerate(messages):
        if i in drop:
            out.append({k: v for k, v in msg.items() if k != "thinking"})
        else:
            out.append(msg)
    return out


def snip_history(messages: Sequence[dict[str, Any]], config: AppConfig) -> list[dict[str, Any]]:
    """第三层：仍超预算时从最旧轮次整段裁剪，保留 system 与最近可放下的轮次。"""
    limit = config.generation.usable_history_tokens()
    model = config.protocol.model
    system_msgs, turns = _split_turns(messages)

    kept: list[list[dict[str, Any]]] = []
    for turn in reversed(turns):
        candidate = turn + [msg for t in kept for msg in t]
        projected = sum(count_message(m, model) for m in system_msgs + candidate)
        if projected > limit:
            break
        kept.insert(0, turn)

    kept_ids = {
        call.get("id")
        for t in kept
        for msg in t
        for call in msg.get("tool_calls", []) or []
    }
    result: list[dict[str, Any]] = list(system_msgs)
    for turn in kept:
        for msg in turn:
            if msg.get("role") == "tool" and msg.get("tool_call_id") not in kept_ids:
                continue
            result.append(msg)
    return result


_SUMMARY_PREFIX = "## 会话摘要"

_SUMMARY_PROMPT = (
    "你是会话摘要器。下面这段对话将被摘要替换，后续只凭这份摘要和最近几轮原文继续工作。"
    "按下面结构输出，不要展开无关细节：\n"
    "1. 用户原始指令：逐字保留用户提出的任务要求、约束与偏好，关键指令不要改写或概括。\n"
    "2. 已完成的任务与结论：做了什么、得出什么结论，附关键文件/目录路径与命令结果要点。\n"
    "3. 待办与未决问题：还没做的事、报错或卡住的点。\n"
    "4. 有效约束与偏好：用户明确要求、项目约定、不可触碰的边界。\n"
    "5. 工具调用要点：关键工具动作与产物路径。\n"
    "信息缺失的小节标注“无”。"
)


def _is_summary(msg: dict[str, Any]) -> bool:
    """判断是否为上一轮压缩留下的摘要消息。"""
    return msg.get("role") == "user" and str(msg.get("content", "")).startswith(_SUMMARY_PREFIX)


async def auto_compact(
    messages: Sequence[dict[str, Any]],
    config: AppConfig,
    client: LLMClient,
    focus: str | None = None,
) -> list[dict[str, Any]]:
    """调 LLM 生成结构化摘要替换旧历史；旧摘要并入累积，保留最近若干轮原文与全部 system 消息。"""
    system_msgs = [m for m in messages if m.get("role") == "system"]
    history = [m for m in messages if m.get("role") != "system"]

    # 并入上一轮摘要，避免再次压缩时丢掉早期结论与约束
    prior_summary = ""
    fresh: list[dict[str, Any]] = []
    for msg in history:
        if _is_summary(msg):
            prior_summary = str(msg.get("content", ""))
        else:
            fresh.append(msg)

    focus_line = f"\n聚焦指令：{focus}" if focus else ""
    prior_line = f"已有摘要（保留其中仍有效的结论、路径与约束）：\n{prior_summary}\n" if prior_summary else ""
    summary_messages = [
        {"role": "system", "content": _SUMMARY_PROMPT},
        {"role": "user", "content": f"{prior_line}对话记录：\n{_serialize(fresh)}{focus_line}"},
    ]

    result = await client.chat(summary_messages, tools=[], on_token=None)
    summary = result.content.strip() or "（摘要生成失败，保留近期对话）"
    logger.info("会话摘要已生成，{} 字符", len(summary))

    keep = config.generation.keep_recent_rounds
    _, turns = _split_turns(messages)
    recent = turns[-keep:] if keep > 0 else []
    recent_msgs = [
        msg for turn in recent for msg in turn if not _is_summary(msg)
    ]

    summary_msg = {"role": "user", "content": f"{_SUMMARY_PREFIX}\n{summary}"}
    return [*system_msgs, summary_msg, *recent_msgs]


def prepare_context(
    messages: Sequence[dict[str, Any]],
    config: AppConfig,
    registry: ToolRegistry,
) -> list[dict[str, Any]]:
    """依次跑前四层压缩，返回可直接发给模型的历史。"""
    reduced = reduce_budget(messages, config, registry)
    compacted = micro_compact(reduced, config)
    trimmed = trim_thinking(compacted, config)
    return snip_history(trimmed, config)


def needs_compact(messages: Sequence[dict[str, Any]], config: AppConfig) -> bool:
    """判断当前历史占用是否达到自动摘要阈值（阈值由配置层独立给出）。"""
    total = sum(count_message(m, config.protocol.model) for m in messages)
    return total >= config.generation.compact_budget()
