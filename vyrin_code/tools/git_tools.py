"""Git 工具：读取当前仓库分支、最近提交与改动概览。"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar

from git import Repo
from git.exc import GitCommandError, InvalidGitRepositoryError

from ..exceptions import ToolError
from .base import BaseTool, ToolContext

# 各类改动最多列出的路径数
MAX_CHANGE_PATHS = 200
# 最近提交条数
RECENT_COMMITS = 5


def _collect_status(workdir: str) -> dict[str, Any]:
    """同步读取仓库状态（放进线程池执行），返回分支、上游、最近提交与三类改动。"""
    repo = Repo(workdir)

    try:
        branch = repo.active_branch.name
    except (TypeError, ValueError, IndexError, AttributeError):
        branch = f"HEAD detached @ {repo.head.commit.hexsha[:8]}"

    try:
        tracking = repo.active_branch.tracking_branch()
        upstream = tracking.name if tracking is not None else "-"
    except (TypeError, ValueError, IndexError, AttributeError):
        upstream = "-"

    recent: list[str] = []
    for commit in repo.iter_commits(max_count=RECENT_COMMITS):
        first_line = commit.message.strip().splitlines()[0] if commit.message.strip() else ""
        recent.append(f"{commit.hexsha[:8]} {first_line[:80]}")

    staged = [f"{diff.change_type} {diff.a_path}" for diff in repo.index.diff("HEAD")]
    unstaged = [f"{diff.change_type} {diff.a_path}" for diff in repo.index.diff(None)]
    untracked = [f"?? {path}" for path in repo.untracked_files]

    return {
        "branch": branch,
        "upstream": upstream,
        "recent": recent,
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
    }


class GitStatusTool(BaseTool):
    """输出分支、上游、最近提交与暂存/未暂存/未跟踪改动。"""

    name: ClassVar[str] = "git_status"
    description: ClassVar[str] = "查看当前 Git 仓库状态：分支与上游、最近提交、已暂存/未暂存改动、未跟踪文件。"
    preserve_output: ClassVar[bool] = True
    parameters: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    async def run(self, ctx: ToolContext, args: dict[str, Any]) -> str:
        workdir = str(ctx.config.session.workdir)
        try:
            data = await asyncio.to_thread(_collect_status, workdir)
        except InvalidGitRepositoryError as exc:
            raise ToolError("当前目录不是 Git 仓库") from exc
        except (GitCommandError, OSError, ValueError, IndexError) as exc:
            raise ToolError(f"读取 Git 状态失败：{exc}") from exc

        lines = [f"分支：{data['branch']}（上游 {data['upstream']}）"]

        if data["recent"]:
            lines.append("最近提交：")
            lines.extend(f"  {entry}" for entry in data["recent"])

        change_groups = (
            ("已暂存", data["staged"]),
            ("未暂存", data["unstaged"]),
            ("未跟踪", data["untracked"]),
        )
        has_change = False
        for label, paths in change_groups:
            if not paths:
                continue
            has_change = True
            lines.append(f"{label}（{len(paths)}）：")
            lines.extend(f"  {path}" for path in paths[:MAX_CHANGE_PATHS])

        if not has_change:
            lines.append("工作区干净，无改动")
        return "\n".join(lines)
