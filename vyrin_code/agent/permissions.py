"""工具调用权限层：按权限模式、规则名单与路径范围决定放行、询问、拒绝或交模型复核。

求值顺序：硬拒绝名单 → 会话内放行 → plan 只读限制 → 写路径范围与保护路径 →
自动放行名单 → 只读分级 → 模式默认动作。拒绝先于放行命中。
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loguru import logger

from ..config import AppConfig

# 只读工具：默认模式下无需审批即可在允许目录内读取
READONLY_TOOLS = {
    "read_file", "read_files", "list_directory", "glob_files", "search_text",
    "git_status", "file_tree", "code_stats", "git_log", "git_branch", "env_info",
    "project_overview", "diff_files", "list_skills", "read_skill", "list_background",
    "list_memory", "read_memory",
}
# 文件写入工具：受目录范围与保护路径约束
WRITE_TOOLS = {
    "write_file", "edit_file", "create_directory", "move_path", "copy_path",
    "delete_path", "create_skill", "write_memory", "delete_memory",
}
# 执行类工具：默认模式下需要审批
EXEC_TOOLS = {"run_shell", "http_fetch", "kill_shell"}
# MCP 只读桥接工具名后缀（前缀为 server 名，形如 `<server>__read_resource`）
MCP_READONLY_SUFFIXES = ("__read_resource", "__get_prompt")
# 写/移动类工具参与路径校验的入参键：目标路径、源路径
TARGET_PATH_KEYS = ("path", "destination")
SOURCE_PATH_KEYS = ("source",)


@dataclass(slots=True)
class PermissionDecision:
    """一次工具调用的权限结论：allow / deny / ask / ai_review，附判定原因。"""

    outcome: str
    reason: str


class PermissionManager:
    """持有当前会话的权限配置与会话级放行记录。"""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._session_allowed: set[str] = set()

    def allow_session(self, tool_name: str) -> None:
        """把工具记入会话级放行，本轮会话内不再询问。"""
        self._session_allowed.add(tool_name)

    def check(self, tool_name: str, arguments: dict[str, Any]) -> PermissionDecision:
        """判定一次工具调用是否放行；返回结论与原因。"""
        mode = self.config.permission.mode

        if tool_name in self.config.permission.deny_tools:
            return PermissionDecision("deny", "工具在硬拒绝名单内")

        # 保护路径是硬边界：任何模式（含 bypass）都不得读写或移动受保护文件。
        protected = self._check_protected(arguments)
        if protected:
            return PermissionDecision("deny", protected)

        if mode == "bypass":
            return PermissionDecision("allow", "bypass 模式跳过权限检查")

        if tool_name in self._session_allowed:
            return PermissionDecision("allow", "会话内已放行")

        if mode == "plan" and not self._is_readonly(tool_name):
            return PermissionDecision("deny", "plan 模式仅允许只读操作")

        if tool_name in WRITE_TOOLS:
            blocked = self._check_write_path(arguments)
            if blocked:
                return PermissionDecision("deny", blocked)

        if tool_name in self.config.permission.allow_tools:
            return PermissionDecision("allow", "工具在自动放行名单内")

        if self._is_readonly(tool_name):
            return PermissionDecision("allow", "只读工具")

        if mode == "accept_edits" and tool_name in WRITE_TOOLS:
            return PermissionDecision("allow", "accept_edits 模式自动放行目录内编辑")

        if mode == "auto":
            if tool_name in EXEC_TOOLS:
                return PermissionDecision("ask", "auto 模式子进程默认永不自动放行，转人工确认")
            return PermissionDecision("ai_review", "auto 模式交由模型做风险分级")

        return PermissionDecision("ask", "需要用户审批")

    @staticmethod
    def _is_readonly_mcp(tool_name: str) -> bool:
        """判断是否为 MCP 只读桥接工具（资源读取、提示模板获取）。"""
        return tool_name.endswith(MCP_READONLY_SUFFIXES)

    def _is_readonly(self, tool_name: str) -> bool:
        """只读工具判定：内置只读集合 + MCP 只读桥接。"""
        return tool_name in READONLY_TOOLS or self._is_readonly_mcp(tool_name)

    def _allowed_roots(self) -> list[Path]:
        """允许读写的目录根：工作目录加上附加目录。"""
        roots = [self.config.session.workdir]
        for extra in self.config.permission.additional_dirs:
            roots.append(Path(extra).expanduser().resolve())
        return roots

    def _resolve(self, raw: Any) -> Path | None:
        """把入参路径解析为绝对路径；空值或非文本返回 None。"""
        if raw is None or raw == "":
            return None
        target = Path(str(raw)).expanduser()
        if not target.is_absolute():
            target = self.config.session.workdir / target
        return target.resolve()

    def _check_protected(self, arguments: dict[str, Any]) -> str | None:
        """扫描目标与源路径，命中保护 glob 即返回拒绝原因；bypass 下同样生效。"""
        keys = TARGET_PATH_KEYS + SOURCE_PATH_KEYS
        for key in keys:
            target = self._resolve(arguments.get(key))
            if target is None:
                continue
            if self._matches_protected(target):
                return f"路径受保护，禁止操作：{target}"
        return None

    def _check_write_path(self, arguments: dict[str, Any]) -> str | None:
        """校验写操作目标在允许目录内且不在保护路径；返回拒绝原因，通过则返回 None。

        覆盖 path / destination 目标参数；source 为操作源，不做目录范围限制，
        其保护路径拦截已由 `_check_protected` 在入口统一完成。
        """
        for key in TARGET_PATH_KEYS:
            target = self._resolve(arguments.get(key))
            if target is None:
                continue

            within = any(self._is_relative_to(target, root) for root in self._allowed_roots())
            if not within:
                return f"目标路径超出允许目录范围：{target}"

            if self._matches_protected(target):
                return f"目标路径受保护，禁止写入：{target}"

        return None

    @staticmethod
    def _is_relative_to(target: Path, root: Path) -> bool:
        """判断 target 是否位于 root 目录内，兼容不同盘符与符号链接解析结果。"""
        try:
            target.relative_to(root)
            return True
        except ValueError:
            return False

    def _matches_protected(self, target: Path) -> bool:
        """按 glob 模式匹配保护路径，绝对路径与相对工作目录路径都参与匹配。"""
        patterns = self.config.permission.protected_paths
        if not patterns:
            return False
        workdir = self.config.session.workdir
        try:
            rel = target.relative_to(workdir).as_posix()
        except ValueError:
            rel = ""
        for pattern in patterns:
            if fnmatch.fnmatch(target.as_posix(), pattern) or (rel and fnmatch.fnmatch(rel, pattern)):
                logger.debug("命中保护路径 {} 模式 {}", target, pattern)
                return True
        return False
