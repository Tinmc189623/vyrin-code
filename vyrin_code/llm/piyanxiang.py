"""Piyanxiang Message V1.2 协议（SOAP 1.2 XML）报文构造与解析辅助。

负责内部消息到 prompt_stack XML 的映射、工具/搜索/资源调用与参数 args 片段互转、
Envelope 拼装，以及响应侧 PiyanResponse / PiyanChunk 的字段提取。
HTTP 收发与通道选择由客户端承担。
"""

from __future__ import annotations

import re
import uuid
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from typing import Any, Sequence

import orjson

from ..config import AppConfig

# SOAP 1.2 信封命名空间
SOAP_NS = "http://www.w3.org/2003/05/soap-envelope"
# 协议约定的请求/响应 MIME
CONTENT_TYPE = "application/soap+xml; charset=utf-8"
ACCEPT = "application/soap+xml"


# XML 1.0 非法控制字符：保留 tab(0x09)、LF(0x0A)、CR(0x0D)，其余控制字符剔除。
_ILLEGAL_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _sanitize_text(value: Any) -> str:
    """剔除 XML 1.0 不允许的控制字符（ESC、响铃、垂直制表等），避免报文不被良构解析。"""
    return _ILLEGAL_CONTROL_RE.sub(" ", str(value))


def _cdata(text: Any) -> str:
    """把文本安全包进 CDATA；遇到 ]]> 时拆成相邻 CDATA 片段。"""
    parts = _sanitize_text(text).split("]]>")
    return "<![CDATA[" + "]]><![CDATA[".join(parts) + "]]>"


def _scalar(value: Any) -> str:
    """标量转文本：布尔转小写字面量，其余转字符串并净化非法控制字符。"""
    if isinstance(value, bool):
        return "true" if value else "false"
    return _sanitize_text(value)


def _safe_name(key: str) -> str:
    """把参数键名规整成合法 XML 元素名：非法字符替换为下划线，数字开头补前缀。"""
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", str(key))
    if name and name[0].isdigit():
        name = "_" + name
    return name or "arg"


def _args_elem(key: str, value: Any) -> str:
    """递归把单个参数值渲染成 XML 元素；dict/list 展开为子节点。"""
    tag = _safe_name(key)
    if isinstance(value, dict):
        inner = "".join(_args_elem(k, v) for k, v in value.items())
        return f"<{tag}>{inner}</{tag}>"
    if isinstance(value, list):
        inner = "".join(_args_elem("item", v) for v in value)
        return f"<{tag}>{inner}</{tag}>"
    return f"<{tag}>{escape(_scalar(value))}</{tag}>"


def args_to_xml(args: dict[str, Any]) -> str:
    """参数 dict 转成以 <args> 为根的 XML 片段，供 tool_args / resource_args CDATA 承载。"""
    if not args:
        return "<args/>"
    inner = "".join(_args_elem(k, v) for k, v in args.items())
    return f"<args>{inner}</args>"


def _coerce_leaf(text: str) -> Any:
    """叶子文本规整成布尔、整数、浮点或原字符串。"""
    v = (text or "").strip()
    if v == "":
        return ""
    if v == "true":
        return True
    if v == "false":
        return False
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


def _node_to_python(node: ET.Element) -> Any:
    """递归把 XML 节点转回 Python 结构：有子节点转 dict，叶子取文本并规整类型。"""
    children = list(node)
    if not children:
        return _coerce_leaf(node.text or "")
    result: dict[str, Any] = {}
    for child in children:
        result[child.tag] = _node_to_python(child)
    return result


def xml_to_args(xml_text: str) -> dict[str, Any]:
    """解析参数片段回 dict；兼容 JSON 字符串与 <args> XML 片段，失败或为空返回空 dict。"""
    if not xml_text or not xml_text.strip():
        return {}
    text = xml_text.strip()
    try:
        parsed = orjson.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except orjson.JSONDecodeError:
        pass
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return {}
    parsed = _node_to_python(root)
    return parsed if isinstance(parsed, dict) else {}


