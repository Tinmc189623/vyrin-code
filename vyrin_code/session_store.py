"""会话历史持久化：SQLite 存储会话消息。

每条会话在 sessions 表占一行，消息序列化为 JSON 存到 messages 列；旧版一文件一会话的
JSON 记录在首次访问时一次性迁移入库。Markdown 导出仍写文件到会话目录，不进数据库。
存储只服务于本地续聊，不向外发送。
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import orjson

from .config import AppConfig

# 会话表结构：session_id 作主键，messages 存 orjson 序列化后的消息数组
_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    saved_at TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    workdir TEXT NOT NULL DEFAULT '',
    messages TEXT NOT NULL DEFAULT '[]'
)
"""


def new_session_id() -> str:
    """生成会话 ID：时间戳 + 短随机段，便于按时间排序和人工辨认。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _safe_stem(session_id: str) -> str:
    """过滤会话 ID 里可能造成路径穿越的字符，得到安全文件名主干。"""
    return "".join(ch for ch in session_id if ch.isalnum() or ch == "-")


def _db_path(config: AppConfig) -> Path:
    """返回 SQLite 数据库文件路径，确保父目录存在。"""
    path = config.config_dir / "sessions.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect(config: AppConfig) -> sqlite3.Connection:
    """打开数据库连接并建表；行工厂按列名取值。"""
    conn = sqlite3.connect(_db_path(config))
    conn.row_factory = sqlite3.Row
    conn.execute(_SCHEMA)
    return conn


def _migrate_legacy_json(config: AppConfig, conn: sqlite3.Connection) -> None:
    """把旧版会话目录下的 JSON 文件一次性导入数据库；已存在的会话不覆盖。"""
    legacy_dir = config.sessions_dir
    if not legacy_dir.exists():
        return
    for path in legacy_dir.glob("*.json"):
        try:
            data = orjson.loads(path.read_bytes())
        except orjson.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        sid = str(data.get("session_id") or _safe_stem(path.stem))
        exists = conn.execute(
            "SELECT 1 FROM sessions WHERE session_id = ?", (sid,)
        ).fetchone()
        if exists:
            continue
        messages = orjson.dumps(data.get("messages") or []).decode("utf-8")
        saved_at = str(data.get("saved_at") or datetime.now().isoformat(timespec="seconds"))
        conn.execute(
            """
            INSERT INTO sessions (session_id, saved_at, model, workdir, messages)
            VALUES (?, ?, ?, ?, ?)
            """,
            (sid, saved_at, str(data.get("model") or ""), str(data.get("workdir") or ""), messages),
        )
    conn.commit()


def _open(config: AppConfig) -> sqlite3.Connection:
    """打开连接、建表并完成旧 JSON 迁移，返回连接。"""
    conn = _connect(config)
    _migrate_legacy_json(config, conn)
    return conn


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """把数据库行还原成对外约定的会话字典结构。"""
    try:
        messages = orjson.loads(row["messages"])
    except orjson.JSONDecodeError:
        messages = []
    return {
        "session_id": row["session_id"],
        "saved_at": row["saved_at"],
        "model": row["model"] or "",
        "workdir": row["workdir"] or "",
        "messages": messages,
    }


def export_markdown(
    config: AppConfig,
    session_id: str,
    messages: list[dict[str, Any]],
    model: str = "",
    workdir: str | Path = "",
) -> Path:
    """把会话消息导出为 Markdown 文件，返回写出的路径；system 消息不写入。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        f"# 会话 {session_id}",
        "",
        f"- 模型：{model or '未记录'}",
        f"- 工作目录：{workdir or '未记录'}",
        f"- 导出时间：{now}",
        "",
        "---",
        "",
    ]
    for msg in messages:
        role = msg.get("role")
        content = str(msg.get("content") or "").strip()
        if role == "system":
            continue
        if role == "user":
            lines.append(f"## 👤 用户\n\n{content}\n")
        elif role == "assistant":
            if content:
                lines.append(f"## 🤖 助手\n\n{content}\n")
        elif role == "tool":
            name = str(msg.get("name") or "tool")
            lines.append(f"### 🔧 工具 `{name}`\n\n```\n{content}\n```\n")

    path = config.sessions_dir / f"{_safe_stem(session_id)}-export.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def save_session(
    config: AppConfig,
    session_id: str,
    messages: list[dict[str, Any]],
    model: str = "",
    workdir: str | Path = "",
) -> None:
    """把当前会话消息 upsert 进数据库；目录不可写时抛出异常由上层记录。"""
    payload = orjson.dumps(messages).decode("utf-8")
    saved_at = datetime.now().isoformat(timespec="seconds")
    conn = _open(config)
    try:
        conn.execute(
            """
            INSERT INTO sessions (session_id, saved_at, model, workdir, messages)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                saved_at = excluded.saved_at,
                model = excluded.model,
                workdir = excluded.workdir,
                messages = excluded.messages
            """,
            (session_id, saved_at, model, str(workdir), payload),
        )
        conn.commit()
    finally:
        conn.close()


def load_session(config: AppConfig, session_id: str) -> dict[str, Any] | None:
    """按 ID 读取会话；记录不存在返回 None。"""
    conn = _open(config)
    try:
        row = conn.execute(
            "SELECT * FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return _row_to_dict(row)


def delete_session(config: AppConfig, session_id: str) -> bool:
    """删除指定会话的数据库记录及其 Markdown 导出；返回是否存在被删除的记录。"""
    conn = _open(config)
    try:
        cur = conn.execute("DELETE FROM sessions WHERE session_id = ?", (session_id,))
        removed = cur.rowcount > 0
        conn.commit()
    finally:
        conn.close()
    md_path = config.sessions_dir / f"{_safe_stem(session_id)}-export.md"
    if md_path.exists():
        md_path.unlink()
    return removed


def latest_session(config: AppConfig) -> dict[str, Any] | None:
    """读取最近保存的一条含消息的会话；空库或全部损坏返回 None。"""
    conn = _open(config)
    try:
        row = conn.execute(
            "SELECT * FROM sessions ORDER BY saved_at DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    data = _row_to_dict(row)
    return data if data["messages"] else None


def list_sessions(config: AppConfig) -> list[dict[str, Any]]:
    """按保存时间倒序列出全部会话摘要。"""
    conn = _open(config)
    try:
        rows = conn.execute(
            "SELECT * FROM sessions ORDER BY saved_at DESC"
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_dict(row) for row in rows]
