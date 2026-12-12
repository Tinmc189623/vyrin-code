"""Textual 界面组件：转录日志、底部状态行、浮层菜单与审批面板。

组件只负责把消息渲染到屏幕；Agent 循环、工具执行与权限决策仍在 agent 层，
这里不重复业务逻辑。浮层是独立 ModalScreen：主界面保留可见，弹层居中或贴坐标。
"""

from __future__ import annotations

from typing import Any

import orjson
from rich.markdown import Markdown
from rich.padding import Padding
from rich.text import Text
from textual import on
from textual.containers import Horizontal, Vertical
from textual.events import Key, MouseDown
from textual.geometry import Offset
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Label, LoadingIndicator, RichLog, Static

from ..llm.client import ToolCall
from . import theme

# 工具参数在转录区的展示字符上限
MAX_ARGS_PREVIEW = 1000
# 工具结果展示行数上限
MAX_RESULT_LINES = 30


def _args_preview(arguments: dict[str, Any]) -> str:
    """把工具入参序列化成紧凑预览串，超长截断并标注。"""
    try:
        text = orjson.dumps(arguments, option=orjson.OPT_INDENT_2).decode("utf-8")
    except orjson.JSONEncodeError:
        text = str(arguments)
    if len(text) > MAX_ARGS_PREVIEW:
        text = text[:MAX_ARGS_PREVIEW] + "\n……（参数已截断）"
    return text


class TranscriptLog(RichLog):
    """对话转录区：追加用户消息、助手回复、工具调用与结果，自动滚动到底部。"""

    class RequestMenu(Message):
        """请求在转录区弹出右键上下文菜单，携带右键按下时的屏幕坐标。"""

        def __init__(self, x: int, y: int) -> None:
            super().__init__()
            self.x = x
            self.y = y

    def __init__(self) -> None:
        """开启标记解析与自动滚动，消息样式由写入方法显式控制。"""
        super().__init__(highlight=False, markup=True, wrap=True, auto_scroll=True)
        self.id = "transcript"

    def on_mouse_down(self, event: MouseDown) -> None:
        """右键按下时停止冒泡，把屏幕坐标随菜单请求消息发出。"""
        if event.button == 3:
            event.stop()
            self.post_message(self.RequestMenu(event.screen_x, event.screen_y))

    def write_blank(self) -> None:
        """补一个空行，把相邻消息块隔开，避免上下两条内容紧密粘连。"""
        self.write("")

    def write_user(self, text: str) -> None:
        """渲染一条用户消息：强调色提示符加正文，不标注角色称呼。"""
        self.write_blank()
        body = Text()
        body.append("› ", style=f"bold {theme.ACCENT}")
        body.append(text, style=theme.TEXT)
        self.write(body)

    def write_assistant(self, text: str) -> None:
        """渲染助手回复正文，按 Markdown 解析标题、列表、代码块与行内码。"""
        if not text.strip():
            return
        self.write_indented(Markdown(text, code_theme="ansi_dark", justify="left"))

    def write_indented(self, renderable: Any, left: int = 2) -> None:
        """整体左缩进 left 格写出渲染对象；缩进只作用于显示层，不改模型文本。"""
        self.write(Padding(renderable, (0, 0, 0, left)))

    def write_tool_call(self, call: ToolCall) -> None:
        """渲染一次工具调用：图标 + 加粗工具名 + 次级色参数预览，参数整体缩进一级。"""
        args = _args_preview(call.arguments)
        body = Text()
        body.append("🔧 ", style=theme.ACCENT)
        body.append(call.name, style=f"bold {theme.ACCENT}")
        body.append("\n  " + args.replace("\n", "\n  "), style=theme.DIM)
        self.write(body)

    def write_tool_result(self, output: str) -> None:
        """渲染工具返回；错误/拒绝结果标红，正常结果用次级色，超长折叠。"""
        if not output.strip():
            output = "（无输出）"
        lines = output.splitlines()
        shown = "\n".join(lines[:MAX_RESULT_LINES])
        if len(lines) > MAX_RESULT_LINES:
            shown += f"\n……（其余 {len(lines) - MAX_RESULT_LINES} 行已省略）"
        is_error = output.lstrip().startswith(
            ("[权限拒绝]", "[工具错误]", "[工具异常]", "[错误]", "[MCP")
        )
        color = theme.ERROR if is_error else theme.DIM
        self.write(Text(shown, style=color))

    def write_notice(self, text: str) -> None:
        """渲染普通通知（黄色）。"""
        self.write(Text("ℹ " + text, style=theme.WARNING))

    def write_error(self, text: str) -> None:
        """渲染错误提示（红色）。"""
        self.write(Text("✖ " + text, style=theme.ERROR))


