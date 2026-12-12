"""会话历史持久化：分配会话 ID，退出时把消息落盘到 ~/.vyrin/sessions。

每条会话一个 JSON 文件，按保存时间排序；启动时自动恢复最近一条。
存储只服务于本地续聊，不向外发送。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import orjson

from .config import AppConfig


def new_session_id() -> str:
    """生成会话 ID：时间戳 + 短随机段，便于按时间排序和人工辨认。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _safe_path(config: AppConfig, session_id: str) -> Path:
    """把会话 ID 收敛成安全文件名，过滤可能造成路径穿越的字符。"""
    safe = "".join(ch for ch in session_id if ch.isalnum() or ch == "-")
    return config.sessions_dir / f"{safe}.json"


def save_session(
    config: AppConfig,
    session_id: str,
    messages: list[dict[str, Any]],
    model: str = "",
    workdir: str | Path = "",
) -> None:
    """把当前会话消息写入磁盘；目录不可写时抛出异常由上层记录。"""
    payload = {
        "session_id": session_id,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "workdir": str(workdir),
        "messages": messages,
    }
    path = _safe_path(config, session_id)
    path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))


def load_session(config: AppConfig, session_id: str) -> dict[str, Any] | None:
    """按 ID 读取会话；文件缺失或损坏返回 None。"""
    path = _safe_path(config, session_id)
    if not path.exists():
        return None
    try:
        return orjson.loads(path.read_bytes())
    except orjson.JSONDecodeError:
        return None


def latest_session(config: AppConfig) -> dict[str, Any] | None:
    """读取最近保存的一条含消息的会话；目录为空或全部损坏返回 None。"""
    files = sorted(
        config.sessions_dir.glob("*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in files:
        try:
            data = orjson.loads(path.read_bytes())
        except orjson.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("messages"):
            return data
    return None


def list_sessions(config: AppConfig) -> list[dict[str, Any]]:
    """按保存时间倒序列出全部可读会话摘要。"""
    files = sorted(
        config.sessions_dir.glob("*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    result: list[dict[str, Any]] = []
    for path in files:
        try:
            data = orjson.loads(path.read_bytes())
        except orjson.JSONDecodeError:
            continue
        if isinstance(data, dict):
            result.append(data)
    return result
