"""Vyrin Code 的 Textual 全屏应用。

装配配置、工具注册表、MCP、模型客户端与 Agent 会话，把现有 TerminalUI 接口
落到 Textual 组件上：转录区写对话与工具记录，状态行显示模型/目录/分支/权限模式，
输入框提交消息。Agent 循环在 worker 里驱动，组件回写不阻塞交互。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from loguru import logger
from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import App, Binding
from textual.widgets import Input, Static

from ..agent.loop import AgentSession
from ..config import AppConfig
from ..llm.client import LLMClient
from ..mcp import McpManager
from ..session_store import list_sessions, load_session, new_session_id, save_session
from ..tools import ToolContext, ToolRegistry, build_registry
from . import theme
from .renderer import (
    MARKDOWN_CODE_THEME,
    MATH_STYLE,
    _convert_math,
    _linkify_urls,
    _protect_fences,
    _restore_fences,
    _split_math,
)
from .widgets import (
    ContextMenuPanel,
    FloatingPanel,
    PermissionPanel,
    SessionPickerPanel,
    StatusBar,
    TranscriptLog,
)


def _set_window_title(title: str, max_len: int = 12) -> None:
    """设置终端窗口标题（OSC 序列），旧版 Windows 控制台用 API 兜底。"""
    safe = "".join(ch for ch in title if ch.isprintable()).strip()
    if not safe:
        return
    safe = safe[:max_len]
    sys.stdout.write(f"\x1b]0;{safe}\x07")
    sys.stdout.flush()
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleTitleW(safe)
        except Exception as exc:  # 标题失败不影响会话
            logger.debug("控制台标题设置失败：{}", exc)


def _read_branch(workdir: Path) -> str:
    """读取当前仓库分支名；非 Git 仓库或读取失败返回空串。"""
    try:
        from git import Repo

        return Repo(str(workdir)).active_branch.name
    except Exception:  # 非仓库 / HEAD detached 等都回退为空
        return ""


class TextualUI:
    """Agent 层使用的 UI 门面：方法契约与原 TerminalUI 一致，底层委托 Textual 组件。

    AgentSession 只依赖这一组方法，不感知渲染是 Rich 打印还是 Textual 全屏。
    """

    def __init__(self, app: "VyrinApp") -> None:
        """持有应用引用，后续组件查询都走 app；附带流式文本缓冲。"""
        self._app = app
        self._stream_buffer = ""

    # ---- 对话写入 ----
    def _transcript(self) -> TranscriptLog:
        return self._app.query_one(TranscriptLog)

    def _preview(self) -> Static:
        """取流式预览占位 Static（转录区底部那块）。"""
        return self._app.query_one("#stream-preview", Static)

    def show_welcome(self) -> None:
        """写启动横幅：品牌名、模型与工作目录。"""
        transcript = self._transcript()
        transcript.write(
            f"[bold {theme.ACCENT}]Vyrin Code[/bold {theme.ACCENT}]"
            f"  [dim]终端编码助手[/dim]\n"
            f"[dim]模型[/dim]  {self._app.config.protocol.model}\n"
            f"[dim]目录[/dim]  {self._app.config.session.workdir}"
        )

    async def stream_token(self, piece: str) -> None:
        """流式接收模型片段：累积缓冲并刷新底部预览；整轮结束后整块重渲染 Markdown。"""
        self._stream_buffer += piece
        preview = self._preview()
        preview.update(Text(self._stream_buffer, style=theme.DIM))
        preview.display = True

    def render_user(self, text: str) -> None:
        """回显一条用户输入。"""
        self._transcript().write_user(text)

    def clear_transcript(self) -> None:
        """清空转录区全部已显示消息。"""
        self._transcript().clear()

    def render_markdown(self, text: str) -> None:
        """解析 Markdown 并着色：标题/代码块/列表/链接/行内码/数学公式，逐段写入转录区。"""
        self._preview().display = False
        protected, fences = _protect_fences(text)
        linked = _linkify_urls(protected)
        transcript = self._transcript()
        for kind, part in _split_math(linked):
            if not part.strip():
                continue
            part = _restore_fences(part, fences)
            if kind == "math":
                transcript.write_indented(Text(_convert_math(part), style=MATH_STYLE))
                continue
            transcript.write_indented(
                Markdown(
                    part,
                    code_theme=MARKDOWN_CODE_THEME,
                    justify="left",
                    hyperlinks=True,
                )
            )

    def clear_stream(self) -> None:
        """丢弃尚未渲染的流式缓冲，隐藏预览，避免跨轮文本混叠。"""
        self._stream_buffer = ""
        self._preview().display = False

    def finish_assistant(self) -> None:
        """一轮应答结束：转录区补一空行并清空流式缓冲。"""
        self._transcript().write("")
        self._stream_buffer = ""

    def render_tool_call(self, call: Any) -> None:
        """渲染一次工具调用记录。"""
        self._transcript().write_tool_call(call)

    def render_tool_result(self, output: str) -> None:
        """渲染工具返回结果。"""
        self._transcript().write_tool_result(output)

    # ---- 审批与通知 ----
    async def ask_permission(self, call: Any) -> str:
        """弹出审批浮层等待选择；取消或未选择按拒绝处理，不默认放行。"""
        panel = PermissionPanel(call)
        result = await self._app.mount_floating(panel)
        return result or "deny"

    def notify(self, text: str) -> None:
        """普通信息通知。"""
        self._transcript().write_notice(text)

    def warn(self, text: str) -> None:
        """警告通知。"""
        self._transcript().write_notice(text)

    def error(self, text: str) -> None:
        """错误提示。"""
        self._transcript().write_error(text)

    def set_window_title(self, title: str, max_len: int = 12) -> None:
        """刷新终端窗口标题。"""
        _set_window_title(title, max_len)

    # ---- 清单类命令（先写入转录区，后续打磨排版）----
    def show_help(self) -> None:
        """斜杠命令清单。"""
        self._transcript().write(
            Text(
                "/help 帮助  ·  /tools 工具  ·  /skills 技能  ·  "
                "/model <名> 切模型  ·  /clear 清空历史  ·  "
                "/compact 压缩历史  ·  /exit 退出"
            )
        )

    def list_tools(self, registry: ToolRegistry) -> None:
        """列出全部已注册工具名与描述。"""
        lines = ["可用工具"]
        for tool in sorted(registry.all_tools(), key=lambda t: t.name):
            lines.append(f"- {tool.name}：{tool.description}")
        self._transcript().write(Text("\n".join(lines)))

    async def list_skills(self) -> None:
        """列出已发现技能：名称、来源与简介。"""
        from ..skills import discover

        skills = discover(self._app.config)
        if not skills:
            self.notify("当前未发现可用技能。")
            return
        lines = ["可用技能"]
        for skill in skills:
            lines.append(f"- {skill.name} [{skill.source}]：{skill.description or '（无简介）'}")
        self._transcript().write(Text("\n".join(lines)))


class VyrinApp(App[None]):
    """全屏 Textual 应用：转录区 + 状态行 + 输入框，worker 驱动 Agent 循环。"""

    # 引用主题 CSS
    CSS = theme.CSS

    # 全局退出兜底：浮层未关闭、焦点被占用时也能中断
    BINDINGS = [
        Binding("ctrl+c", "quit", "退出", show=False),
        Binding("ctrl+r", "quit", "退出", show=False),
    ]

    def get_css_variables(self) -> dict[str, str]:
        """合并 Textual 主题默认变量与本应用自定义配色 token。"""
        return {**super().get_css_variables(), **theme.CSS_VARIABLES}

    def __init__(self, config: AppConfig) -> None:
        """保存配置，初始化输入队列与业务对象占位。"""
        super().__init__()
        self.config = config
        self._tool_registry: ToolRegistry | None = None
        self._mcp: McpManager | None = None
        self._client: LLMClient | None = None
        self._session: AgentSession | None = None
        self._ui: TextualUI | None = None
        self._session_id: str = ""
        self._input_queue: asyncio.Queue[str] = asyncio.Queue()
        self._mount_error: str | None = None

    def compose(self) -> Any:
        """组装固定布局：转录区占满剩余高度，流式预览、状态行、输入框；浮层按需挂到屏幕。"""
        yield TranscriptLog()
        yield Static("", id="stream-preview")
        yield StatusBar()
        yield Input(
            placeholder="输入消息，Enter 发送；/help 查看斜杠命令",
            id="prompt-input",
        )

    async def on_mount(self) -> None:
        """装配工具、MCP、客户端与会话；界面写入延后到 on_ready，等尺寸就绪。"""
        import traceback

        try:
            context = ToolContext(self.config)
            self._tool_registry = build_registry(context)
            self._mcp = McpManager(self.config, self._tool_registry)
            await self._mcp.discover_and_register()
            mcp_context = self._mcp.mcp_summary()
            self._client = LLMClient(self.config)
            self._ui = TextualUI(self)
            self._session = AgentSession(
                self.config,
                self._tool_registry,
                self._client,
                self._ui,
                mcp_context=mcp_context,
            )

            # 新会话直接进入；历史会话由用户通过 /resume 手动载入，不自动恢复。
            self._session_id = new_session_id()
        except Exception:
            self._mount_error = traceback.format_exc()
            logger.exception("Textual 应用挂载失败")
            raise

    def on_ready(self) -> None:
        """DOM 与组件尺寸就绪后写欢迎语、刷新状态并启动 repl 循环。"""
        if self._mount_error is not None:
            return
        self._ui.show_welcome()
        self._refresh_status()
        self.query_one(Input).focus()
        self.run_worker(self._repl_loop(), exclusive=True)

    def _set_working(self, flag: bool) -> None:
        """切换状态行工作态转圈指示。"""
        bar = self.query_one(StatusBar)
        bar.set_working(flag)

    async def mount_floating(self, panel: FloatingPanel) -> str | None:
        """弹出模态浮层并等待选择结果；dismiss 后自动回到主界面焦点。"""
        return await self.push_screen_wait(panel)

    def _refresh_status(self) -> None:
        """刷新底部状态行：模型、目录、分支、权限模式、短会话 ID。"""
        branch = _read_branch(self.config.session.workdir)
        self.query_one(StatusBar).render_status(
            self.config.protocol.model,
            str(self.config.session.workdir),
            branch,
            self.config.permission.mode,
            self._session_id,
        )

    def _resume_session(self, session_id: str) -> None:
        """手动载入指定历史会话：替换当前消息历史并刷新状态行。"""
        if self._session is None:
            return
        data = load_session(self.config, session_id)
        if not data:
            if self._ui:
                self._ui.error("未找到该会话")
            return
        history = [m for m in data.get("messages", []) if m.get("role") != "system"]
        system = self._session.messages[0] if self._session.messages else {"role": "system", "content": ""}
        self._session.messages = [system, *history]
        self._session_id = data.get("session_id") or session_id
        self._refresh_status()
        if self._ui:
            self._ui.clear_transcript()
            self._replay_history()
            self._ui.notify(f"已载入会话 {self._session_id[:8]}，共 {len(history)} 条消息")

    def _replay_history(self) -> None:
        """把已载入的历史消息按角色重新渲染到转录区。"""
        if self._session is None or self._ui is None:
            return
        for msg in self._session.messages:
            role = msg.get("role")
            content = str(msg.get("content", "") or "")
            if role == "user":
                self._ui.render_user(content)
            elif role == "assistant":
                if content.strip():
                    self._ui.render_markdown(content)
            elif role == "tool":
                self._ui.render_tool_result(content)

    async def _open_session_picker(self) -> None:
        """弹出最近会话选择浮层，选中后手动载入对应会话。"""
        sessions = list_sessions(self.config)[:10]
        picked = await self.mount_floating(SessionPickerPanel(sessions))
        if picked:
            self._resume_session(picked)

    @on(TranscriptLog.RequestMenu)
    def _open_context_menu(self, event: TranscriptLog.RequestMenu) -> None:
        """转录区右键：构造菜单面板并交给 worker 弹出，消息处理器里不等待 Screen。"""
        panel = ContextMenuPanel(event.x, event.y)
        self.run_worker(self._handle_menu(panel))

    async def _handle_menu(self, panel: ContextMenuPanel) -> None:
        """在 worker 里等待菜单选择并执行动作；push_screen_wait 需要 worker 上下文。"""
        action = await self.mount_floating(panel)
        if action == "resume":
            await self._open_session_picker()
        elif action == "clear":
            if self._session:
                self._session.clear()
            if self._ui:
                self._ui.clear_transcript()
                self._ui.notify("会话历史已清空")
        elif action == "help":
            if self._ui:
                self._ui.show_help()
        elif action == "exit":
            self.exit()

    @on(Input.Submitted, "#prompt-input")
    def _on_submit(self, event: Input.Submitted) -> None:
        """输入框回车：把文本放进队列，由 repl worker 取出处理。"""
        text = event.value.strip()
        if text:
            self._input_queue.put_nowait(text)
        event.input.value = ""

    async def _repl_loop(self) -> None:
        """repl 主循环：取输入、解析斜杠命令、提交会话；与原 run_repl 行为一致。"""
        from ..exceptions import ConfigError, LLMRequestError

        while True:
            text = await self._input_queue.get()
            if text in ("/exit", "/quit", "/q"):
                self.exit()
                return
            if text == "/clear":
                if self._session:
                    self._session.clear()
                if self._ui:
                    self._ui.clear_transcript()
                    self._ui.notify("会话历史已清空")
                continue
            if text == "/compact" or text.startswith("/compact "):
                if self._session is None or self._ui is None:
                    continue
                parts = text.split(maxsplit=1)
                focus = parts[1].strip() if len(parts) > 1 else None
                try:
                    count = await self._session.compact(focus)
                    self._ui.notify(f"已压缩会话历史，当前 {count} 条消息")
                except LLMRequestError as exc:
                    self._ui.error(f"摘要压缩失败：[{exc.status_code}] {exc.detail[:200]}")
                continue
            if text == "/help":
                if self._ui:
                    self._ui.show_help()
                continue
            if text == "/tools":
                if self._ui and self._tool_registry:
                    self._ui.list_tools(self._tool_registry)
                continue
            if text == "/skills":
                if self._ui:
                    await self._ui.list_skills()
                continue
            if text == "/resume":
                await self._open_session_picker()
                continue
            if text.startswith("/model"):
                parts = text.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    if self._ui:
                        self._ui.warn("用法：/model <模型名>")
                    continue
                self.config.protocol.model = parts[1].strip()
                self._refresh_status()
                if self._ui:
                    self._ui.notify(f"模型已切换为 {self.config.protocol.model}")
                continue
            if text.startswith("/"):
                if self._ui:
                    self._ui.warn("未知命令：" + text)
                continue

            if self._ui:
                self._ui.render_user(text)

            self._set_working(True)
            try:
                await self._session.submit(text)  # type: ignore[union-attr]
            except LLMRequestError as exc:
                if self._ui:
                    self._ui.error(f"接口请求失败：[{exc.status_code}] {exc.detail[:200]}")
            except ConfigError as exc:
                if self._ui:
                    self._ui.error(str(exc))
                self.exit()
                return
            except Exception as exc:  # 顶层兜底，记录后回到输入态
                logger.exception("会话未捕获异常")
                if self._ui:
                    self._ui.error(f"运行异常：{type(exc).__name__}: {exc}")
            finally:
                self._set_working(False)

    async def on_unmount(self) -> None:
        """退出前把会话消息落盘，再关闭 MCP 连接，释放子进程与远程通道。"""
        if self._session is not None and self._session_id:
            try:
                save_session(
                    self.config,
                    self._session_id,
                    self._session.messages,
                    self.config.protocol.model,
                    self.config.session.workdir,
                )
            except Exception as exc:  # 保存失败不阻断退出
                logger.warning("会话历史保存失败：{}", exc)
        if self._mcp is not None:
            await self._mcp.close()