class StatusBar(Horizontal):
    """底部状态行：模型 · 工作目录 · Git 分支 · 权限模式；工作态右侧显示转圈指示。"""

    def __init__(self) -> None:
        """初始为空，spinner 默认隐藏，挂载后由应用刷新。"""
        super().__init__()
        self.id = "status-bar"

    def compose(self) -> Any:
        """主信息文本 + 工作态转圈指示。"""
        yield Static("", id="status-text")
        yield LoadingIndicator(id="status-spinner")

    def render_status(self, model: str, workdir: str, branch: str, mode: str, session_id: str = "") -> None:
        """刷新状态行文案；模型加粗强调，目录/分支/权限/会话走次级色，分支缺失回退非仓库。"""
        branch_text = branch or "无仓库"
        session_text = f" · 会话 {session_id[:8]}" if session_id else ""
        body = Text()
        body.append(model, style=f"bold {theme.ACCENT}")
        body.append(
            f" · {workdir} · 分支 {branch_text} · 权限 {mode}{session_text}",
            style=theme.DIM,
        )
        self.query_one("#status-text", Static).update(body)

    def set_working(self, flag: bool) -> None:
        """显示或隐藏工作态转圈指示。"""
        self.query_one("#status-spinner", LoadingIndicator).display = flag


class PanelBody(Vertical):
    """浮层面板内容容器：拦截内部鼠标按下，阻止冒泡到屏幕背景而误关闭。"""

    def on_mouse_down(self, event: MouseDown) -> None:
        """容器内部按下停止事件冒泡；背景遮罩点击才会触发屏幕级关闭。"""
        event.stop()


class FloatingPanel(ModalScreen[str | None]):
    """浮层模态 Screen：主界面保留可见但不可交互，选择后 dismiss 回传结果。"""

    def dismiss_result(self, result: str | None) -> None:
        """关闭浮层并回传选择结果；消息处理器里直接调用，不 await dismiss。"""
        self.dismiss(result)

    def on_mouse_down(self, event: MouseDown) -> None:
        """点击面板之外的背景空白处取消浮层并回传 None，等价于按 Esc。"""
        self.dismiss_result(None)

    def on_key(self, event: Key) -> None:
        """按 Esc 取消浮层，回传 None。"""
        if event.key == "escape":
            self.dismiss_result(None)


class ContextMenuPanel(FloatingPanel):
    """右键菜单浮层：出现在鼠标右键坐标处，竖排按钮，选中后回传动作标识。"""

    def __init__(self, x: int, y: int) -> None:
        """记录右键屏幕坐标，供挂载后定位。"""
        super().__init__()
        self._x, self._y = x, y
        self.add_class("menu-panel")

    def compose(self) -> Any:
        """组装竖排菜单项，外层容器按右键坐标绝对定位。"""
        yield PanelBody(
            Button("复制最后回复", id="copy"),
            Button("恢复会话…", id="resume"),
            Button("清空转录区", id="clear"),
            Button("查看帮助", id="help"),
            Button("退出", id="exit"),
            id="menu-box",
        )

    def on_mount(self) -> None:
        """把面板容器定位到右键坐标，并钳制在屏幕边界内，避免右缘/下缘溢出被裁。"""
        box = self.query_one("#menu-box")
        max_x = max(0, self.size.width - 26)
        max_y = max(0, self.size.height - 20)
        x = min(max(0, self._x), max_x)
        y = min(max(0, self._y), max_y)
        box.styles.offset = Offset(x, y)

    @on(Button.Pressed)
    def _picked(self, event: Button.Pressed) -> None:
        """点击菜单项：回传动作标识。"""
        self.dismiss_result(event.button.id)


