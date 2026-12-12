"""终端 UI：rich 渲染工具调用与结果，prompt_toolkit 采集用户输入。"""

from __future__ import annotations

import re
import sys

import orjson
from loguru import logger
from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import HTML
from prompt_toolkit.history import FileHistory
from rich import box
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from ..config import AppConfig
from ..llm.client import ToolCall
from ..skills import discover
from ..tools.base import ToolRegistry

# 工具参数在面板里的展示上限
MAX_ARGS_PREVIEW = 2000
# 工具结果在面板里的展示行数
MAX_RESULT_LINES = 30
# 会话标题最大字符数（模型生成标题）
MAX_TITLE_LEN = 12
# 用户提示词临时填入标题时的截断长度
MAX_RAW_TITLE_LEN = 40
# 启动时的默认终端标题（应用名）
DEFAULT_TITLE = "Vyrin Code"

# 配色：品牌青、次级灰、成功、警告、错误
BRAND = "cyan"
DIM = "dim"
SUCCESS = "green"
WARN = "yellow"
ERROR = "red"
# Markdown 代码块语法高亮主题（终端 256 色可读）
MARKDOWN_CODE_THEME = "ansi_dark"

# 判定为错误/拒绝结果的前缀
_ERROR_PREFIXES = (
    "[权限拒绝]",
    "[工具错误]",
    "[工具异常]",
    "[错误]",
    "[MCP",
)


def _is_error_output(text: str) -> bool:
    """判断工具结果是否属于错误或被拒绝的返回。"""
    head = text.lstrip()
    return any(head.startswith(prefix) for prefix in _ERROR_PREFIXES)


# 围栏代码块：整体保护，块内 URL 不做链接化处理
_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
# 已写好的 Markdown 链接：[文字](地址)
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)")
# 裸 http(s) 地址；结尾排除空白、尖括号、引号、括号与常见中英文标点
_URL_RE = re.compile(r"https?://[^\s<>\]\"'()，。、；：！？]+")
# 数学公式：块级 $$...$$ 优先，其次行内 $...$；跨行块级允许换行
_MATH_RE = re.compile(
    r"\$\$(?P<block>.+?)\$\$|\$(?P<inline>[^\$\n]+?)\$", re.DOTALL
)
# 数学公式终端着色样式：斜体品红，与普通正文区分
MATH_STYLE = "italic bright_magenta"


def _convert_math(latex: str) -> str:
    """把公式体从 LaTeX 转成 Unicode 纯文本；转换失败时回退原文，去掉定界符。"""
    try:
        from pylatexenc.latex2text import LatexNodes2Text

        return LatexNodes2Text().latex_to_text(latex).strip()
    except Exception as exc:  # 公式解析异常不打断整段渲染
        logger.debug("数学公式转换失败：{}", exc)
        return latex.strip()


def _split_math(text: str) -> list[tuple[str, str]]:
    """按数学公式切分文本，返回 [(kind, text)]；kind 为 text 或 math。"""
    parts: list[tuple[str, str]] = []
    last = 0
    for match in _MATH_RE.finditer(text):
        if match.start() > last:
            parts.append(("text", text[last : match.start()]))
        body = match.group("block")
        if body is None:
            body = match.group("inline")
        parts.append(("math", body))
        last = match.end()
    if last < len(text):
        parts.append(("text", text[last:]))
    return parts


def _protect_fences(text: str) -> tuple[str, list[str]]:
    """把围栏代码块整体替换成占位符，返回保护后文本与原始块列表。"""
    fences: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        fences.append(match.group(0))
        return f"\x00F{len(fences) - 1}\x00"

    return _FENCE_RE.sub(_stash, text), fences


def _restore_fences(text: str, fences: list[str]) -> str:
    """把围栏占位符还原为原始代码块文本。"""
    for index, fence in enumerate(fences):
        text = text.replace(f"\x00F{index}\x00", fence)
    return text


