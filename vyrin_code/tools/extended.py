"""扩展编码工具：目录树、代码统计、文件移动/复制/删除、Git 历史与分支、HTTP 抓取、环境概览。"""

from __future__ import annotations

import asyncio
import difflib
import platform
import shutil
import socket
from pathlib import Path
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from .base import BaseTool, ToolContext, resolve_path
from .filesystem import MAX_READ_BYTES, _looks_binary
from .search import MAX_FILE_BYTES, _is_skipped, _load_gitignore

# 目录树最多展示的条目数，避免超大工程刷屏
MAX_TREE_ENTRIES = 500
# HTTP 抓取默认返回字节上限
MAX_FETCH_BYTES = 64 * 1024
# HTTP 请求超时秒数
FETCH_TIMEOUT = 20.0


def _human_size(size: int) -> str:
    """字节数转易读单位。"""
    units = ("B", "KB", "MB", "GB", "TB")
    value = float(size)
    for index, unit in enumerate(units):
        if value < 1024 or index == len(units) - 1:
            return f"{size}B" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{size}B"


# --------------------------------------------------------------------------- #
# 只读：目录树与代码统计
# --------------------------------------------------------------------------- #


class FileTreeArgs(BaseModel):
    """file_tree 入参校验模型。"""

    path: str = Field(default=".", description="目录路径，默认当前目录")
    max_depth: int = Field(default=4, ge=1, le=10, description="最大递归深度")


class FileTreeTool(BaseTool):
    """以树形结构概览目录，目录优先，附文件大小与汇总。"""

    name: ClassVar[str] = "file_tree"
    description: ClassVar[str] = "以树形结构列出指定目录的文件与子目录（目录优先、附文件大小），可限制递归深度；自动跳过依赖目录、二进制与忽略文件。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目录路径，默认当前目录"},
            "max_depth": {"type": "integer", "description": "最大递归深度，默认 4"},
        },
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = FileTreeArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        root = resolve_path(ctx, parsed.path)
        if not root.is_dir():
            raise ToolError(f"目录不存在：{root}")
        spec = _load_gitignore(ctx)

        lines, file_count, total_bytes = await asyncio.to_thread(
            self._walk, root, spec, parsed.max_depth
        )
        if not lines:
            return f"目录为空或全部被忽略：{root}"
        summary = f"共 {len(lines)} 项 · {file_count} 个文件 · {_human_size(total_bytes)}"
        return f"🌲 {root.name}\n" + "\n".join(lines[:MAX_TREE_ENTRIES]) + f"\n{summary}"

    @staticmethod
    def _walk(
        root: Path, spec: Any, max_depth: int
    ) -> tuple[list[str], int, int]:
        """递归生成树形行（放进线程池执行）。"""
        lines: list[str] = []
        file_count = 0
        total_bytes = 0

        def visit(dir_path: Path, prefix: str, depth: int) -> None:
            nonlocal file_count, total_bytes
            if depth > max_depth or len(lines) >= MAX_TREE_ENTRIES:
                return
            entries = [
                e for e in dir_path.iterdir() if not _is_skipped(e, root, spec)
            ]
            entries.sort(key=lambda e: (not e.is_dir(), e.name.lower()))
            for index, entry in enumerate(entries):
                connector = "└─" if index == len(entries) - 1 else "├─"
                child_prefix = prefix + ("   " if connector == "└─" else "│  ")
                if entry.is_dir():
                    lines.append(f"{prefix}{connector} {entry.name}/")
                    visit(entry, child_prefix, depth + 1)
                else:
                    size = entry.stat().st_size
                    total_bytes += size
                    file_count += 1
                    lines.append(f"{prefix}{connector} {entry.name} ({_human_size(size)})")

        visit(root, "", 1)
        return lines, file_count, total_bytes


class CodeStatsArgs(BaseModel):
    """code_stats 入参校验模型。"""

    path: str = Field(default=".", description="统计根目录")
    glob: str = Field(default="*", description="文件名过滤 glob，如 *.py")