class PermissionPanel(FloatingPanel):
    """权限审批浮层：居中小面板，本次允许 / 会话内放行 / 拒绝。"""

    def __init__(self, call: ToolCall) -> None:
        """记录待审批工具调用，供面板展示工具名与入参。"""
        super().__init__()
        self._call = call
        self.add_class("permission-panel")

    def compose(self) -> Any:
        """组装审批面板：标题、工具信息与三个操作按钮，整体居中。"""
        args = _args_preview(self._call.arguments)
        yield PanelBody(
            Label("🔐 权限审批", classes="tool-call"),
            Static(f"工具：{self._call.name}", classes="tool-call"),
            Static(args, classes="tool-args"),
            Horizontal(
                Button("1) 允许本次", id="once", variant="primary"),
                Button("2) 会话内放行", id="session"),
                Button("3) 拒绝", id="deny", variant="error"),
            ),
            id="perm-box",
        )

    @on(Button.Pressed, "#once")
    def _allow_once(self) -> None:
        """本次允许：关闭面板并回传 once。"""
        self.dismiss_result("once")

    @on(Button.Pressed, "#session")
    def _allow_session(self) -> None:
        """会话内放行：关闭面板并回传 session。"""
        self.dismiss_result("session")

    @on(Button.Pressed, "#deny")
    def _deny(self) -> None:
        """拒绝本次操作：关闭面板并回传 deny。"""
        self.dismiss_result("deny")

    def on_key(self, event: Key) -> None:
        """Esc 取消；数字 1/2/3 直接选对应审批项，不必鼠标点按钮。"""
        if event.key == "escape":
            self.dismiss_result(None)
        elif event.key in ("1", "numpad1"):
            self.dismiss_result("once")
        elif event.key in ("2", "numpad2"):
            self.dismiss_result("session")
        elif event.key in ("3", "numpad3"):
            self.dismiss_result("deny")


class SessionPickerPanel(FloatingPanel):
    """恢复会话浮层：列出最近会话，选中后回传动作与会话 ID；无会话或取消回传 None。"""

    def __init__(self, sessions: list[dict[str, Any]]) -> None:
        """记录待展示的会话列表（已按保存时间倒序）。"""
        super().__init__()
        self._sessions = sessions
        self.add_class("picker-panel")

    def compose(self) -> Any:
        """组装面板：标题加会话行，每行恢复按钮与删除按钮并列；真实 ID 挂在按钮属性。"""
        rows: list[Any] = []
        if not self._sessions:
            rows.append(Button("（暂无已保存的会话）", id="__none__", disabled=True))
        else:
            for index, data in enumerate(self._sessions):
                sid = str(data.get("session_id", ""))
                saved = str(data.get("saved_at", ""))[:16]
                summary = self._summary(data.get("messages", []))
                resume_btn = Button(f"{sid[:8]} · {saved} · {summary}", id=f"sess-{index}")
                resume_btn.session_id = sid
                del_btn = Button("✕", id=f"del-{index}", variant="error")
                del_btn.session_id = sid
                rows.append(Horizontal(resume_btn, del_btn, classes="picker-row"))
        yield PanelBody(Label("📂 恢复会话", classes="tool-call"), *rows, id="picker-box")

    @staticmethod
    def _summary(messages: list[dict[str, Any]]) -> str:
        """取第一条用户消息作为会话摘要，超长截断。"""
        for msg in messages:
            if msg.get("role") == "user":
                text = str(msg.get("content", "")).strip().replace("\n", " ")
                return text[:24] + ("…" if len(text) > 24 else "")
        return "（无用户消息）"

    @on(Button.Pressed)
    def _picked(self, event: Button.Pressed) -> None:
        """点击：从按钮属性取回 ID；删除按钮标 delete，其余标 resume；占位项回传 None。"""
        sid = getattr(event.button, "session_id", None)
        if not sid:
            self.dismiss_result(None)
            return
        action = "delete" if str(event.button.id).startswith("del-") else "resume"
        self.dismiss_result({"action": action, "session_id": sid})
