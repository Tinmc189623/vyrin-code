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
from textual.events import Key
from textual.widgets import Input, Static

from ..agent.loop import AgentSession
from ..config import AppConfig
from ..llm.client import LLMClient
from ..mcp import McpManager
from ..session_store import (
    delete_session,
    export_markdown,
    list_sessions,
    load_session,
    new_session_id,
    save_session,
)
from ..tools import ToolContext, ToolRegistry, build_registry
from ..utils.tokenize import count_message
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

# 已注册斜杠命令，供 Tab 补全与帮助文案复用
SLASH_COMMANDS = [
    "/help",
    "/tools",
    "/skills",
    "/resume",
    "/delete",
    "/model",
    "/clear",
    "/new",
    "/export",
    "/stats",
    "/compact",
    "/exit",
]


# 应用名：窗口标题的固定后缀，会话标题为空时单独作为标题显示
APP_NAME = "Vyrin Code"


def _compose_title(session_title: str, max_len: int) -> str:
    """把会话标题拼成最终窗口标题：非空为「会话标题 - 应用名」，空则只留应用名。

    截断只作用于会话标题部分，应用名后缀不被截断。
    """
    clean = "".join(ch for ch in session_title if ch.isprintable()).strip()
    if not clean:
        return APP_NAME
    clean = clean[:max_len]
    return f"{clean} - {APP_NAME}"


def _set_window_title(final_title: str) -> None:
    """写入最终终端窗口标题（OSC 序列），旧版 Windows 控制台用 API 兜底。"""
    safe = "".join(ch for ch in final_title if ch.isprintable()).strip()
    if not safe:
        return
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


class HistoryInput(Input):
    """输入框：在部件内部优先拦截上下方向键翻历史，避免被滚动容器消费后冒泡不到应用层。"""

    @on(Key)
    def _arrow_nav(self, event: Key) -> None:
        """方向键直接驱动历史翻页并停止事件冒泡，不再依赖应用层全局按键处理器。"""
        app = self.app
        if event.key == "up":
            event.stop()
            app._history_prev()
        elif event.key == "down":
            event.stop()
            app._history_next()


