"""项目级记忆条目：按工作目录分组存放到 ~/.vyrin/projects/<slug>/memory/。

每个条目是一个 Markdown 文件，条目名仅允许字母数字、连字符、下划线。
启动会话时由上下文加载把全部条目并入系统提示；写 / 列 / 删由配套工具调用。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loguru import logger

from ..config import CONFIG_DIR, AppConfig
from ..exceptions import ToolError

_SUFFIX = ".md"
# 条目名：字母数字开头，可含连字符、下划线
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


@dataclass(slots=True)
class MemoryEntry:
    """一条已保存的项目记忆：条目名、文件路径与更新时间。"""

    name: str
    file: Path
    updated_at: str


def project_slug(workdir: Path) -> str:
    """把工作目录绝对路径转成安全目录名：每个非字母数字字符替换为连字符。"""
    raw = str(workdir.resolve())
    slug = re.sub(r"[^A-Za-z0-9]", "-", raw).strip("-").lower()
    return slug or "default"


def memory_dir(config: AppConfig) -> Path:
    """当前工作目录对应的记忆目录（不存在时不自动创建）。"""
    return CONFIG_DIR / "projects" / project_slug(config.session.workdir) / "memory"


def _entry_path(config: AppConfig, name: str) -> Path:
    """按条目名拼出文件路径；非法名抛 ToolError，同时拦截路径穿越。"""
    clean = name.strip()
    if not _NAME_RE.match(clean):
        raise ToolError("记忆条目名非法：仅支持字母数字、连字符、下划线，需字母数字开头")
    return memory_dir(config) / f"{clean}{_SUFFIX}"


def list_entries(config: AppConfig) -> list[MemoryEntry]:
    """列出记忆目录下全部 .md 条目，按名称排序；目录缺失返回空列表。"""
    base = memory_dir(config)
    if not base.is_dir():
        return []
    entries: list[MemoryEntry] = []
    try:
        files = sorted(base.glob(f"*{_SUFFIX}"))
    except OSError as exc:
        logger.warning("记忆目录遍历失败 {}：{}", base, exc)
        return []
    for file in files:
        if not file.is_file():
            continue
        name = file.stem
        try:
            mtime = datetime.fromtimestamp(file.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        except OSError:
            mtime = ""
        entries.append(MemoryEntry(name=name, file=file, updated_at=mtime))
    return entries


def read_entry(config: AppConfig, name: str) -> str:
    """读取一条记忆正文；条目不存在抛 ToolError。"""
    path = _entry_path(config, name)
    if not path.is_file():
        raise ToolError(f"未找到记忆条目：{name}")
    return path.read_text(encoding="utf-8", errors="replace").strip()


def write_entry(config: AppConfig, name: str, content: str) -> MemoryEntry:
    """写入或覆盖一条记忆条目；记忆目录不存在则逐级创建。"""
    path = _entry_path(config, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content.strip() + "\n", encoding="utf-8")
    logger.info("已写入记忆条目：{}", path)
    return MemoryEntry(
        name=path.stem,
        file=path,
        updated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )


def delete_entry(config: AppConfig, name: str) -> bool:
    """删除一条记忆条目；条目不存在返回 False。"""
    path = _entry_path(config, name)
    if not path.is_file():
        return False
    path.unlink()
    return True


def load_memory(config: AppConfig) -> str:
    """把全部记忆条目分段拼接成上下文文本；目录缺失或为空返回空串。"""
    blocks: list[str] = []
    for entry in list_entries(config):
        body = read_entry(config, entry.name)
        if body:
            blocks.append(f"## 项目记忆（{entry.name}）\n{body}")
    return "\n\n".join(blocks)
