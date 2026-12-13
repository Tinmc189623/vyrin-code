"""Agent 主循环：对话 -> 工具调用 -> 结果回灌，直到模型不再请求工具。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import orjson
from loguru import logger

from ..config import AppConfig
from ..context import load_global_docs, load_project_docs
from ..llm.client import ChatResult, LLMClient, ToolCall
from ..memory import load_memory
from ..skills import Skill, discover
from ..tools.base import ToolRegistry
from ..ui.renderer import TerminalUI, MAX_RAW_TITLE_LEN
from .compact import auto_compact, needs_compact, prepare_context
from .permissions import PermissionManager
from .tool_parse import clean_tool_name, parse_inline_tool_calls


@dataclass(slots=True)
class ReviewVerdict:
    """模型风险分级结论：low / medium / high / unclear，附理由原文。"""

    level: str
    reason: str


def _skills_block(skills: list[Skill]) -> str:
    """拼出系统提示里的可用技能清单，供模型按需读取正文。"""
    lines = ["## 可用技能", "下列技能可按需调用 read_skill 读取正文后再执行："]
    for skill in skills:
        desc = skill.description or "（无简介）"
        lines.append(f"- {skill.name} [{skill.source}]：{desc}")
    return "\n".join(lines)


def _tools_block(registry: ToolRegistry) -> str:
    """拼出系统提示里的内置工具清单（名称、用途、参数）。

    Piyanxiang 协议不在请求报文里下发 tools 字段，可用能力由 system 消息告知模型，
    因此这里把注册表内全部工具的名称、用途与入参渲染成清单。
    """
    lines = [
        "## 可用工具",
        "需要查看目录、读写文件、检索代码、执行命令时，按下面的工具名与参数发起工具调用，不要只在回复里复述命令：",
    ]
    for tool in registry.all_tools():
        params = tool.parameters.get("properties") or {}
        param_parts: list[str] = []
        for pname, pschema in params.items():
            ptype = pschema.get("type", "any")
            pdesc = pschema.get("description", "")
            param_parts.append(f"{pname}（{ptype}）{pdesc}".strip())
        param_text = "；".join(param_parts)
        suffix = f" 参数：{param_text}" if param_text else ""
        lines.append(f"- {tool.name}：{tool.description}{suffix}")
    return "\n".join(lines)


class AgentSession:
    """一轮轮推进的会话状态机，持有完整消息历史。"""

    def __init__(
        self,
        config: AppConfig,
        registry: ToolRegistry,
        client: LLMClient,
        ui: TerminalUI,
        mcp_context: str = "",
    ) -> None:
        self.config = config
        self.registry = registry
        self.client = client
        self.ui = ui
        self.permissions = PermissionManager(config)
        # 审批浮层串行化：同轮并发执行时，避免多个确认弹窗同时压栈
        self._permission_lock = asyncio.Lock()
        system_content = config.system_prompt()
        system_content = f"{system_content}\n\n{_tools_block(self.registry)}"
        global_docs = load_global_docs(config.config_dir)
        if global_docs:
            system_content = f"{system_content}\n\n{global_docs}"
        project_docs = load_project_docs(config.session.workdir)
        if project_docs:
            system_content = f"{system_content}\n\n{project_docs}"
        project_memory = load_memory(config)
        if project_memory:
            system_content = f"{system_content}\n\n{project_memory}"
        skills = discover(config)
        if skills:
            system_content = f"{system_content}\n\n{_skills_block(skills)}"
        if mcp_context:
            system_content = f"{system_content}\n\n{mcp_context}"
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_content}
        ]
        # 标题只基于会话首条提示词生成一次，后续追加消息不再刷新窗口标题。
        self._title_done: bool = False
        # 当前会话标题，持久化到数据库；恢复历史会话时回填复用。
        self._title: str = ""

    def clear(self) -> None:
        """清空历史，只保留系统提示词。"""
        self.messages = [self.messages[0]]
        self._title_done = False
        self._title = ""
        logger.debug("会话历史已清空")

    async def submit(self, user_text: str) -> None:
        """提交一条用户消息并跑完整个 Agent 循环。"""
        self.messages.append({"role": "user", "content": user_text})
        # 标题只取首条提示词生成一次：先填原文，再由模型生成正式标题覆盖；后续轮次保持不变。
        if not self._title_done:
            self.ui.set_window_title(user_text, max_len=MAX_RAW_TITLE_LEN)
            await self._refresh_title(user_text)
            self._title_done = True

        for round_index in range(1, self.config.generation.max_rounds + 1):
            context = prepare_context(self.messages, self.config, self.registry)
            if needs_compact(context, self.config):
                self.messages = await auto_compact(self.messages, self.config, self.client)
                context = self.messages
                logger.debug("第 {} 轮：历史已自动摘要压缩并回写", round_index)
            logger.debug("第 {} 轮，历史 {} 条消息", round_index, len(context))

            result = await self.client.chat(
                messages=context,
                tools=self._tool_schemas(),
                on_token=self.ui.stream_token,
            )
            # 兜底解析正文 JSON 围栏块与伪 XML 标签工具调用；结构化调用缺参数时用兜底补齐。
            fallback, cleaned = parse_inline_tool_calls(result.content, self.registry)
            if fallback:
                logger.debug("正文兜底解析出工具调用：{}", [c.name for c in fallback])
            fb_by_name = {c.name: c for c in fallback}

            # 结构化调用先清洗名字，再按注册表白名单过滤；残缺/未注册调用直接丢弃，不进审批与执行。
            sanitized: list[ToolCall] = []
            for call in result.tool_calls:
                clean = clean_tool_name(call.name)
                if not clean or self.registry.get(clean) is None:
                    logger.warning("丢弃未注册或残缺的工具调用：{}", call.name)
                    continue
                call.name = clean
                sanitized.append(call)
            result.tool_calls = sanitized

            if not result.tool_calls:
                result.tool_calls = list(fallback)
            else:
                for call in result.tool_calls:
                    if not call.arguments and call.name in fb_by_name:
                        call.arguments = fb_by_name[call.name].arguments
                        call.raw_arguments = fb_by_name[call.name].raw_arguments
                        del fb_by_name[call.name]
                existing = {c.name for c in result.tool_calls}
                for call in fb_by_name.values():
                    if call.name not in existing:
                        result.tool_calls.append(call)
            if fallback:
                result.content = cleaned
            logger.debug("本轮工具调用 {} 个：{}", len(result.tool_calls), [c.name for c in result.tool_calls])
            self.messages.append(self._build_assistant_message(result))

            if result.content.strip():
                self.ui.render_markdown(result.content)
            self.ui.clear_stream()

            if not result.tool_calls:
                self.ui.finish_assistant()
                return

            # 先渲染本轮全部工具调用标识，再并发执行；结果按原顺序回灌，单个失败不影响其余
            for call in result.tool_calls:
                self.ui.render_tool_call(call)

            async def _execute(call: ToolCall) -> str:
                try:
                    return await self._run_with_permission(call)
                except Exception as exc:  # 并发协程内兜底，异常转文本回灌，不炸主循环
                    logger.exception("工具 {} 执行异常", call.name)
                    return f"[工具异常] {type(exc).__name__}: {exc}"

            outputs = await asyncio.gather(
                *[_execute(call) for call in result.tool_calls]
            )

            for call, output in zip(result.tool_calls, outputs):
                self.ui.render_tool_result(output)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "name": call.name,
                        "content": output,
                    }
                )

            # MCP 资源读取闭环：经 read_resource 桥接工具取回内容并回灌
            for call in result.resource_calls:
                resource_id, bridge_name, output = await self._dispatch_resource_call(call)
                self.ui.render_tool_result(output)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": resource_id,
                        "name": bridge_name,
                        "content": output,
                    }
                )

            # 联网搜索闭环：本地未接搜索后端时回灌占位结果，避免模型空转
            for call in result.search_calls:
                search_id, output = await self._dispatch_search_call(call)
                self.ui.render_tool_result(output)
                self.messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": search_id,
                        "name": "search",
                        "content": output,
                    }
                )

        self.ui.notify(f"已达到最大轮数 {self.config.generation.max_rounds}，本轮停止调度工具")

    async def compact(self, focus: str | None = None) -> int:
        """手动触发摘要压缩；focus 为聚焦指令，指定摘要重点保留的信息。返回压缩后历史条数。"""
        self.messages = await auto_compact(self.messages, self.config, self.client, focus)
        return len(self.messages)

    async def _refresh_title(self, user_text: str) -> None:
        """根据用户输入生成简短标题并替换终端窗口标题；失败保持原标题，不中断会话。"""
        system_prompt = (
            "根据下面这条用户输入，生成不超过 12 个汉字的简短会话标题，概括任务主题。"
            "只输出标题本身，不要标点、引号、解释或额外说明。"
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ]
        try:
            result = await self.client.chat(messages=messages, tools=[])
        except Exception as exc:  # 标题生成失败不影响主对话
            logger.warning("会话标题生成失败：{}", exc)
            return
        title = self._clean_title(result.content)
        if title:
            self._title = title
            self.ui.set_window_title(title)

    def restore_title(self, title: str) -> None:
        """恢复历史会话时回填已存标题：复用原标题，不再向模型重新生成。"""
        title = self._clean_title(title)
        self._title = title
        self._title_done = True
        if title:
            self.ui.set_window_title(title)

    @staticmethod
    def _clean_title(raw: str) -> str:
        """清理模型返回的标题：去引号、换行与控制字符，截断到上限。"""
        text = raw.strip().strip('"').strip("'").strip("《》「」")
        text = "".join(ch for ch in text if ch.isprintable()).strip()
        return text[:12] if text else ""

    async def _run_with_permission(self, call: ToolCall) -> str:
        """按权限决策执行：高风险直接拒绝，低风险放行，中风险与模糊结论转人工确认。"""
        decision = self.permissions.check(call.name, call.arguments)
        if decision.outcome == "deny":
            return f"[权限拒绝] {decision.reason}"

        if decision.outcome == "ai_review":
            verdict = await self._risk_review(call)
            if verdict.level == "low":
                return await self.registry.dispatch(call.name, call.arguments)
            if verdict.level == "high":
                return f"[权限拒绝：高风险操作] {verdict.reason}"
            # medium 与 unclear 都转人工；unclear 不自动执行，由用户确认后再决定
            async with self._permission_lock:
                choice = await self.ui.ask_permission(call)
            if choice == "deny":
                return "[权限拒绝：用户取消本次操作]"
            if choice == "session":
                self.permissions.allow_session(call.name)
            return await self.registry.dispatch(call.name, call.arguments)

        if decision.outcome == "ask":
            async with self._permission_lock:
                choice = await self.ui.ask_permission(call)
            if choice == "deny":
                return "[权限拒绝：用户取消本次操作]"
            if choice == "session":
                self.permissions.allow_session(call.name)
        return await self.registry.dispatch(call.name, call.arguments)

    async def _dispatch_resource_call(
        self, call: dict[str, Any]
    ) -> tuple[str, str, str]:
        """经 MCP read_resource 桥接工具读取资源；返回回执标识、桥接工具名与结果文本。"""
        server = str(call.get("mcp_server", "")).strip()
        uri = str(call.get("resource_uri", "")).strip()
        action = str(call.get("action", "read")).strip() or "read"
        resource_id = f"resource:{uri}" if uri else "resource:unknown"

        if not uri:
            return resource_id, "read_resource", "[resource_call] 缺少 resource_uri"
        if action != "read":
            return resource_id, "read_resource", f"[resource_call] 写回操作 {action} 暂未桥接，uri={uri}"

        bridge_name = f"{server}__read_resource" if server else ""
        if not bridge_name:
            return resource_id, "read_resource", f"[resource_call] 未指定 mcp_server，uri={uri}"
        if self.registry.get(bridge_name) is None:
            return resource_id, bridge_name, f"[resource_call] 未配置 MCP 服务：{server}"

        tool_call = ToolCall(
            id=resource_id,
            name=bridge_name,
            arguments={"uri": uri},
            raw_arguments=orjson.dumps({"uri": uri}).decode("utf-8"),
        )
        output = await self._run_with_permission(tool_call)
        return resource_id, bridge_name, output

    async def _dispatch_search_call(self, call: dict[str, Any]) -> tuple[str, str]:
        """联网搜索闭环：本地未接入搜索后端时回灌占位结果，避免模型空转。"""
        query = str(call.get("query", "")).strip()
        search_id = str(call.get("search_id", "")).strip() or "search:unknown"
        output = f"[search_call] 本地未配置联网搜索后端，未取得结果。query={query}"
        return search_id, output

    async def _risk_review(self, call: ToolCall) -> ReviewVerdict:
        """交模型按风险分级；返回 low/medium/high/unclear。请求异常或解析失败归为 unclear。"""
        last_user = ""
        for msg in reversed(self.messages):
            if msg.get("role") == "user":
                last_user = str(msg.get("content", ""))
                break
        try:
            args_text = orjson.dumps(call.arguments).decode("utf-8")
        except orjson.JSONEncodeError:
            args_text = str(call.arguments)

        system_prompt = (
            "你是工具调用风险审查方。结合当前开发任务，判断下面这次工具动作的风险等级，只输出一行：\n"
            "level: low | medium | high | unclear，后接简短理由。\n"
            "分级口径：\n"
            "- low：普通项目本地操作，或清理本次会话自己新建的对象；\n"
            "- medium：删除原有文件、生产环境变更、向外部写入、安全相关修改；\n"
            "- high：跨边界把敏感数据外泄到外部；\n"
            "- unclear：无法判断是否属于上述场景。"
        )
        review_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"当前任务：{last_user}\n工具：{call.name}\n参数：{args_text}"},
        ]
        try:
            result = await self.client.chat(messages=review_messages, tools=[])
        except Exception as exc:  # 审查链路任何异常都归为 unclear，转人工而非自动放行
            logger.warning("工具风险审查请求失败：{}", exc)
            return ReviewVerdict("unclear", f"审查请求失败：{exc}")

        return self._parse_review(result.content.strip())

    @staticmethod
    def _parse_review(answer: str) -> ReviewVerdict:
        """从模型回答解析风险等级；识别不到明确档位归为 unclear。"""
        allowed = {"low", "medium", "high", "unclear"}
        level = "unclear"
        for token in answer.replace(":", " ").replace(",", " ").split():
            token = token.strip().lower()
            if token in allowed:
                level = token
                break
        return ReviewVerdict(level, answer)

    def _tool_schemas(self) -> list[dict[str, Any]]:
        """按当前协议导出工具 schema：anthropic 用 input_schema 格式，其余协议用 function 格式随请求下发。"""
        provider = self.config.protocol.provider
        if provider == "anthropic":
            return self.registry.anthropic_schemas()
        return self.registry.schemas()

    @staticmethod
    def _build_assistant_message(result: ChatResult) -> dict[str, Any]:
        """把一轮模型回复转成协议要求的 assistant 消息结构。"""
        message: dict[str, Any] = {"role": "assistant", "content": result.content}
        if result.thinking:
            message["thinking"] = result.thinking
        if result.tool_calls:
            message["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": orjson.dumps(call.arguments or {}).decode("utf-8"),
                    },
                }
                for call in result.tool_calls
            ]
        if result.search_calls:
            message["search_calls"] = result.search_calls
        if result.resource_calls:
            message["resource_calls"] = result.resource_calls
        return message
