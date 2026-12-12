"""Shell 工具：前台/后台执行命令，按 ID 终止后台任务，支持 bash / pwsh / cmd 解释器。"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, Field, ValidationError

from ..exceptions import ToolArgumentError, ToolError
from .base import BaseTool, ToolContext

# 命令输出硬上限，超出部分丢弃并提示
MAX_OUTPUT_CHARS = 20_000
# 支持的 Shell 解释器
_SHELLS = ("bash", "pwsh", "cmd")


def _default_shell() -> str:
    """按平台推断默认解释器：非 Windows 用 bash；Windows 探测 pwsh，缺失回退 cmd。"""
    if sys.platform != "win32":
        return "bash"
    return "pwsh" if shutil.which("pwsh") else "cmd"


def _build_argv(shell: str, command: str) -> list[str]:
    """按解释器构造进程 argv，命令作为独立参数传递，避免引号拼接问题。"""
    if shell == "bash":
        return ["bash", "-c", command]
    if shell == "pwsh":
        return ["pwsh", "-NoProfile", "-Command", command]
    if shell == "cmd":
        return ["cmd", "/c", command]
    raise ToolArgumentError(f"不支持的 Shell：{shell}（可选 {' / '.join(_SHELLS)}）")


_CMD_PREFIX = re.compile(r"^cmd\s*/c\s+", re.I)
_BASH_PREFIX = re.compile(r"^bash\s+-c\s+", re.I)
_PWSH_PREFIX = re.compile(r"^pwsh\s+(?:-NoProfile\s+)?-Command\s+", re.I)


def _strip_shell_prefix(shell: str, command: str) -> str:
    """剥掉命令开头重复的解释器调用前缀，避免被二次包装成嵌套调用。"""
    c = command.strip()
    if shell == "cmd":
        c = _CMD_PREFIX.sub("", c, count=1)
    elif shell == "bash":
        c = _BASH_PREFIX.sub("", c, count=1)
    elif shell == "pwsh":
        c = _PWSH_PREFIX.sub("", c, count=1)
    return c.strip()


@dataclass(slots=True)
class BackgroundJob:
    """一个后台运行的命令任务：进程句柄、输出缓冲与状态。"""

    job_id: str
    command: str
    shell: str
    proc: asyncio.subprocess.Process
    stdout: bytearray = field(default_factory=bytearray)
    stderr: bytearray = field(default_factory=bytearray)
    status: str = "running"  # running / exited / killed
    returncode: int | None = None
    started_at: float = field(default_factory=time.monotonic)


class ProcessRegistry:
    """后台进程注册表：登记、查询、收集输出与终止任务，工具间共享。"""

    def __init__(self) -> None:
        self._jobs: dict[str, BackgroundJob] = {}
        self._seq = 0

    def add(self, command: str, shell: str, proc: asyncio.subprocess.Process) -> BackgroundJob:
        """登记一个新后台任务并启动输出收集协程。"""
        self._seq += 1
        job = BackgroundJob(
            job_id=f"bg-{self._seq}", command=command, shell=shell, proc=proc
        )
        self._jobs[job.job_id] = job
        asyncio.ensure_future(self._collect(job))
        return job

    def get(self, job_id: str) -> BackgroundJob | None:
        """按 ID 取任务；不存在返回 None。"""
        return self._jobs.get(job_id)

    def list(self) -> list[BackgroundJob]:
        """返回全部任务，按启动顺序。"""
        return list(self._jobs.values())

    async def kill(self, job_id: str) -> BackgroundJob:
        """终止指定后台任务；任务已退出则直接返回当前状态。"""
        job = self.get(job_id)
        if job is None:
            raise ToolError(f"后台任务不存在：{job_id}")
        if job.status == "running":
            job.proc.kill()
            await job.proc.wait()
            job.status = "killed"
        return job

    async def _collect(self, job: BackgroundJob) -> None:
        """持续读取子进程 stdout/stderr 缓冲，进程退出后落定退出码。"""

        async def _drain(stream: asyncio.StreamReader, buffer: bytearray) -> None:
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                buffer.extend(chunk)

        await asyncio.gather(
            _drain(job.proc.stdout, job.stdout),
            _drain(job.proc.stderr, job.stderr),
        )
        await job.proc.wait()
        job.returncode = job.proc.returncode
        if job.status == "running":
            job.status = "exited"


# 模块级共享注册表，供前台、后台、终止与查询工具复用
registry = ProcessRegistry()


class RunShellArgs(BaseModel):
    """run_shell 入参校验模型。"""

    command: str = Field(description="要执行的 Shell 命令")
    shell: str = Field(default="", description="解释器：bash / pwsh / cmd，留空按平台默认")
    timeout: int = Field(default=60, ge=1, le=600, description="前台超时秒数")
    background: bool = Field(default=False, description="是否放后台执行；后台不阻塞当前轮次")


class RunShellTool(BaseTool):
    """执行 Shell 命令：前台等待结果，或登记为后台任务继续运行。"""

    name: ClassVar[str] = "run_shell"
    description: ClassVar[str] = (
        "在当前工作目录执行 Shell 命令；可选择 bash/pwsh/cmd 解释器，"
        "background=true 时放后台运行并返回任务 ID，适合安装依赖、跑测试、构建等操作。"
    )
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Shell 命令"},
            "shell": {
                "type": "string",
                "description": "解释器：bash / pwsh / cmd，留空按平台默认",
                "enum": list(_SHELLS),
            },
            "timeout": {"type": "integer", "description": "前台超时秒数，默认 60"},
            "background": {"type": "boolean", "description": "是否后台执行，默认 false"},
        },
        "required": ["command"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = RunShellArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        if not parsed.command.strip():
            raise ToolArgumentError("command 不能为空")

        shell = parsed.shell or _default_shell()
        command = _strip_shell_prefix(shell, parsed.command)
        try:
            argv = _build_argv(shell, command)
        except ToolArgumentError:
            raise

        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=ctx.config.session.workdir,
            )
        except OSError as exc:
            raise ToolError(f"进程启动失败：{exc}") from exc

        if parsed.background:
            job = registry.add(command, shell, proc)
            return (
                f"🚀 后台任务 {job.job_id} 已启动（{shell}）\n"
                f"用 list_background 查看状态，kill_shell 按 ID 终止。"
            )

        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), timeout=parsed.timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise ToolError(f"命令超时（{parsed.timeout}s）已终止") from None

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace")
        truncated = ""
        if len(stdout) > MAX_OUTPUT_CHARS:
            stdout = stdout[:MAX_OUTPUT_CHARS]
            truncated = "\n……（stdout 已截断）"

        parts = [f"$ {command}", f"退出码：{proc.returncode}"]
        if stdout.strip():
            parts.append(f"stdout:\n{stdout}{truncated}")
        if stderr.strip():
            parts.append(f"stderr:\n{stderr[:MAX_OUTPUT_CHARS]}")
        return "\n".join(parts)


class KillShellArgs(BaseModel):
    """kill_shell 入参校验模型。"""

    job_id: str = Field(description="后台任务 ID，由 run_shell 后台启动时返回")


class KillShellTool(BaseTool):
    """按 ID 终止一个仍在运行的后台命令。"""

    name: ClassVar[str] = "kill_shell"
    description: ClassVar[str] = "终止指定后台任务（按 run_shell 返回的任务 ID）；已退出的任务直接返回当前状态。"
    parameters: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "后台任务 ID"},
        },
        "required": ["job_id"],
    }

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        try:
            parsed = KillShellArgs(**args)
        except ValidationError as exc:
            raise ToolArgumentError(exc.errors()) from exc

        job = await registry.kill(parsed.job_id)
        code = job.returncode if job.returncode is not None else "-"
        return f"🛑 已终止后台任务 {job.job_id}（{job.shell}，退出码 {code}，状态 {job.status}）"


class ListBackgroundTool(BaseTool):
    """列出当前全部后台任务及其状态、输出规模。"""

    name: ClassVar[str] = "list_background"
    description: ClassVar[str] = "列出后台命令任务：ID、解释器、状态、运行时长与已输出字节数。"
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        jobs = registry.list()
        if not jobs:
            return "当前没有后台任务。"
        lines = [f"共 {len(jobs)} 个后台任务："]
        for job in jobs:
            elapsed = time.monotonic() - job.started_at
            out_size = len(job.stdout) + len(job.stderr)
            lines.append(
                f"- {job.job_id} [{job.shell}] {job.status} "
                f"（{elapsed:.1f}s，输出 {out_size} 字节）：{job.command}"
            )
        return "\n".join(lines)
