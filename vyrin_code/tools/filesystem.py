"""文件系统工具：读、写、精确替换、列目录。"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any, ClassVar

import aiofiles
from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from .base import BaseTool, ToolContext, resolve_path

# 单次读取的硬上限，避免把巨型文件整段灌进上下文
MAX_READ_BYTES = 200 * 1024
# 探测二进制时读取的前缀字节数
_BINARY_SAMPLE = 8192


def _human_size(size: int) -> str:
    """字节数转易读单位，B 用整数，其余保留一位小数。"""
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    value = float(size)
    for index, unit in enumerate(units):
        if value < 1024 or index == len(units) - 1:
            if unit == "B":
                return f"{size}B"
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{size}B"


async def _looks_binary(path: Path) -> bool:
    """读取前缀字节判断是否二进制：出现 NUL 字节即视为二进制文件。"""
    async with aiofiles.open(path, "rb") as fh:
        sample = await fh.read(_BINARY_SAMPLE)
    return b"\x00" in sample


async def _atomic_write(path: Path, text: str) -> None:
    """同目录临时文件落盘后原子替换，避免中途崩溃留下损坏的半截文件；保留原权限位。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    old_mode = path.stat().st_mode if path.exists() else None

    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        if old_mode is not None:
            os.chmod(path, old_mode)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _count_lines(text: str) -> int:
    """统计文本行数：按换行符计数，末尾无换行补一行。"""
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


class ReadFileArgs(BaseModel):
    """read_file 入参校验模型。"""

    path: str = Field(description="文件路径，相对路径锚定工作目录")
    offset: int = Field(default=1, ge=1, description="起始行号（从 1 开始）")
    limit: int = Field(default=4000, ge=1, le=20000, description="最多读取的行数")