class CodeStatsTool(BaseTool):
    """统计文本文件数量、总行数与按后缀分组的规模。"""

    name: ClassVar[str] = "code_stats"
    description: ClassVar[str] = "统计目录内文本文件数量、总行数与字节数，并按文件后缀分组汇总；自动跳过依赖目录、二进制与超大文件。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "统计根目录，默认当前目录"},
            "glob": {"type": "string", "description": "文件名过滤 glob，默认 *"},
        },
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = CodeStatsArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        root = resolve_path(ctx, parsed.path)
        if not root.is_dir():
            raise ToolError(f"目录不存在：{root}")
        spec = _load_gitignore(ctx)

        stats = await asyncio.to_thread(self._collect, root, spec, parsed.glob)
        file_count, total_lines, total_bytes, by_suffix = stats
        if file_count == 0:
            return f"未统计到文本文件：{root}"

        lines = [f"📊 {root}", f"文件数：{file_count}，总行数：{total_lines}，总大小：{_human_size(total_bytes)}"]
        for suffix, (count, lines_n, bytes_n) in sorted(by_suffix.items()):
            label = suffix or "（无后缀）"
            lines.append(f"- {label}：{count} 个文件，{lines_n} 行，{_human_size(bytes_n)}")
        return "\n".join(lines)

    @staticmethod
    def _collect(
        root: Path, spec: Any, glob: str
    ) -> tuple[int, int, int, dict[str, tuple[int, int, int]]]:
        """遍历收集按后缀聚合的行数与字节（放进线程池执行）。"""
        import fnmatch

        by_suffix: dict[str, tuple[int, int, int]] = {}
        file_count = total_lines = total_bytes = 0

        for path in root.rglob("*"):
            if not path.is_file() or _is_skipped(path, root, spec):
                continue
            if glob != "*" and not fnmatch.fnmatch(path.name, glob):
                continue
            try:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            suffix = path.suffix.lower()
            line_n = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            count, lines_n, bytes_n = by_suffix.get(suffix, (0, 0, 0))
            by_suffix[suffix] = (count + 1, lines_n + line_n, bytes_n + size)
            file_count += 1
            total_lines += line_n
            total_bytes += size

        return file_count, total_lines, total_bytes, by_suffix


# --------------------------------------------------------------------------- #
# 写操作：建目录、移动、复制、删除
# --------------------------------------------------------------------------- #


class CreateDirectoryArgs(BaseModel):
    """create_directory 入参校验模型。"""

    path: str = Field(description="要创建的目录路径")


