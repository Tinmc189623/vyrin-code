"""命令行入口：typer 装配依赖，启动交互式 REPL。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import typer
from loguru import logger

from .agent.loop import AgentSession
from .config import AppConfig, load_config
from .exceptions import ConfigError, LLMRequestError
from .llm.client import LLMClient
from .mcp import McpManager
from .tools.base import ToolContext
from .tools import build_registry
from .ui.renderer import TerminalUI
from .utils.logging import setup_logging
from . import __version__

app = typer.Typer(
    name="vyrin-code",
    help="终端 Agentic 编码助手：HTTPX 流式对话 + 工具调用循环。",
    add_completion=False,
)


async def run_repl(config: AppConfig) -> None:
    """启动交互式会话循环，解析斜杠命令并调度 Agent。"""
    context = ToolContext(config)
    registry = build_registry(context)
    mcp = McpManager(config, registry)
    await mcp.discover_and_register()
    mcp_context = mcp.mcp_summary()
    client = LLMClient(config)
    ui = TerminalUI(config)
    session = AgentSession(config, registry, client, ui, mcp_context=mcp_context)

    ui.show_welcome()

    try:
        while True:
            try:
                text = await ui.prompt_user()
            except (KeyboardInterrupt, EOFError):
                break

            text = text.strip()
            if not text:
                continue

            # ---- 斜杠命令 ----
            if text in ("/exit", "/quit", "/q"):
                break
            if text == "/clear":
                session.clear()
                ui.notify("会话历史已清空")
                continue
            if text == "/compact" or text.startswith("/compact "):
                parts = text.split(maxsplit=1)
                focus = parts[1].strip() if len(parts) > 1 else None
                try:
                    count = await session.compact(focus)
                    ui.notify(f"已压缩会话历史，当前 {count} 条消息")
                except LLMRequestError as exc:
                    ui.error(f"摘要压缩失败：[{exc.status_code}] {exc.detail[:200]}")
                continue
            if text == "/help":
                ui.show_help()
                continue
            if text == "/tools":
                ui.list_tools(registry)
                continue
            if text == "/skills":
                await ui.list_skills()
                continue
            if text.startswith("/model"):
                parts = text.split(maxsplit=1)
                if len(parts) < 2 or not parts[1].strip():
                    ui.warn("用法：/model <模型名>")
                    continue
                config.protocol.model = parts[1].strip()
                ui.notify(f"模型已切换为 {config.protocol.model}")
                continue
            if text.startswith("/"):
                ui.warn(f"未知命令：{text}")
                continue

            # ---- 普通对话，进入 Agent 循环 ----
            try:
                await session.submit(text)
            except LLMRequestError as exc:
                ui.error(f"接口请求失败：[{exc.status_code}] {exc.detail[:200]}")
            except ConfigError as exc:
                ui.error(str(exc))
                break
            except Exception as exc:  # 顶层兜底，记录后回到输入态
                logger.exception("会话未捕获异常")
                ui.error(f"运行异常：{type(exc).__name__}: {exc}")
    finally:
        await mcp.close()


@app.command()
def repl(
    model: str = typer.Option(default=None, help="覆盖默认模型名"),
    workdir: str = typer.Option(default=None, help="覆盖工作目录"),
    provider: str = typer.Option(default=None, help="覆盖协议提供商：openai / anthropic / ollama / piyanxiang"),
    debug: bool = typer.Option(default=False, help="开启 DEBUG 级别日志"),
) -> None:
    """启动 Vyrin Code 交互式 REPL。"""
    config = load_config()
    if model:
        config.protocol.model = model
    if workdir:
        config.session.workdir = Path(workdir).expanduser().resolve()
        if not config.session.workdir.is_dir():
            typer.echo(f"工作目录不存在：{config.session.workdir}", err=True)
            raise typer.Exit(code=1)
    if provider:
        normalized = provider.strip().lower()
        normalized = {"piyan": "piyanxiang"}.get(normalized, normalized)
        if normalized not in {"openai", "anthropic", "ollama", "piyanxiang"}:
            typer.echo(f"不支持的协议提供商：{provider}（可选 openai / anthropic / ollama / piyanxiang）", err=True)
            raise typer.Exit(code=1)
        config.protocol.provider = normalized

    setup_logging(config.log_dir, debug=debug)
    try:
        config.require_api_key()
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    try:
        asyncio.run(run_repl(config))
    except KeyboardInterrupt:
        logger.info("收到中断信号，退出")


@app.command()
def version() -> None:
    """打印版本号。"""
    typer.echo(f"Vyrin Code {__version__}")


if __name__ == "__main__":
    app()
