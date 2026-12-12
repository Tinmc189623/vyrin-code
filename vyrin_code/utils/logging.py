"""loguru 日志初始化：控制台轻量输出，明细落本地日志文件。"""

from __future__ import annotations

from pathlib import Path

from loguru import logger


def setup_logging(log_dir: Path, debug: bool = False) -> None:
    """配置日志 sink，重复调用先清空旧 handler，避免控制台重复打印。"""
    logger.remove()
    level = "DEBUG" if debug else "INFO"
    logger.add(
        log_dir / "vyrin-code.log",
        level="DEBUG",
        rotation="5 MB",
        retention="7 days",
        encoding="utf-8",
        enqueue=True,
    )
    logger.add(
        lambda msg: print(msg, end=""),
        level=level,
        format="<level>{time:HH:mm:ss}</level> | {level:<7} | {message}",
        filter=lambda record: record["level"].no >= 20,
    )