class TextualUI:
    """Agent 层使用的 UI 门面：方法契约与原 TerminalUI 一致，底层委托 Textual 组件。

    AgentSession 只依赖这一组方法，不感知渲染是 Rich 打印还是 Textual 全屏。
    """

    def __init__(self, app: "VyrinApp") -> None:
        """持有应用引用，后续组件查询都走 app；附带流式文本缓冲。"""
        self._app = app
        self._stream_buffer = ""
        _set_window_title(APP_NAME)

    # ---- 对话写入 ----
    def _transcript(self) -> TranscriptLog:
        return self._app.query_one(TranscriptLog)

    def _preview(self) -> Static:
        """取流式预览占位 Static（转录区底部那块）。"""
        return self._app.query_one("#stream-preview", Static)

    def show_welcome(self) -> None:
        """写启动横幅：品牌标题、模型与工作目录分块渲染，底部给一行操作提示。"""
        transcript = self._transcript()

        title = Text()
        title.append("Vyrin Code", style=f"bold {theme.ACCENT}")
        title.append("  终端编码助手", style=theme.DIM)
        transcript.write(title)

        model_line = Text()
        model_line.append("模型", style=theme.DIM)
        model_line.append(f"  {self._app.config.protocol.model}", style=theme.SUCCESS)
        transcript.write(model_line)

        dir_line = Text()
        dir_line.append("目录", style=theme.DIM)
        dir_line.append(f"  {self._app.config.session.workdir}", style=theme.DIM)
        transcript.write(dir_line)

        transcript.write(
            Text(
                "输入 /help 查看斜杠命令；右键转录区打开菜单；按住 Shift 再左键拖选可复制终端文字。",
                style=theme.SUBTLE,
            )
        )
        transcript.write("")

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
        self._app._last_assistant_text = text
        protected, fences = _protect_fences(text)
        linked = _linkify_urls(protected)
        transcript = self._transcript()
        transcript.write("")
        for kind, part in _split_math(linked):
            if not part.strip():
                continue
            part = _restore_fences(part, fences)
            if kind == "math":
                transcript.write_indented(Text(_convert_math(part), style=MATH_STYLE))
                continue
            try:
                transcript.write_indented(
                    Markdown(
                        part,
                        code_theme=MARKDOWN_CODE_THEME,
                        justify="left",
                        hyperlinks=True,
                    )
                )
            except Exception as exc:
                # 单段 Markdown 解析/写入失败时降级纯文本，不让一段异常炸掉整轮正文
                logger.debug("Markdown 段渲染失败，降级纯文本：{}", exc)
                transcript.write_indented(Text(part, style=theme.DIM))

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
        """刷新终端窗口标题：会话标题拼上应用名后缀。"""
        _set_window_title(_compose_title(title, max_len))

    # ---- 清单类命令（先写入转录区，后续打磨排版）----
    def show_help(self) -> None:
        """斜杠命令清单：命令名强调色，说明走次级色，逐行对齐。"""
        rows = [
            ("/help", "显示本帮助"),
            ("/tools", "列出当前可用工具"),
            ("/skills", "列出当前可用技能"),
            ("/resume", "从历史会话恢复"),
            ("/delete <ID>", "删除指定会话"),
            ("/model <名称>", "切换对话模型"),
            ("/clear", "清空会话历史"),
            ("/new", "开启新会话"),
            ("/export", "导出 Markdown"),
            ("/stats", "查看会话统计"),
            ("/compact [重点]", "摘要压缩历史"),
            ("/exit", "退出 Vyrin Code"),
        ]
        body = Text()
        for cmd, desc in rows:
            body.append(cmd, style=f"bold {theme.ACCENT}")
            body.append(f"  {desc}\n", style=theme.DIM)
        self._transcript().write(body)

    def list_tools(self, registry: ToolRegistry) -> None:
        """列出全部已注册工具名与描述：工具名强调色，描述次级色。"""
        body = Text("可用工具", style=f"bold {theme.ACCENT}")
        body.append("\n")
        for tool in sorted(registry.all_tools(), key=lambda t: t.name):
            body.append(tool.name, style=f"bold {theme.ACCENT}")
            body.append(f"  {tool.description}\n", style=theme.DIM)
        self._transcript().write(body)

    def render_stats(self, text: str) -> None:
        """渲染会话统计文本到转录区。"""
        self._transcript().write(Text(text))

    async def list_skills(self) -> None:
        """列出已发现技能：名称、来源与简介。"""
        from ..skills import discover

        skills = discover(self._app.config)
        if not skills:
            self.notify("当前未发现可用技能。")
            return
        body = Text("可用技能", style=f"bold {theme.ACCENT}")
        body.append("\n")
        for skill in skills:
            body.append(skill.name, style=f"bold {theme.ACCENT}")
            body.append(f" [{skill.source}]", style=theme.SUBTLE)
            body.append(f"  {skill.description or '（无简介）'}\n", style=theme.DIM)
        self._transcript().write(body)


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
        self._history: list[str] = []
        self._history_index: int = 0
        self._completion_index: int = 0
        self._last_assistant_text: str = ""

    def compose(self) -> Any:
        """组装固定布局：转录区占满剩余高度，流式预览、状态行、输入框；浮层按需挂到屏幕。"""
        yield TranscriptLog()
        yield Static("", id="stream-preview")
        yield StatusBar()
        yield HistoryInput(
            placeholder="输入消息，Enter 发送；↑/↓ 翻历史；/help 查看命令",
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

    async def mount_floating(self, panel: FloatingPanel) -> Any:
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
        self._session.restore_title(data.get("title", ""))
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

    def _start_new_session(self) -> None:
        """落盘当前会话后开启全新会话：清空历史、分配新 ID、清转录区并刷新状态。"""
        if self._session is not None:
            has_history = any(m.get("role") != "system" for m in self._session.messages)
            if has_history and self._session_id:
                try:
                    save_session(
                        self.config,
                        self._session_id,
                        self._session.messages,
                        self.config.protocol.model,
                        self.config.session.workdir,
                        title=self._session._title,
                    )
                except Exception as exc:  # 保存失败不阻断开新会话
                    logger.warning("切换会话前历史保存失败：{}", exc)
            self._session.clear()
        self._session_id = new_session_id()
        if self._ui:
            self._ui.clear_transcript()
        self._refresh_status()
        if self._ui:
            self._ui.notify(f"已开启新会话 {self._session_id[:8]}")

    async def _open_session_picker(self) -> None:
        """弹出最近会话浮层；按浮层回传动作恢复或删除对应会话。"""
        sessions = list_sessions(self.config)[:10]
        picked = await self.mount_floating(SessionPickerPanel(sessions))
        if not isinstance(picked, dict):
            return
        sid = picked.get("session_id")
        if not sid:
            return
        if picked.get("action") == "delete":
            self._delete_picked_session(sid)
        else:
            self._resume_session(sid)

    def _delete_picked_session(self, session_id: str) -> None:
        """删除历史会话；若删的是当前会话则清空并开启新会话。"""
        ok = delete_session(self.config, session_id)
        if self._ui is None:
            return
        if not ok:
            self._ui.error("会话不存在或已删除")
            return
        if session_id == self._session_id:
            if self._session:
                self._session.clear()
            self._session_id = new_session_id()
            self._ui.clear_transcript()
            self._refresh_status()
        self._ui.notify(f"已删除会话 {session_id[:8]}")

    def _resolve_session_id(self, key: str) -> str | None:
        """按完整 ID 或短前缀定位会话；命中返回真实会话 ID，否则 None。"""
        if load_session(self.config, key) is not None:
            return key
        for data in list_sessions(self.config):
            sid = str(data.get("session_id", ""))
            if sid.startswith(key) or sid[:8] == key:
                return sid
        return None

    @on(TranscriptLog.RequestMenu)
    def _open_context_menu(self, event: TranscriptLog.RequestMenu) -> None:
        """转录区右键：构造菜单面板并交给 worker 弹出，消息处理器里不等待 Screen。"""
        panel = ContextMenuPanel(event.x, event.y)
        self.run_worker(self._handle_menu(panel))

    async def _handle_menu(self, panel: ContextMenuPanel) -> None:
        """在 worker 里等待菜单选择并执行动作；push_screen_wait 需要 worker 上下文。"""
        action = await self.mount_floating(panel)
        if action == "copy":
            self.copy_last_reply()
        elif action == "resume":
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
        """输入框回车：记入历史并把文本放进队列，由 repl worker 取出处理。"""
        text = event.value.strip()
        if text:
            self._push_history(text)
            self._input_queue.put_nowait(text)
        event.input.value = ""

    def _push_history(self, text: str) -> None:
        """追加一条已提交输入；与上一条重复不重复入列，游标回到末尾。"""
        if not self._history or self._history[-1] != text:
            self._history.append(text)
        self._history_index = len(self._history)

    def _history_prev(self) -> None:
        """上翻一条历史：到更早的记录；已在最旧记录则保持不动。"""
        if not self._history:
            return
        inp = self.query_one(Input)
        if self._history_index > 0:
            self._history_index -= 1
            inp.value = self._history[self._history_index]
            inp.cursor_position = len(inp.value)

    def _history_next(self) -> None:
        """下翻一条历史：到更新的记录；越过末尾时清空输入框。"""
        if self._history_index >= len(self._history):
            return
        inp = self.query_one(Input)
        self._history_index += 1
        if self._history_index == len(self._history):
            inp.value = ""
        else:
            inp.value = self._history[self._history_index]
            inp.cursor_position = len(inp.value)

    def _complete_command(self) -> None:
        """Tab 补全：按当前前缀匹配命令并在命中项之间轮换回填。"""
        inp = self.query_one(Input)
        current = inp.value.strip()
        prefix = current[1:] if current.startswith("/") else ""
        matches = [c for c in SLASH_COMMANDS if c[1:].startswith(prefix)]
        if not matches:
            return
        if current in matches:
            self._completion_index = (self._completion_index + 1) % len(matches)
        else:
            self._completion_index = 0
        inp.value = matches[self._completion_index]
        inp.cursor_position = len(inp.value)

    def _clear_input(self) -> None:
        """Ctrl+U 清空当前输入行。"""
        self.query_one(Input).value = ""

    def _stats_lines(self) -> list[str]:
        """计算会话统计行：消息数、角色分布、工具调用次数与估算 token 占用。"""
        messages = self._session.messages
        model = self.config.protocol.model
        roles: dict[str, int] = {}
        tool_calls = 0
        total_tokens = 0
        for msg in messages:
            role = str(msg.get("role", ""))
            roles[role] = roles.get(role, 0) + 1
            tool_calls += len(msg.get("tool_calls", []) or [])
            total_tokens += count_message(msg, model)
        window = self.config.generation.context_window
        ratio = (total_tokens / window * 100) if window else 0
        return [
            "📊 会话统计",
            f"消息总数：{len(messages)}（用户 {roles.get('user', 0)} · 助手 {roles.get('assistant', 0)} · 工具 {roles.get('tool', 0)}）",
            f"工具调用：{tool_calls} 次",
            f"估算占用：{total_tokens} tokens / 窗口 {window}（{ratio:.1f}%）",
        ]

    def _render_stats(self) -> None:
        """把会话统计写入转录区。"""
        if self._session is None or self._ui is None:
            return
        self._ui.render_stats("\n".join(self._stats_lines()))

    def copy_last_reply(self) -> None:
        """把最后一条助手回复写入系统剪贴板（终端经 OSC 52 序列）；无回复时给出提示。"""
        if not self._last_assistant_text.strip():
            if self._ui:
                self._ui.notify("暂无可复制的回复")
            return
        self.copy_to_clipboard(self._last_assistant_text)
        if self._ui:
            self._ui.notify("已复制最后一条回复")

    @on(Key)
    def _on_input_key(self, event: Key) -> None:
        """输入框聚焦时处理命令补全与整行清空；上下翻页由 HistoryInput 内部拦截。"""
        inp = self.query_one(Input)
        if not inp.has_focus:
            return
        if event.key == "tab":
            self._complete_command()
            event.stop()
        elif event.key == "ctrl+u":
            self._clear_input()
            event.stop()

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
            if text == "/new":
                self._start_new_session()
                continue
            if text == "/export":
                if self._session is None:
                    continue
                try:
                    path = export_markdown(
                        self.config,
                        self._session_id,
                        self._session.messages,
                        self.config.protocol.model,
                        self.config.session.workdir,
                    )
                    if self._ui:
                        self._ui.notify(f"已导出会话：{path}")
                except Exception as exc:
                    if self._ui:
                        self._ui.error(f"导出失败：{exc}")
                continue
            if text == "/stats":
                self._render_stats()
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
            if text.startswith("/delete"):
                parts = text.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    if self._ui:
                        self._ui.warn("用法：/delete <会话ID 或前缀>")
                    continue
                target = self._resolve_session_id(parts[1].strip())
                if not target:
                    if self._ui:
                        self._ui.error("未找到匹配的会话")
                    continue
                self._delete_picked_session(target)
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
                    title=self._session._title,
                )
            except Exception as exc:  # 保存失败不阻断退出
                logger.warning("会话历史保存失败：{}", exc)
        if self._mcp is not None:
            await self._mcp.close()
