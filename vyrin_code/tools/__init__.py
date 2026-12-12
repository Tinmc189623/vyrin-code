"""工具子包：构建默认工具注册表。"""

from .base import ToolContext, ToolRegistry, resolve_path
from .extended import (
    CodeStatsTool,
    CopyPathTool,
    CreateDirectoryTool,
    DeletePathTool,
    EnvInfoTool,
    FileTreeTool,
    GitBranchTool,
    GitLogTool,
    HttpFetchTool,
    MovePathTool,
)
from .filesystem import EditFileTool, ListDirectoryTool, ReadFileTool, WriteFileTool
from .git_tools import GitStatusTool
from .search import GlobFilesTool, SearchTextTool
from .shell import KillShellTool, ListBackgroundTool, RunShellTool
from .skills import CreateSkillTool, ListSkillsTool, ReadSkillTool


def build_registry(ctx: ToolContext) -> ToolRegistry:
    """把内置工具全部登记到注册表并返回。"""
    registry = ToolRegistry(ctx)
    for tool in (
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        ListDirectoryTool(),
        GlobFilesTool(),
        SearchTextTool(),
        RunShellTool(),
        KillShellTool(),
        ListBackgroundTool(),
        GitStatusTool(),
        ListSkillsTool(),
        ReadSkillTool(),
        CreateSkillTool(),
        FileTreeTool(),
        CodeStatsTool(),
        CreateDirectoryTool(),
        MovePathTool(),
        CopyPathTool(),
        DeletePathTool(),
        GitLogTool(),
        GitBranchTool(),
        HttpFetchTool(),
        EnvInfoTool(),
    ):
        registry.register(tool)
    return registry


__all__ = ["ToolContext", "ToolRegistry", "build_registry", "resolve_path"]