def _linkify_urls(text: str) -> str:
    """把正文里的裸 URL 补成 Markdown 链接；已有 [文字](地址) 与代码块内地址保持原样。"""
    placeholders: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        placeholders.append(match.group(0))
        return f"\x00L{len(placeholders) - 1}\x00"

    # 保护已有 Markdown 链接，避免被二次包裹
    protected = _MD_LINK_RE.sub(_stash, text)

    def _wrap(match: re.Match[str]) -> str:
        url = match.group(0)
        return f"[{url}]({url})"

    protected = _URL_RE.sub(_wrap, protected)

    # 逆序还原已有链接占位符
    for index in range(len(placeholders) - 1, -1, -1):
        protected = protected.replace(f"\x00L{index}\x00", placeholders[index])
    return protected


class TerminalUI:
    """会话内所有终端交互的统一出口。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        # legacy_windows 显式关闭：让新版 Windows 终端输出 OSC8 超链接序列，链接才可点
        self.console = Console(highlight=False, legacy_windows=False)
        history_path = config.config_dir / "history.txt"
        self._session: PromptSession[str] = PromptSession(
            history=FileHistory(str(history_path)),
            mouse_support=False,
        )
        self._stream_buffer = ""
        self.set_window_title(DEFAULT_TITLE)

    async def stream_token(self, piece: str) -> None:
        """流式接收模型文本片段，累积到缓冲，整段结束后统一按 Markdown 渲染。"""
        self._stream_buffer += piece

    def render_markdown(self, text: str) -> None:
        """解析 Markdown 并着色渲染：标题、代码块、列表、引用、加粗、行内码、可点击链接与数学公式。"""
        protected, fences = _protect_fences(text)
        linked = _linkify_urls(protected)
        for kind, part in _split_math(linked):
            if not part.strip():
                continue
            part = _restore_fences(part, fences)
            if kind == "math":
                self.console.print(Text(_convert_math(part), style=MATH_STYLE))
                continue
            try:
                self.console.print(
                    Markdown(part, code_theme=MARKDOWN_CODE_THEME, justify="left", hyperlinks=True)
                )
            except Exception as exc:
                # 单段 Markdown 解析/打印失败时降级纯文本，避免整轮正文被中断
                logger.debug("Markdown 段渲染失败，降级纯文本：{}", exc)
                self.console.print(Text(part, style=DIM))

    def clear_stream(self) -> None:
        """丢弃尚未渲染的流式缓冲，避免跨轮文本混叠。"""
        self._stream_buffer = ""

    def finish_assistant(self) -> None:
        """一轮应答结束：换行并清空流式缓冲。"""
        self.console.print()
        self._stream_buffer = ""

    def set_window_title(self, title: str, max_len: int = MAX_TITLE_LEN) -> None:
        """设置终端窗口标题，跨平台：OSC 序列兼容 Linux/macOS 与新版 Windows 终端，旧版 Windows 控制台用 API 兜底。"""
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
            except Exception as exc:
                logger.debug("控制台标题设置失败：{}", exc)

    def render_tool_call(self, call: ToolCall) -> None:
        """渲染一次工具调用：工具名亮色加粗，入参 JSON 用次级色。"""
        try:
            args_text = orjson.dumps(
                call.arguments, option=orjson.OPT_INDENT_2
            ).decode("utf-8")
        except orjson.JSONEncodeError:
            args_text = str(call.arguments)
        if len(args_text) > MAX_ARGS_PREVIEW:
            args_text = args_text[:MAX_ARGS_PREVIEW] + "\n……（参数已截断）"

        body = Text()
        body.append(call.name, style=f"bold {BRAND}")
        body.append("\n" + args_text, style=DIM)
        self.console.print(Panel(body, title="🔧 工具调用", border_style=BRAND))

    def render_tool_result(self, output: str) -> None:
        """渲染工具返回结果；错误/拒绝结果用错误色，正常结果用次级色，超长折叠省略。"""
        if not output.strip():
            output = "（无输出）"
        lines = output.splitlines()
        shown = "\n".join(lines[:MAX_RESULT_LINES])
        if len(lines) > MAX_RESULT_LINES:
            shown += f"\n……（其余 {len(lines) - MAX_RESULT_LINES} 行已省略）"

        is_error = _is_error_output(output)
        style = ERROR if is_error else DIM
        title = "⚠ 工具结果" if is_error else "📤 工具结果"
        self.console.print(Panel(Text(shown, style=style), title=title, border_style=style))

    async def ask_permission(self, call: ToolCall) -> str:
        """审批一次工具调用，返回 once（本次允许）/ session（会话内放行）/ deny（拒绝）。"""
        try:
            args_text = orjson.dumps(call.arguments, option=orjson.OPT_INDENT_2).decode("utf-8")
        except orjson.JSONEncodeError:
            args_text = str(call.arguments)

        body = Text()
        body.append("工具：", style=DIM)
        body.append(call.name, style=f"bold {WARN}")
        body.append("\n" + args_text, style=DIM)
        self.console.print(Panel(body, title="🔐 权限审批", border_style=WARN))

        options = Text()
        options.append("1) ", style=f"bold {WARN}")
        options.append("允许本次    ")
        options.append("2) ", style=f"bold {WARN}")
        options.append("会话内允许该工具    ")
        options.append("3) ", style=f"bold {WARN}")
        options.append("拒绝")
        self.console.print(options)

        answer = (await self._session.prompt_async(HTML(f"<{WARN}>选择：</{WARN}> "))).strip()
        if answer == "2":
            return "session"
        if answer == "3":
            return "deny"
        return "once"

    async def prompt_user(self) -> str:
        """采集一行用户输入，提示符用品牌色，命令历史落盘到配置目录。"""
        return await self._session.prompt_async(HTML(f"<{BRAND}>❯</{BRAND}> "))

    def notify(self, text: str) -> None:
        """普通信息提示，黄色。"""
        self.console.print(f"[{WARN}]ℹ {text}[/]")

    def warn(self, text: str) -> None:
        """警告提示，黄色加粗前缀。"""
        self.console.print(f"[{WARN}]⚠ {text}[/]")

    def error(self, text: str) -> None:
        """错误提示，红色。"""
        self.console.print(f"[{ERROR}]✖ {text}[/]")

    def show_welcome(self) -> None:
        """启动横幅：品牌标题、模型与工作目录 key-value 排版。"""
        body = Text()
        body.append("Vyrin Code", style=f"bold {BRAND}")
        body.append("  终端编码助手", style=DIM)
        body.append("\n")
        body.append("模型", style=DIM)
        body.append(f"  {self.config.protocol.model}", style=SUCCESS)
        body.append("\n")
        body.append("目录", style=DIM)
        body.append(f"  {self.config.session.workdir}", style=DIM)
        self.console.print(Panel(body, title="👋 欢迎", border_style=SUCCESS))
        self.console.print("输入 /help 查看斜杠命令，/exit 退出。\n")

    def show_help(self) -> None:
        """列出全部斜杠命令，名称与说明两列对齐。"""
        rows = [
            ("/help", "显示本帮助"),
            ("/tools", "列出当前可用工具"),
            ("/skills", "列出当前可用技能"),
            ("/model <名称>", "切换对话模型"),
            ("/clear", "清空会话历史"),
            ("/compact [重点]", "摘要压缩会话历史，可带聚焦指令"),
            ("/exit", "退出 Vyrin Code"),
        ]
        table = Table(box=box.ROUNDED, expand=False, title="斜杠命令", border_style=BRAND)
        table.add_column("命令", style=f"bold {BRAND}")
        table.add_column("说明", style=DIM)
        for command, description in rows:
            table.add_row(command, description)
        self.console.print(table)

    def list_tools(self, registry: ToolRegistry) -> None:
        """打印注册表内全部工具名与描述，两列对齐。"""
        table = Table(box=box.ROUNDED, expand=False, title="可用工具", border_style="magenta")
        table.add_column("名称", style=f"bold {BRAND}")
        table.add_column("说明", style=DIM)
        for tool in sorted(registry.all_tools(), key=lambda t: t.name):
            table.add_row(tool.name, tool.description)
        self.console.print(table)

    async def list_skills(self) -> None:
        """打印全部已发现技能：名称、来源与简介，两列对齐。"""
        skills = discover(self.config)
        if not skills:
            self.notify("当前未发现可用技能。")
            return
        table = Table(box=box.ROUNDED, expand=False, title="可用技能", border_style=BRAND)
        table.add_column("名称", style=f"bold {BRAND}")
        table.add_column("来源", style=DIM)
        table.add_column("说明", style=DIM)
        for skill in skills:
            table.add_row(skill.name, skill.source, skill.description or "（无简介）")
        self.console.print(table)