class ReadFileTool(BaseTool):
    """读取文本文件，返回带行号的内容片段。"""

    name: ClassVar[str] = "read_file"
    description: ClassVar[str] = "读取指定文本文件的内容，按行号返回片段；自动识别二进制文件并拒绝，适合改代码前先看现状。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径"},
            "offset": {"type": "integer", "description": "起始行号，默认 1"},
            "limit": {"type": "integer", "description": "最多行数，默认 4000"},
        },
        "required": ["path"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ReadFileArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.path.strip():
            raise ToolArgumentError("path 不能为空")

        target = resolve_path(ctx, parsed.path)
        if not target.is_file():
            raise ToolError(f"文件不存在或不是普通文件：{target}")

        if await _looks_binary(target):
            raise ToolError(f"二进制文件，不按文本读取：{target}")

        size = target.stat().st_size
        if size > MAX_READ_BYTES:
            raise ToolError(f"文件超过 {MAX_READ_BYTES // 1024}KB，请先用搜索定位片段")

        lines: list[str] = []
        async with aiofiles.open(target, "r", encoding="utf-8", errors="replace") as fh:
            async for line in fh:
                lines.append(line.rstrip("\n"))

        total = len(lines)
        start = parsed.offset - 1
        if start >= total:
            return f"📄 {target}（{_human_size(size)}，共 {total} 行）\n起始行号超出范围。"

        end = min(start + parsed.limit, total)
        slice_lines = lines[start:end]
        body = "\n".join(
            f"{idx + start + 1:>6} | {line}" for idx, line in enumerate(slice_lines)
        )
        tail = f"\n……（共 {total} 行，已显示 {start + 1}-{end} 行）" if end < total else ""
        return f"📄 {target}（{_human_size(size)}，共 {total} 行）\n{body}{tail}"


class WriteFileArgs(BaseModel):
    """write_file 入参校验模型。"""

    path: str = Field(description="目标文件路径")
    content: str = Field(description="要写入的完整文本内容")


class WriteFileTool(BaseTool):
    """覆写文件；父目录不存在时自动创建，写入走临时文件原子替换。"""

    name: ClassVar[str] = "write_file"
    description: ClassVar[str] = "把完整内容覆写到指定文件，父目录自动创建；原子写入避免半截文件，适合新建文件或整体重写。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目标文件路径"},
            "content": {"type": "string", "description": "完整文件内容"},
        },
        "required": ["path", "content"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = WriteFileArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.path.strip():
            raise ToolArgumentError("path 不能为空")

        target = resolve_path(ctx, parsed.path)
        await _atomic_write(target, parsed.content)

        byte_count = len(parsed.content.encode("utf-8"))
        line_count = _count_lines(parsed.content)
        return f"✅ 已写入 {target}（{byte_count} 字节，{line_count} 行）"


class EditFileArgs(BaseModel):
    """edit_file 入参校验模型。"""

    path: str = Field(description="目标文件路径")
    old_string: str = Field(description="需要被替换的原文片段，必须逐字匹配")
    new_string: str = Field(description="替换后的新片段")
    replace_all: bool = Field(default=False, description="是否替换全部匹配项")


class EditFileTool(BaseTool):
    """对文件做精确字符串替换，写入走临时文件原子替换。"""

    name: ClassVar[str] = "edit_file"
    description: ClassVar[str] = "在文件中查找 old_string 并替换为 new_string；要求原文逐字匹配，默认仅替换第一处，原子写入。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目标文件路径"},
            "old_string": {"type": "string", "description": "待替换的原文片段"},
            "new_string": {"type": "string", "description": "替换后的片段"},
            "replace_all": {"type": "boolean", "description": "是否替换全部匹配，默认 false"},
        },
        "required": ["path", "old_string", "new_string"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = EditFileArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.path.strip():
            raise ToolArgumentError("path 不能为空")
        if not parsed.old_string:
            raise ToolArgumentError("old_string 不能为空")

        target = resolve_path(ctx, parsed.path)
        if not target.is_file():
            raise ToolError(f"文件不存在：{target}")

        async with aiofiles.open(target, "r", encoding="utf-8", errors="replace") as fh:
            original = await fh.read()

        match_count = original.count(parsed.old_string)
        if match_count == 0:
            raise ToolError("old_string 在文件中未找到，检查空白字符与换行是否一致")
        if match_count > 1 and not parsed.replace_all:
            raise ToolError(f"old_string 匹配到 {match_count} 处，传 replace_all=true 可全部替换")

        updated = (
            original.replace(parsed.old_string, parsed.new_string)
            if parsed.replace_all
            else original.replace(parsed.old_string, parsed.new_string, 1)
        )
        await _atomic_write(target, updated)

        replaced = match_count if parsed.replace_all else 1
        old_bytes = len(original.encode("utf-8"))
        new_bytes = len(updated.encode("utf-8"))
        delta = new_bytes - old_bytes
        sign = "+" if delta > 0 else ""
        return f"✅ 已在 {target} 替换 {replaced} 处片段（{old_bytes} → {new_bytes} 字节，{sign}{delta}）"


class ListDirectoryArgs(BaseModel):
    """list_directory 入参校验模型。"""

    path: str = Field(default=".", description="要列出的目录路径")


class ListDirectoryTool(BaseTool):
    """列出目录条目，目录在前、文件在后，附文件大小与汇总。"""

    name: ClassVar[str] = "list_directory"
    description: ClassVar[str] = "列出指定目录下的文件与子目录（含文件大小），目录优先排序，附条目数与总大小；不递归进入子目录。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目录路径，默认当前目录"},
        },
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ListDirectoryArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        target = resolve_path(ctx, parsed.path)
        if not target.is_dir():
            raise ToolError(f"目录不存在：{target}")

        entries = await asyncio.to_thread(self._scan, target)
        # 目录优先，其次名称不区分大小写
        entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))

        lines: list[str] = []
        file_count = 0
        total_bytes = 0
        for entry in entries:
            name = entry["name"]
            if entry["is_dir"]:
                lines.append(f"📁 {name}/")
            else:
                file_count += 1
                total_bytes += entry["size"]
                link = " ↗" if entry["is_symlink"] else ""
                lines.append(f"📄 {name}  ({_human_size(entry['size'])}){link}")

        if not lines:
            return f"📂 {target}（空目录）"

        summary = f"共 {len(entries)} 项 · {file_count} 个文件 · {_human_size(total_bytes)}"
        return f"📂 {target}\n" + "\n".join(lines) + f"\n{summary}"

    @staticmethod
    def _scan(target: Path) -> list[dict[str, Any]]:
        """同步 scandir 扫描（放进线程池执行），单条目录取权限失败不整体中断。"""
        items: list[dict[str, Any]] = []
        with os.scandir(target) as it:
            for entry in it:
                if entry.name == ".git":
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_symlink = entry.is_symlink()
                    size = 0 if is_dir else entry.stat(follow_symlinks=False).st_size
                except OSError:
                    is_dir, is_symlink, size = False, False, 0
                items.append(
                    {
                        "name": entry.name,
                        "is_dir": is_dir,
                        "is_symlink": is_symlink,
                        "size": size,
                    }
                )
        return items


