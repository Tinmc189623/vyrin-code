"""从模型正文兜底提取工具调用。

结构化 tool_call 缺失时，扫描回复里两类片段并映射成已注册工具的 ToolCall：

- 围栏代码块包裹的 JSON 调用片段；
- 上游伪 XML 内联标签：seed:tool_call / function / parameter 形式。

仅采纳工具名能在注册表命中的调用，避免把解释性文本误判为工具请求。
伪 XML 标签解析后会从正文整体剥离，不随自然语言一起渲染或写回历史。
"""

from __future__ import annotations

import html
import re
from typing import Any

import orjson

from ..llm.types import ToolCall
from ..tools.base import ToolRegistry

_FENCE_RE = re.compile(r"```(?:[\w+-]+)?\n?(.*?)```", re.DOTALL)

# 兼容 seed:tool_call / tool_call / tool 三种包裹标签，开闭成对出现。
_INLINE_BLOCK_RE = re.compile(
    r"<(?:seed:tool_call|tool_call|tool)\b[^>]*>(.*?)</(?:seed:tool_call|tool_call|tool)>",
    re.DOTALL,
)
_FUNCTION_RE = re.compile(r"<function\b([^>]*)>", re.DOTALL)

# 闭合标签用拼接构造，避免源码里出现成对完整标签字面量被内容管道剥离。
_PARAM_CLOSE = "</" + "parameter>"
_FUNC_CLOSE = "</" + "function>"
_PARAM_RE = re.compile(r"<parameter\b([^>]*)>(.*?)" + _PARAM_CLOSE, re.DOTALL)
_SELF_PARAM_RE = re.compile(r"<parameter\b([^>]*)/>", re.DOTALL)
_CHILD_TAG_RE = re.compile(r"<([A-Za-z_][\w.-]*)\b([^>]*)>(.*?)</\1>", re.DOTALL)
_ATTR_RE = re.compile(r'(\w+)\s*=\s*"([^"]*)"')
_NAME_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def clean_tool_name(raw: Any) -> str:
    """从残缺标签/属性片段里提取合法工具名标识符；提取不到返回空串。

    模型偶尔把伪 XML 属性尾巴（如 `list_directory" string="true`）混进工具名，
    这里只取开头首个标识符片段，引号、空白、属性一律丢弃。
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    m = _NAME_TOKEN.search(text)
    return m.group(0) if m else ""


def _unescape(value: str) -> str:
    """还原 XML/HTML 实体转义。"""
    return html.unescape(value or "")


def _coerce_scalar(value: str) -> Any:
    """把标签内的标量文本规整成整数、浮点数或原字符串。"""
    v = value.strip()
    if v == "":
        return ""
    if re.fullmatch(r"-?\d+", v):
        try:
            return int(v)
        except ValueError:
            return v
    if re.fullmatch(r"-?\d+\.\d+", v):
        try:
            return float(v)
        except ValueError:
            return v
    return v


def _attrs(tag: str) -> dict[str, str]:
    """提取标签内 key="value" 属性并做实体还原。"""
    return {m.group(1): _unescape(m.group(2)) for m in _ATTR_RE.finditer(tag)}


def _coerce_arguments(raw: Any) -> dict[str, Any]:
    """把参数值规整成 dict：字符串尝试 JSON 解析，非 dict 回退空 dict。"""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = orjson.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except orjson.JSONDecodeError:
            return {}
    return {}


def _normalize_call(obj: dict[str, Any]) -> ToolCall | None:
    """把一条 JSON 调用字典规整成 ToolCall；缺工具名返回 None。"""
    name = obj.get("name") or obj.get("tool") or obj.get("tool_name")
    func = obj.get("function")
    if not name and isinstance(func, dict):
        name = func.get("name")
    name = clean_tool_name(name)
    if not name:
        return None

    raw_args = obj.get("arguments") or obj.get("args") or obj.get("input")
    if raw_args is None and isinstance(func, dict):
        raw_args = func.get("arguments")
    arguments = _coerce_arguments(raw_args)
    raw_arguments = orjson.dumps(arguments).decode("utf-8")
    return ToolCall(
        id=f"fallback-{name}",
        name=str(name),
        arguments=arguments,
        raw_arguments=raw_arguments,
    )


def _parse_inline_block(block: str) -> ToolCall | None:
    """解析单个伪 XML 内联调用块；缺工具名返回 None。"""
    func_match = _FUNCTION_RE.search(block)
    attrs: dict[str, str] = _attrs(func_match.group(1)) if func_match else {}
    name = attrs.get("name") or attrs.get("tool") or attrs.get("tool_name")

    if not name:
        first = block.split(_FUNC_CLOSE, 1)[0]
        first = re.sub(r"<[^>]+>", "", first).strip()
        name = first or None

    name = clean_tool_name(name)
    if not name:
        return None

    arguments: dict[str, Any] = {}

    def _put(key: str, val: str) -> None:
        if key and key not in ("name", "tool", "tool_name"):
            arguments.setdefault(key, _coerce_scalar(_unescape(val)))
    for pm in _PARAM_RE.finditer(block):
        p_attrs = _attrs(pm.group(1))
        key = p_attrs.get("name") or p_attrs.get("key")
        if not key:
            continue
        arguments[key] = _coerce_scalar(_unescape(pm.group(2)))

    # 自闭合属性参数
    for pm in _SELF_PARAM_RE.finditer(block):
        for k, v in _attrs(pm.group(1)).items():
            _put(k, v)

    # 块内直接子标签参数
    for cm in _CHILD_TAG_RE.finditer(block):
        if cm.group(1) in ("function", "parameter"):
            continue
        _put(cm.group(1), cm.group(3))

    for key, val in attrs.items():
        _put(key, val)

    raw_arguments = orjson.dumps(arguments).decode("utf-8")
    return ToolCall(
        id=f"fallback-{name}",
        name=str(name),
        arguments=arguments,
        raw_arguments=raw_arguments,
    )


def parse_inline_tool_calls(
    content: str, registry: ToolRegistry
) -> tuple[list[ToolCall], str]:
    """解析正文内联 JSON 与伪 XML 标签工具调用。

    返回 (调用列表, 剥离伪 XML 标签后的正文)；JSON 围栏块保留在正文中，
    仅剥离伪 XML 调用标签，避免标签残片渲染给用户或写回历史。
    """
    calls: list[ToolCall] = []
    seen: set[str] = set()
    cleaned = content or ""

    def _admit(call: ToolCall | None) -> None:
        if call is None or registry.get(call.name) is None:
            return
        if call.name in seen:
            return
        seen.add(call.name)
        calls.append(call)

    for match in _FENCE_RE.finditer(cleaned):
        block = match.group(1).strip()
        if not block:
            continue
        try:
            data = orjson.loads(block)
        except orjson.JSONDecodeError:
            continue
        items = data if isinstance(data, list) else [data]
        for item in items:
            if isinstance(item, dict):
                _admit(_normalize_call(item))

    for match in _INLINE_BLOCK_RE.finditer(cleaned):
        _admit(_parse_inline_block(match.group(1)))
    cleaned = _INLINE_BLOCK_RE.sub("", cleaned)

    return calls, cleaned
