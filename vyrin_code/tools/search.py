"""代码搜索工具：文件名 glob 匹配与正则全文检索。"""

from __future__ import annotations

import asyncio
import fnmatch
import re
from pathlib import Path
from typing import Any, ClassVar

import pathspec
from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from .base import BaseTool, ToolContext, resolve_path

# 检索时一律跳过的目录名
SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "dist", "build",
    ".idea", ".vscode", ".mypy_cache", ".pytest_cache", ".npm", ".cache",
    ".tox", ".eggs", "*.egg-info",
}
# 视为二进制、不参与文本检索的后缀
BINARY_SUFFIXES = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".zip", ".tar", ".gz",
    ".pdf", ".exe", ".dll", ".so", ".pyc", ".mp3", ".mp4", ".woff", ".woff2",
    ".ttf", ".otf", ".bin", ".class", ".jar",
}
MAX_MATCHES = 200
# 单文件超过该大小（字节）跳过，避免把大文件灌进检索
MAX_FILE_BYTES = 512 * 1024
# 命中行展示截断长度
MAX_LINE_LEN = 160


def _load_gitignore(ctx: ToolContext) -> pathspec.PathSpec:
    """读取工作目录下的 .gitignore，构造忽略规则；没有文件时返回空规则。"""
    ignore_file = ctx.config.session.workdir / ".gitignore"
    if ignore_file.is_file():
        lines = ignore_file.read_text(encoding="utf-8", errors="replace").splitlines()
        return pathspec.GitIgnoreSpec.from_lines(lines)
    return pathspec.GitIgnoreSpec.from_lines([])


def _is_skipped(path: Path, root: Path, spec: pathspec.PathSpec) -> bool:
    """统一跳过规则：跳过目录、二进制后缀与 gitignore 命中。"""
    rel = path.relative_to(root)
    if any(part in SKIP_DIRS for part in rel.parts):
        return True
    if path.suffix.lower() in BINARY_SUFFIXES:
        return True
    return spec.match_file(rel.as_posix())


class GlobArgs(BaseModel):
    """glob_files 入参校验模型。"""

    pattern: str = Field(description="glob 模式，如 **/*.py")
    path: str = Field(default=".", description="检索根目录")


class GlobFilesTool(BaseTool):
    """按 glob 模式列出匹配文件。"""

    name: ClassVar[str] = "glob_files"
    description: ClassVar[str] = "按文件名 glob 模式查找文件（支持 ** 递归），返回相对路径列表；自动跳过依赖目录、二进制与忽略文件。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob 模式，例如 **/*.py"},
            "path": {"type": "string", "description": "检索根目录（目录路径，不要传具体文件），默认当前目录"},
        },
        "required": ["pattern"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = GlobArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.pattern.strip():
            raise ToolArgumentError("pattern 不能为空")

        root = resolve_path(ctx, parsed.path)
        if not root.is_dir():
            raise ToolError(f"目录不存在：{root}（path 需为目录路径，不能传具体文件）")
        spec = _load_gitignore(ctx)

        matched = await asyncio.to_thread(
            self._collect, root, spec, parsed.pattern, ctx.config.session.workdir
        )

        if not matched:
            return f"未匹配到文件：{parsed.pattern}"
        return f"🔎 匹配 {len(matched)} 个文件:\n" + "\n".join(matched)

    @staticmethod
    def _collect(root: Path, spec: pathspec.PathSpec, pattern: str, workdir: Path) -> list[str]:
        """同步遍历收集匹配文件（放进线程池执行）。"""
        matched: list[str] = []
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if _is_skipped(path, root, spec):
                continue
            if pattern != "*" and not fnmatch.fnmatch(path.name, pattern):
                continue
            matched.append(path.relative_to(workdir).as_posix())
            if len(matched) >= MAX_MATCHES:
                break
        return matched


class SearchArgs(BaseModel):
    """search_text 入参校验模型。"""

    pattern: str = Field(description="正则表达式")
    path: str = Field(default=".", description="检索根目录")
    glob: str = Field(default="*", description="文件名过滤 glob，如 *.py")
    max_results: int = Field(default=100, ge=1, le=MAX_MATCHES)


class SearchTextTool(BaseTool):
    """正则全文检索，输出 文件:行号:命中内容。"""

    name: ClassVar[str] = "search_text"
    description: ClassVar[str] = "在目录内按正则搜索文本，返回命中的文件、行号与行内容；支持 glob 过滤后缀，自动跳过二进制与超大文件。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则表达式"},
            "path": {"type": "string", "description": "检索根目录（目录路径，不要传具体文件），默认当前目录"},
            "glob": {"type": "string", "description": "文件名过滤，默认 *"},
            "max_results": {"type": "integer", "description": "最多返回条数"},
        },
        "required": ["pattern"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = SearchArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.pattern.strip():
            raise ToolArgumentError("pattern 不能为空")

        try:
            regex = re.compile(parsed.pattern)
        except re.error as exc:
            raise ToolError(f"正则表达式非法：{exc}") from exc

        root = resolve_path(ctx, parsed.path)
        if not root.is_dir():
            raise ToolError(f"目录不存在：{root}（path 需为目录路径，不能传具体文件）")
        spec = _load_gitignore(ctx)

        hits = await asyncio.to_thread(
            self._search, root, spec, regex, parsed.glob, parsed.max_results,
            ctx.config.session.workdir,
        )

        if not hits:
            return f"正则未命中：{parsed.pattern}"
        return f"🔎 命中 {len(hits)} 处:\n" + "\n".join(hits)

    @staticmethod
    def _search(
        root: Path,
        spec: pathspec.PathSpec,
        regex: re.Pattern[str],
        glob: str,
        max_results: int,
        workdir: Path,
    ) -> list[str]:
        """同步遍历并检索命中行（放进线程池执行）。"""
        hits: list[str] = []
        for path in root.rglob("*"):
            if len(hits) >= max_results:
                break
            if not path.is_file() or _is_skipped(path, root, spec):
                continue
            if glob != "*" and not fnmatch.fnmatch(path.name, glob):
                continue

            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            rel = path.relative_to(workdir).as_posix()
            for lineno, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    hits.append(f"{rel}:{lineno}: {line.strip()[:MAX_LINE_LEN]}")
                    if len(hits) >= max_results:
                        break
        return hits