# 批量读取一次允许的文件数上限，避免一次灌入过多文件
MAX_BATCH_FILES = 20


class ReadFilesArgs(BaseModel):
    """read_files 入参校验模型。"""

    paths: list[str] = Field(description="要读取的文件路径列表，相对路径锚定工作目录")
    max_lines: int = Field(default=4000, ge=1, le=20000, description="单个文件最多返回的行数")


class ReadFilesTool(BaseTool):
    """一次并行读取多个文本文件，分段返回，单文件失败不影响其余。"""

    name: ClassVar[str] = "read_files"
    description: ClassVar[str] = "批量读取多个文本文件并分段返回内容，适合一次探查多个相关文件；单个文件不存在或为二进制时只返回该文件的错误说明，不中断其余。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}, "description": "文件路径列表"},
            "max_lines": {"type": "integer", "description": "单个文件最多行数，默认 4000"},
        },
        "required": ["paths"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = ReadFilesArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        cleaned = [p.strip() for p in parsed.paths if p and p.strip()]
        if not cleaned:
            raise ToolArgumentError("paths 不能为空")
        if len(cleaned) > MAX_BATCH_FILES:
            raise ToolArgumentError(f"一次最多读取 {MAX_BATCH_FILES} 个文件")

        # 去重保持原顺序
        seen: set[str] = set()
        unique = [p for p in cleaned if not (p in seen or seen.add(p))]

        sections = await asyncio.gather(
            *[self._read_one(ctx, path, parsed.max_lines) for path in unique],
            return_exceptions=False,
        )
        return "\n\n".join(sections)

    @staticmethod
    async def _read_one(ctx: ToolContext, raw_path: str, max_lines: int) -> str:
        """读取单个文件并拼成一段；任何失败都转成段内错误说明，不抛出。"""
        target = resolve_path(ctx, raw_path)
        header = f"### {raw_path}"

        if not target.is_file():
            return f"{header}\n[错误] 文件不存在或不是普通文件：{target}"
        if await _looks_binary(target):
            return f"{header}\n[错误] 二进制文件，不按文本读取：{target}"

        size = target.stat().st_size
        if size > MAX_READ_BYTES:
            return f"{header}\n[错误] 文件超过 {MAX_READ_BYTES // 1024}KB，请先用搜索定位片段"

        try:
            async with aiofiles.open(target, "r", encoding="utf-8", errors="replace") as fh:
                lines = [line.rstrip("\n") async for line in fh]
        except OSError as exc:
            return f"{header}\n[错误] 读取失败：{exc}"

        total = len(lines)
        slice_lines = lines[:max_lines]
        body = "\n".join(
            f"{idx + 1:>6} | {line}" for idx, line in enumerate(slice_lines)
        )
        tail = f"\n……（共 {total} 行，已显示前 {len(slice_lines)} 行）" if total > len(slice_lines) else ""
        return f"{header}\n📄 {target}（{_human_size(size)}，共 {total} 行）\n{body}{tail}"
