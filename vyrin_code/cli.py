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


def _mask_key(api_key: str) -> str:
    """脱敏接口密钥：只留前缀与长度，不回显明文。"""
    key = api_key.strip()
    if not key:
        return "未配置"
    prefix = key[:3]
    return f"{prefix}…（长度 {len(key)}）"


@app.command()
def config() -> None:
    """打印当前配置概览（密钥脱敏，不回显明文）。"""
    cfg = load_config()
    proto = cfg.protocol
    gen = cfg.generation
    rows = [
        ("协议提供商", proto.provider),
        ("模型", proto.model),
        ("接口地址", proto.base_url),
        ("通道", proto.channel),
        ("接口密钥", _mask_key(proto.api_key)),
        ("工作目录", str(cfg.session.workdir)),
        ("权限模式", cfg.permission.mode),
        ("上下文窗口", f"{gen.context_window} tokens"),
        ("最大轮数", str(gen.max_rounds)),
        ("最大输出", f"{gen.max_tokens} tokens"),
        ("会话目录", str(cfg.sessions_dir)),
        ("会话数据库", str(cfg.sessions_db)),
        ("配置文件", str(cfg.config_file)),
    ]
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        typer.echo(f"{label.ljust(width)}  {value}")
    mismatch = proto.protocol_mismatch()
    if mismatch:
        typer.echo(f"\n警告：{mismatch}", err=True)


if __name__ == "__main__":
    app()
