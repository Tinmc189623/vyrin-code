"""命令行入口：typer 装配依赖，启动 Textual 交互式 REPL。"""

from __future__ import annotations

from pathlib import Path

import typer
from loguru import logger

from .config import AppConfig, load_config
from .exceptions import ConfigError
from .ui.app import VyrinApp
from .utils.logging import setup_logging
from . import __version__

app = typer.Typer(
    name="vyrin-code",
    help="终端 Agentic 编码助手：HTTPX 流式对话 + 工具调用循环。",
    add_completion=False,
)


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
    mismatch = config.protocol.protocol_mismatch()
    if mismatch:
        logger.warning(mismatch)
    try:
        config.require_api_key()
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    try:
        VyrinApp(config).run()
    except KeyboardInterrupt:
        logger.info("用户中断，退出")


@app.command()
def version() -> None:
    """打印版本号。"""
    typer.echo(f"Vyrin Code {__version__}")


if __name__ == "__main__":
    app()
