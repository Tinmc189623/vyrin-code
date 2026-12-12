"""项目本地指令文档加载：启动会话时把工作目录下的约定文档并入系统上下文。"""

from __future__ import annotations

from pathlib import Path

from loguru import logger

# 按顺序查找的项目指令文档名；命中存在的文件就读入
DOC_NAMES = ("AGENTS.md", "AGENT.md", "VYRIN.md")


def _read_doc(path: Path) -> str | None:
    """读取单个文档；不存在或读取失败时返回 None，不打断会话启动。"""
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("项目文档读取失败 {}：{}", path.name, exc)
        return None


def load_project_docs(workdir: Path) -> str:
    """汇总工作目录下存在的指令文档，按文件名标题分段返回；全部缺失时返回空串。"""
    blocks: list[str] = []
    for name in DOC_NAMES:
        body = _read_doc(workdir / name)
        if body:
            blocks.append(f"## 项目指令文档（{name}）\n{body}")
    return "\n\n".join(blocks)