class CreateDirectoryTool(BaseTool):
    """递归创建目录，已存在不报错。"""

    name: ClassVar[str] = "create_directory"
    description: ClassVar[str] = "在指定位置创建目录（父目录一并创建），目录已存在时不报错。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "目录路径"}},
        "required": ["path"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = CreateDirectoryArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        target = resolve_path(ctx, parsed.path)
        target.mkdir(parents=True, exist_ok=True)
        return f"📁 目录已就绪：{target}"


class MovePathArgs(BaseModel):
    """move_path 入参校验模型。"""

    source: str = Field(description="源文件或目录路径")
    destination: str = Field(description="目标路径")


class MovePathTool(BaseTool):
    """移动或重命名文件/目录，目标父目录自动创建。"""

    name: ClassVar[str] = "move_path"
    description: ClassVar[str] = "把文件或目录移动/重命名到目标路径，目标父目录自动创建；跨目录移动等价于改名搬迁。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "源路径"},
            "destination": {"type": "string", "description": "目标路径"},
        },
        "required": ["source", "destination"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = MovePathArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        src = resolve_path(ctx, parsed.source)
        dst = resolve_path(ctx, parsed.destination)
        if not src.exists():
            raise ToolError(f"源路径不存在：{src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return f"📦 已移动：{src} → {dst}"


class CopyPathArgs(BaseModel):
    """copy_path 入参校验模型。"""

    source: str = Field(description="源文件或目录路径")
    destination: str = Field(description="目标路径")


class CopyPathTool(BaseTool):
    """复制文件或目录树，保留元数据。"""

    name: ClassVar[str] = "copy_path"
    description: ClassVar[str] = "复制文件或整个目录树到目标路径，保留文件元数据；目录递归复制，目标父目录自动创建。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "source": {"type": "string", "description": "源路径"},
            "destination": {"type": "string", "description": "目标路径"},
        },
        "required": ["source", "destination"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = CopyPathArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        src = resolve_path(ctx, parsed.source)
        dst = resolve_path(ctx, parsed.destination)
        if not src.exists():
            raise ToolError(f"源路径不存在：{src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(str(src), str(dst))
        else:
            shutil.copy2(str(src), str(dst))
        return f"📋 已复制：{src} → {dst}"


class DeletePathArgs(BaseModel):
    """delete_path 入参校验模型。"""

    path: str = Field(description="要删除的文件或目录路径")
    recursive: bool = Field(default=False, description="目录是否递归删除；默认仅允许删除空目录")


class DeletePathTool(BaseTool):
    """删除文件或目录；高风险操作，受权限确认与工作目录保护约束。"""

    name: ClassVar[str] = "delete_path"
    description: ClassVar[str] = "删除指定文件或目录；目录默认只能删空目录，recursive=true 才递归删除整棵目录树。属高风险操作，需权限确认，禁止删除工作目录本身。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "待删除路径"},
            "recursive": {"type": "boolean", "description": "目录是否递归删除，默认 false"},
        },
        "required": ["path"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = DeletePathArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        target = resolve_path(ctx, parsed.path)
        workdir = Path(ctx.config.session.workdir).resolve()
        if target.resolve() == workdir:
            raise ToolError("禁止删除工作目录本身")
        if not target.exists():
            raise ToolError(f"路径不存在：{target}")

        if target.is_dir():
            if parsed.recursive:
                shutil.rmtree(target)
            else:
                target.rmdir()  # 非空目录会抛 OSError
            return f"🗑️ 已删除目录：{target}"
        target.unlink()
        return f"🗑️ 已删除文件：{target}"


# --------------------------------------------------------------------------- #
# 只读：Git 历史与分支
# --------------------------------------------------------------------------- #


class GitLogArgs(BaseModel):
    """git_log 入参校验模型。"""

    max_count: int = Field(default=20, ge=1, le=100, description="最多返回提交条数")


class GitLogTool(BaseTool):
    """查看最近提交历史：短哈希、作者、日期与提交信息首行。"""

    name: ClassVar[str] = "git_log"
    description: ClassVar[str] = "查看当前 Git 仓库最近提交历史，按时间倒序列出短哈希、作者、提交日期与信息首行。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "max_count": {"type": "integer", "description": "最多提交条数，默认 20"},
        },
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        from git import Repo
        from git.exc import GitCommandError, InvalidGitRepositoryError

        try:
            parsed = GitLogArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        workdir = str(ctx.config.session.workdir)
        try:
            lines = await asyncio.to_thread(self._collect, workdir, parsed.max_count)
        except InvalidGitRepositoryError as exc:
            raise ToolError("当前目录不是 Git 仓库") from exc
        except (GitCommandError, OSError) as exc:
            raise ToolError(f"读取 Git 历史失败：{exc}") from exc

        return "\n".join(lines) if lines else "仓库暂无提交记录"

    @staticmethod
    def _collect(workdir: str, max_count: int) -> list[str]:
        """同步遍历提交记录（放进线程池执行）。"""
        repo = Repo(workdir)
        lines: list[str] = []
        for commit in repo.iter_commits(max_count=max_count):
            author = commit.author.name or "未知作者"
            date = commit.committed_datetime.strftime("%Y-%m-%d %H:%M")
            first = (commit.message.strip().splitlines() or [""])[0][:80]
            lines.append(f"{commit.hexsha[:8]} {author} {date}  {first}")
        return lines


class GitBranchTool(BaseTool):
    """列出本地分支，当前分支做标记；可选附远程分支。"""

    name: ClassVar[str] = "git_branch"
    description: ClassVar[str] = "列出当前仓库本地分支，当前分支用 * 标记；同时给出远程分支名。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        from git import Repo
        from git.exc import GitCommandError, InvalidGitRepositoryError

        workdir = str(ctx.config.session.workdir)
        try:
            current, locals_, remotes = await asyncio.to_thread(self._collect, workdir)
        except InvalidGitRepositoryError as exc:
            raise ToolError("当前目录不是 Git 仓库") from exc
        except (GitCommandError, OSError) as exc:
            raise ToolError(f"读取分支失败：{exc}") from exc

        lines = ["本地分支："]
        for name in locals_:
            marker = "*" if name == current else " "
            lines.append(f"  {marker} {name}")
        if remotes:
            lines.append("远程分支：")
            lines.extend(f"  - {name}" for name in remotes)
        return "\n".join(lines)

    @staticmethod
    def _collect(workdir: str) -> tuple[str, list[str], list[str]]:
        """同步读取当前分支与本地/远程分支名（放进线程池执行）。"""
        repo = Repo(workdir)
        try:
            current = repo.active_branch.name
        except TypeError:
            current = f"HEAD detached @ {repo.head.commit.hexsha[:8]}"
        locals_ = [b.name for b in repo.branches]
        remotes = [r.name for r in repo.remotes]
        return current, locals_, remotes


# --------------------------------------------------------------------------- #
# 执行：HTTP 抓取
# --------------------------------------------------------------------------- #


class HttpFetchArgs(BaseModel):
    """http_fetch 入参校验模型。"""

    url: str = Field(description="要抓取的 http/https 地址")
    max_bytes: int = Field(default=MAX_FETCH_BYTES, ge=1024, le=512 * 1024, description="正文返回字节上限")


class HttpFetchTool(BaseTool):
    """用 HTTPX 发起 GET 请求，抓取 URL 文本正文并截断返回。"""

    name: ClassVar[str] = "http_fetch"
    description: ClassVar[str] = "通过 HTTPX 发起 GET 请求抓取网页或接口文本内容，返回状态码与截断后的正文；只做读取，不提交表单、不向外部写入数据。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "http/https 地址"},
            "max_bytes": {"type": "integer", "description": "正文字节上限，默认 64KB"},
        },
        "required": ["url"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = HttpFetchArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        url = parsed.url.strip()
        if not url.startswith(("http://", "https://")):
            raise ToolArgumentError("url 必须是 http/https 地址")

        try:
            async with httpx.AsyncClient(
                timeout=FETCH_TIMEOUT, follow_redirects=True, headers={"User-Agent": "VyrinCode/0.1"}
            ) as client:
                resp = await client.get(url)
                body = await resp.aread()
        except httpx.HTTPError as exc:
            raise ToolError(f"请求失败：{exc}") from exc

        text = body.decode("utf-8", errors="replace")[: parsed.max_bytes]
        truncated = "\n……（正文已截断）" if len(body) > parsed.max_bytes else ""
        return f"HTTP {resp.status_code} {resp.reason_phrase}\n{text}{truncated}"


# --------------------------------------------------------------------------- #
# 只读：会话环境概览
# --------------------------------------------------------------------------- #


class EnvInfoTool(BaseTool):
    """汇总当前会话的运行环境与协议配置，不输出敏感环境变量值。"""

    name: ClassVar[str] = "env_info"
    description: ClassVar[str] = "汇总当前会话环境：工作目录、操作系统、Python 版本、主机名、协议提供商与模型；不读取或打印敏感环境变量的值。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        config = ctx.config
        lines = [
            f"工作目录：{config.session.workdir}",
            f"操作系统：{platform.system()} {platform.release()} ({platform.machine()})",
            f"Python 运行时：{platform.python_version()}",
            f"主机名：{socket.gethostname()}",
            f"协议提供商：{config.protocol.provider}",
            f"模型：{config.protocol.model}",
        ]
        return "\n".join(lines)


# 后缀到自然语言的映射，用于概览里按语言聚合
_LANG_BY_SUFFIX: dict[str, str] = {
    ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".jsx": "JavaScript", ".go": "Go", ".rs": "Rust", ".java": "Java",
    ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
    ".cs": "C#", ".rb": "Ruby", ".php": "PHP", ".swift": "Swift",
    ".md": "Markdown", ".yml": "YAML", ".yaml": "YAML", ".toml": "TOML",
    ".json": "JSON", ".sh": "Shell", ".bat": "Batch", ".sql": "SQL",
}
# 概览里列出的主要语言条数上限
TOP_LANGS = 8
# README 候选文件名（按优先级）
_README_NAMES = ("README.md", "README.txt", "readme.md", "README")


class ProjectOverviewArgs(BaseModel):
    """project_overview 入参校验模型。"""

    readme_lines: int = Field(default=12, ge=0, le=60, description="README 摘要展示的行数，0 表示不附")


class ProjectOverviewTool(BaseTool):
    """一轮汇总项目全貌：顶层目录、语言分布、代码总量与 README 摘要。"""

    name: ClassVar[str] = "project_overview"
    description: ClassVar[str] = "一轮汇总项目全貌：顶层目录、按语言聚合的文件数与行数、文件总量，并附 README 开头摘要；自动跳过依赖目录、二进制与忽略文件，适合开工前先建立整体认知。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "readme_lines": {"type": "integer", "description": "README 摘要行数，默认 12，0 表示不附"},
        },
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ProjectOverviewArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        root = resolve_path(ctx, ".")
        if not root.is_dir():
            raise ToolError(f"目录不存在：{root}")
        spec = _load_gitignore(ctx)

        stats, top_dirs, readme = await asyncio.to_thread(
            self._collect, root, spec, parsed.readme_lines
        )
        file_count, total_lines, total_bytes, by_lang = stats

        lines = [f"📚 项目概览：{root.name}"]
        if top_dirs:
            lines.append("顶层目录：" + "、".join(top_dirs))
        if file_count == 0:
            lines.append("未统计到文本文件。")
            return "\n".join(lines)

        lines.append(f"文件总数：{file_count}，总行数：{total_lines}，总大小：{_human_size(total_bytes)}")
        ranked = sorted(by_lang.items(), key=lambda item: item[1][1], reverse=True)[:TOP_LANGS]
        for lang, (count, lang_lines) in ranked:
            lines.append(f"- {lang}：{count} 个文件，{lang_lines} 行")

        if readme:
            readme_name, readme_body = readme
            lines.append(f"\n{readme_name} 摘要：")
            lines.extend(readme_body)
        return "\n".join(lines)

    @staticmethod
    def _collect(
        root: Path, spec: Any, readme_lines: int
    ) -> tuple[tuple[int, int, int, dict[str, tuple[int, int]]], list[str], tuple[str, list[str]] | None]:
        """同步遍历聚合语言统计与顶层目录（放进线程池执行）。"""
        by_lang: dict[str, tuple[int, int]] = {}
        top_dirs: list[str] = []
        file_count = total_lines = total_bytes = 0

        for path in root.rglob("*"):
            if not path.is_file() or _is_skipped(path, root, spec):
                continue
            try:
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            lang = _LANG_BY_SUFFIX.get(path.suffix.lower(), "其他")
            line_n = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            count, lang_lines = by_lang.get(lang, (0, 0))
            by_lang[lang] = (count + 1, lang_lines + line_n)
            file_count += 1
            total_lines += line_n
            total_bytes += size

        for entry in sorted(root.iterdir(), key=lambda e: e.name.lower()):
            if entry.is_dir() and not _is_skipped(entry, root, spec):
                top_dirs.append(entry.name + "/")

        readme: tuple[str, list[str]] | None = None
        if readme_lines > 0:
            for name in _README_NAMES:
                candidate = root / name
                if candidate.is_file():
                    try:
                        body = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
                        readme = (name, body[:readme_lines])
                    except OSError:
                        readme = None
                    break

        return (file_count, total_lines, total_bytes, by_lang), top_dirs, readme


class DiffFilesArgs(BaseModel):
    """diff_files 入参校验模型。"""

    path_a: str = Field(description="对比基准文件路径")
    path_b: str = Field(description="待对比文件路径")
    context_lines: int = Field(default=3, ge=0, le=10, description="差异上下文行数")


class DiffFilesTool(BaseTool):
    """对比两个文本文件，输出统一格式 diff 与增删行统计。"""

    name: ClassVar[str] = "diff_files"
    description: ClassVar[str] = "对比两个文本文件的内容差异，输出统一格式 diff（增删行与上下文）并统计新增/删除行数；二进制、目录或缺失文件给出友好提示。"
    preserve_output: ClassVar[bool] = False
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path_a": {"type": "string", "description": "对比基准文件路径"},
            "path_b": {"type": "string", "description": "待对比文件路径"},
            "context_lines": {"type": "integer", "description": "差异上下文行数，默认 3，0 表示不带上下文"},
        },
        "required": ["path_a", "path_b"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = DiffFilesArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        path_a = resolve_path(ctx, parsed.path_a)
        path_b = resolve_path(ctx, parsed.path_b)
        for label, path in (("基准", path_a), ("待对比", path_b)):
            if not path.exists():
                raise ToolError(f"{label}文件不存在：{path}")
            if path.is_dir():
                raise ToolError(f"{label}路径是目录，不是文件：{path}")
            if await _looks_binary(path):
                raise ToolError(f"{label}文件疑似二进制，无法按文本对比：{path}")

        text_a = await asyncio.to_thread(self._read_text, path_a)
        text_b = await asyncio.to_thread(self._read_text, path_b)
        if text_a == text_b:
            return f"两文件内容一致：\n{path_a}\n{path_b}"

        diff = list(
            difflib.unified_diff(
                text_a.splitlines(),
                text_b.splitlines(),
                fromfile=path_a.name,
                tofile=path_b.name,
                n=parsed.context_lines,
                lineterm="",
            )
        )
        added = sum(1 for line in diff if line.startswith("+") and not line.startswith("+++"))
        removed = sum(1 for line in diff if line.startswith("-") and not line.startswith("---"))
        header = f"差异概览：+{added} 行，-{removed} 行"
        return header + "\n" + "\n".join(diff)

    @staticmethod
    def _read_text(path: Path) -> str:
        """读取文本文件；超过读取上限抛 ToolError，解码失败用替换字符兜底。"""
        size = path.stat().st_size
        if size > MAX_READ_BYTES:
            raise ToolError(f"文件过大（{size} 字节），超过读取上限：{path}")
        return path.read_text(encoding="utf-8", errors="replace")