# 结构化调用参数容器的常见标签名，按优先级依次尝试匹配。
_ARG_CONTAINERS = ("tool_args", "arguments", "args", "tool_input", "input", "tool_arguments")


def _child_text(node: ET.Element, *tags: str) -> str:
    """按标签名顺序取首个非空子节点文本。"""
    for tag in tags:
        el = node.find(tag)
        if el is not None and el.text:
            return el.text
    return ""


def _element_to_args(node: ET.Element | None) -> dict[str, Any]:
    """从 tool_args / resource_args 元素提取参数：优先子元素，退回到节点文本片段。"""
    if node is None:
        return {}
    if list(node):
        parsed = _node_to_python(node)
        return parsed if isinstance(parsed, dict) else {}
    return xml_to_args(node.text or "")


def _load_args(value: Any) -> dict[str, Any]:
    """arguments 可能是 dict 或 JSON 字符串；统一解析成 dict，失败内容包进 _raw。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = orjson.loads(value)
            return parsed if isinstance(parsed, dict) else {"_raw": value}
        except orjson.JSONDecodeError:
            return {"_raw": value}
    return {}


def _render_tool_call(call: dict[str, Any]) -> str:
    """把 assistant 消息里的单个工具调用渲染成 tool_call XML 节点。"""
    func = call.get("function", {})
    name = str(func.get("name", ""))
    tool_id = str(call.get("id", ""))
    arguments = _load_args(func.get("arguments"))
    args_fragment = args_to_xml(arguments)
    return (
        "<tool_call>"
        f"<tool_name>{escape(name)}</tool_name>"
        f"<tool_id>{escape(tool_id)}</tool_id>"
        f"<tool_args>{_cdata(args_fragment)}</tool_args>"
        "</tool_call>"
    )


def _render_search_call(call: dict[str, Any]) -> str:
    """把 assistant 消息里的单次联网搜索调用渲染成 search_call XML 节点。"""
    search_id = str(call.get("search_id", ""))
    query = str(call.get("query", ""))
    result_count = call.get("result_count")
    parts = [
        "<search_call>",
        f"<search_id>{escape(search_id)}</search_id>",
        f"<query>{_cdata(query)}</query>",
    ]
    if result_count is not None:
        parts.append(f"<result_count>{escape(_scalar(result_count))}</result_count>")
    parts.append("</search_call>")
    return "".join(parts)


def _render_resource_call(call: dict[str, Any]) -> str:
    """把 assistant 消息里的 MCP 资源调用渲染成 resource_call XML 节点。"""
    mcp_server = str(call.get("mcp_server", ""))
    resource_uri = str(call.get("resource_uri", ""))
    action = str(call.get("action", "read"))
    resource_args = call.get("resource_args") or {}
    args_fragment = args_to_xml(resource_args) if isinstance(resource_args, dict) else str(resource_args)
    return (
        "<resource_call>"
        f"<mcp_server>{escape(mcp_server)}</mcp_server>"
        f"<resource_uri>{escape(resource_uri)}</resource_uri>"
        f"<action>{escape(action)}</action>"
        f"<resource_args>{_cdata(args_fragment)}</resource_args>"
        "</resource_call>"
    )


def _render_prompt(message: dict[str, Any]) -> str:
    """把单条内部消息渲染成 prompt 节点；tool/search 结果回传携带对应标识。"""
    role = str(message.get("role", ""))
    content = str(message.get("content", ""))
    body = [f"<content>{_cdata(content)}</content>"]

    if role == "assistant":
        thinking = message.get("thinking")
        if thinking:
            body.append(f"<thinking>{_cdata(thinking)}</thinking>")
        for call in message.get("tool_calls", []) or []:
            body.append(_render_tool_call(call))
        for call in message.get("search_calls", []) or []:
            body.append(_render_search_call(call))
        for call in message.get("resource_calls", []) or []:
            body.append(_render_resource_call(call))
    elif role == "tool":
        tool_id = str(message.get("tool_call_id", ""))
        body.append(f"<tool_id>{escape(tool_id)}</tool_id>")
    elif role == "search":
        search_id = str(message.get("search_id", ""))
        if search_id:
            body.append(f"<search_id>{escape(search_id)}</search_id>")

    inner = "\n".join(body)
    return f'<prompt role="{escape(role)}">\n{inner}\n</prompt>'


def build_prompt_stack(messages: Sequence[dict[str, Any]]) -> str:
    """把内部消息序列拼成 prompt_stack 节点集合。"""
    prompts = [_render_prompt(msg) for msg in messages]
    return "\n".join(prompts)


def _schema_input_xml(parameters: dict[str, Any]) -> str:
    """把 JSON Schema 的 parameters 转成协议 input_schema XML 片段（参数名/类型/必填/描述）。"""
    props = (parameters or {}).get("properties") or {}
    required = set((parameters or {}).get("required") or [])
    lines = ["<params>"]
    for pname, pschema in props.items():
        ptype = str(pschema.get("type", "any"))
        pdesc = str(pschema.get("description", ""))
        req = "true" if pname in required else "false"
        lines.append(
            f'<param name="{escape(pname)}" type="{escape(ptype)}" required="{req}">'
            f"{escape(pdesc)}</param>"
        )
    lines.append("</params>")
    return "".join(lines)


def _tools_xml(tools: list[dict[str, Any]] | None) -> str:
    """把 function schema 清单转成 control/tools 节点 XML，供模型按入参方案填参。"""
    if not tools:
        return ""
    parts = ["<tools>"]
    for item in tools:
        func = item.get("function") or item
        name = str(func.get("name", ""))
        if not name:
            continue
        desc = str(func.get("description", ""))
        parameters = func.get("parameters") or {}
        input_xml = _schema_input_xml(parameters)
        parts.append("<tool>")
        parts.append("<type>function</type>")
        parts.append(f"<name>{escape(name)}</name>")
        parts.append(f"<description>{_cdata(desc)}</description>")
        parts.append(f"<input_schema>{_cdata(input_xml)}</input_schema>")
        parts.append("<strict>true</strict>")
        parts.append("</tool>")
    parts.append("</tools>")
    return "".join(parts)


def build_envelope(
    config: AppConfig,
    messages: Sequence[dict[str, Any]],
    stream: bool,
    tools: list[dict[str, Any]] | None = None,
) -> str:
    """拼装完整 SOAP 1.2 Envelope：Header 元数据 + Body 内 PiyanRequest。"""
    gen = config.generation
    temp = gen.temperature if gen.temperature is not None else 0.7
    channel = "sse" if stream else "http2"
    message_id = uuid.uuid4().hex
    trace_id = uuid.uuid4().hex

    header = [
        f"<message_id>{escape(message_id)}</message_id>",
        f"<trace_id>{escape(trace_id)}</trace_id>",
        f"<channel>{escape(channel)}</channel>",
        f"<stream>{'true' if stream else 'false'}</stream>",
    ]
    if config.protocol.api_key.strip():
        header.insert(1, f"<auth_token>{escape(config.protocol.api_key)}</auth_token>")

    prompt_stack = build_prompt_stack(messages)
    tools_node = _tools_xml(tools)

    control_parts = [
        "<control>",
        f"<temp>{escape(_scalar(temp))}</temp>",
        f"<max_tokens>{gen.max_tokens}</max_tokens>",
        f"<enable_stream>{'true' if stream else 'false'}</enable_stream>",
        "<enable_search>false</enable_search>",
    ]
    if tools_node:
        control_parts.append(tools_node)
    if gen.thinking_enabled is not None:
        control_parts.append(
            f"<enable_thinking>{'true' if gen.thinking_enabled else 'false'}</enable_thinking>"
        )
    if gen.thinking_effort is not None:
        control_parts.append(f"<reasoning_effort>{escape(gen.thinking_effort)}</reasoning_effort>")
    control_parts.append(f"<channel_hint>{escape(channel)}</channel_hint>")
    control_parts.append("</control>")
    control = "".join(control_parts)

    return (
        f'<soap:Envelope xmlns:soap="{SOAP_NS}">'
        f"<soap:Header>\n" + "\n".join(header) + "\n</soap:Header>"
        "<soap:Body>"
        "<PiyanRequest>"
        f"<model>{escape(config.protocol.model)}</model>"
        f"{control}"
        f"<prompt_stack>\n{prompt_stack}\n</prompt_stack>"
        "</PiyanRequest>"
        "</soap:Body>"
        "</soap:Envelope>"
    )


def _parse_tool_call(node: ET.Element) -> dict[str, Any] | None:
    """从 tool_call 节点解析出调用字典；缺工具名时返回 None。"""
    name = _child_text(node, "tool_name", "name")
    if not name:
        return None
    tool_id = _child_text(node, "tool_id", "id")
    args_el: ET.Element | None = None
    for tag in _ARG_CONTAINERS:
        args_el = node.find(tag)
        if args_el is not None:
            break
    if args_el is None:
        # 无显式参数容器：整节点子元素即参数，剔除工具命名字段。
        arguments = _element_to_args(node)
        arguments.pop("tool_name", None)
        arguments.pop("tool_id", None)
    else:
        arguments = _element_to_args(args_el)
    raw_arguments = args_to_xml(arguments)
    entry: dict[str, Any] = {
        "id": tool_id,
        "name": name,
        "arguments": arguments,
        "raw_arguments": raw_arguments,
    }
    partial_el = node.find("tool_args_partial")
    if partial_el is not None and partial_el.text:
        entry["_args_partial"] = partial_el.text
        seq_el = node.find("seq")
        if seq_el is not None and seq_el.text:
            entry["_seq"] = seq_el.text
    return entry


def _parse_tool_use(node: ET.Element) -> dict[str, Any] | None:
    """解析等价节点 tool_use：字段 id / name / input，input 承载入参。"""
    name = _child_text(node, "name", "tool_name")
    if not name:
        return None
    tool_id = _child_text(node, "id", "tool_id")
    input_el: ET.Element | None = None
    for tag in ("input", "arguments", "args", "tool_args"):
        input_el = node.find(tag)
        if input_el is not None:
            break
    if input_el is None:
        arguments = _element_to_args(node)
        for drop in ("id", "name"):
            arguments.pop(drop, None)
    else:
        arguments = _element_to_args(input_el)
    raw_arguments = args_to_xml(arguments)
    return {"id": tool_id, "name": name, "arguments": arguments, "raw_arguments": raw_arguments}


def _extract_tool_calls(container: ET.Element) -> list[dict[str, Any]]:
    """从响应节点容器内递归收集工具调用（tool_call 与等价 tool_use 两种形态）。"""
    calls: list[dict[str, Any]] = []
    for node in container.iter("tool_call"):
        parsed = _parse_tool_call(node)
        if parsed is not None:
            calls.append(parsed)
    for node in container.iter("tool_use"):
        parsed = _parse_tool_use(node)
        if parsed is not None:
            calls.append(parsed)
    return calls


def _parse_search_call(node: ET.Element) -> dict[str, Any]:
    """从 search_call 节点解析搜索调用：search_id / query / result_count。"""
    sid_el = node.find("search_id")
    query_el = node.find("query")
    count_el = node.find("result_count")
    result_count: int | None = None
    if count_el is not None and count_el.text and count_el.text.isdigit():
        result_count = int(count_el.text)
    return {
        "search_id": sid_el.text if sid_el is not None and sid_el.text else "",
        "query": query_el.text if query_el is not None and query_el.text else "",
        "result_count": result_count,
    }


def _parse_resource_call(node: ET.Element) -> dict[str, Any]:
    """从 resource_call 节点解析 MCP 资源调用：服务名 / 定位符 / 操作 / 参数。"""
    def _text(tag: str) -> str:
        el = node.find(tag)
        return el.text if el is not None and el.text else ""

    args_el: ET.Element | None = None
    for tag in ("resource_args", "arguments", "args", "resource_arguments"):
        args_el = node.find(tag)
        if args_el is not None:
            break
    resource_args = _element_to_args(args_el)
    return {
        "mcp_server": _text("mcp_server"),
        "resource_uri": _text("resource_uri"),
        "action": _text("action"),
        "resource_args": resource_args,
    }


def parse_response(body: str) -> dict[str, Any]:
    """解析 PiyanResponse 或 PiyanChunk 报文，返回 content、tool_calls、search_calls、resource_calls、thinking、status、isEnd。

    解析结果字段：
    - content: 文本/代码分片聚合
    - tool_calls: ToolCall 列表
    - search_calls: 联网搜索调用列表
    - resource_calls: MCP 资源调用列表
    - thinking: 思考过程分片文本
    - status: 响应状态（success/tool_call/search_call/resource_call），缺省空串
    - is_end: 是否末帧
    """
    result: dict[str, Any] = {
        "content": "",
        "tool_calls": [],
        "search_calls": [],
        "resource_calls": [],
        "thinking": None,
        "status": "",
        "is_end": False,
    }
    if not body or not body.strip():
        return result
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return result

    # 兼容 Envelope 包裹：有 Body 取 Body 下业务根，裸报文直接用 root
    body_node = root.find("soap:Body", {"soap": SOAP_NS})
    if body_node is not None and list(body_node):
        business = next(iter(body_node))
    else:
        business = root

    # SSE 独立事件帧：根标签本身就是调用节点（PiyanToolCall / PiyanSearchCall / PiyanResource）
    if business.tag == "PiyanToolCall":
        parsed = _parse_tool_call(business)
        if parsed is not None:
            result["tool_calls"].append(parsed)
        return result
    if business.tag == "PiyanToolUse":
        parsed = _parse_tool_use(business)
        if parsed is not None:
            result["tool_calls"].append(parsed)
        return result
    if business.tag == "PiyanSearchCall":
        result["search_calls"].append(_parse_search_call(business))
        return result
    if business.tag == "PiyanResource":
        result["resource_calls"].append(_parse_resource_call(business))
        return result

    content_el = business.find("content")
    if content_el is None:
        content_el = business.find("fragment")
    if content_el is not None and content_el.text:
        result["content"] = content_el.text

    thinking_el = business.find("thinking")
    if thinking_el is not None and thinking_el.text:
        result["thinking"] = thinking_el.text

    status_el = business.find("status")
    if status_el is not None and status_el.text:
        result["status"] = status_el.text

    result["tool_calls"] = _extract_tool_calls(business)

    for node in business.iter("search_call"):
        result["search_calls"].append(_parse_search_call(node))
    for node in business.iter("resource_call"):
        result["resource_calls"].append(_parse_resource_call(node))

    is_end_el = business.find("isEnd")
    if is_end_el is not None and is_end_el.text:
        result["is_end"] = is_end_el.text.strip().lower() == "true"

    return result


def is_fault(body: str) -> bool:
    """判断响应体是否为 soap:Fault 或携带 PiyanError 业务错误。"""
    if not body or not body.strip():
        return False
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return False
    if root.find(".//soap:Fault", {"soap": SOAP_NS}) is not None:
        return True
    return root.find(".//PiyanError") is not None


def parse_fault(body: str) -> tuple[str, str]:
    """从 soap:Fault 或 PiyanError 提取业务错误码与描述；识别不到返回空码。"""
    if not body or not body.strip():
        return "", ""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return "", body[:500]

    detail = root.find(".//PiyanError")
    if detail is not None:
        code_el = detail.find("code")
        msg_el = detail.find("message")
        code = code_el.text if code_el is not None and code_el.text else ""
        message = msg_el.text if msg_el is not None and msg_el.text else ""
        return code, message

    subcode = root.find(".//soap:Subcode/soap:Value", {"soap": SOAP_NS})
    reason = root.find(".//soap:Reason/soap:Text", {"soap": SOAP_NS})
    code = subcode.text if subcode is not None and subcode.text else ""
    message = reason.text if reason is not None and reason.text else ""
    return code, message
