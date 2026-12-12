"""终端界面配色 token 与全局样式表。

对照 Claude Code 的配色分层：主强调色、正文、次级淡字、分隔淡色、成功/警告/错误、
审批边框各自独立成标，集中在这一层维护，组件与 CSS 只引用 token，不散落硬编码颜色。
"""

from __future__ import annotations

# ---- 配色 token（深色分层：背景最深、面板次之、文字最亮；强调色唯一）----
ACCENT = "#39c5cf"        # 主强调：提示符、工具名、焦点边框、审批边框
TEXT = "#e8e8e8"          # 正文前景
DIM = "#9a9a9a"           # 次级：参数、说明文字
SUBTLE = "#55575c"        # 边框、滚动条、提示性淡字
SUCCESS = "#4ec96e"       # 成功 / 正常结果
WARNING = "#e0b44a"       # 警告 / 通知
ERROR = "#e05c5c"         # 错误 / 拒绝结果
PERMISSION = "#39c5cf"    # 审批弹窗边框，与强调色统一，不另开蓝色
INVERSE = "#1a1b1e"      # 压在强调底色上的深色文字

# ---- 全局 Textual 样式表 ----
# 布局：转录区占满剩余高度，状态行与输入框固定高度；消息块之间留窄间距。
CSS = """
Screen {
    background: $background;
    color: $text;
}

#transcript {
    height: 1fr;
    background: $background;
    color: $text;
    padding: 1 1;
    scrollbar-color: $subtle;
    scrollbar-size-vertical: 1;
}

#status-bar {
    height: 1;
    color: $dim;
    background: $panel;
    padding: 0 1;
}

#status-text {
    width: 1fr;
}

#status-spinner {
    width: 2;
    display: none;
}

#stream-preview {
    display: none;
    padding: 0 1 0 3;
    color: $dim;
}

#prompt-input {
    height: 3;
    margin-top: 0;
    border: round $subtle;
    background: $panel;
    color: $text;
    padding: 0 1;
}

#prompt-input:focus {
    border: round $accent;
}

/* 用户消息前缀：强调色加粗 */
.user-prefix {
    color: $accent;
    text-style: bold;
}

.tool-call {
    color: $accent;
    text-style: bold;
}

.tool-args {
    color: $dim;
}

.tool-result {
    color: $dim;
}

.tool-result.error {
    color: $error;
}

.notice {
    color: $warning;
}

.error-line {
    color: $error;
}

.success {
    color: $success;
}

/* 右键菜单：面板容器落到右键坐标 */
.menu-panel #menu-box {
    position: absolute;
    width: 26;
    height: auto;
    background: $panel;
    border: round $permission;
    padding: 0 1;
}

.menu-panel #menu-box Button {
    width: 100%;
    margin-bottom: 1;
}

.menu-panel #menu-box Button:last-of-type {
    margin-bottom: 0;
}

/* 审批 / 会话选择：Screen 整体居中 */
.permission-panel,
.picker-panel {
    align: center middle;
}

#perm-box,
#picker-box {
    width: 72%;
    max-width: 80;
    height: auto;
    background: $panel;
    border: round $permission;
    padding: 1 2;
}

#perm-box Horizontal {
    align: right middle;
    height: 3;
    margin-top: 1;
}

#perm-box Horizontal Button {
    width: auto;
    margin-right: 1;
}

#perm-box Horizontal Button:last-of-type {
    margin-right: 0;
}

#picker-box Button {
    width: 100%;
    margin-bottom: 1;
}

#picker-box Button:last-of-type {
    margin-bottom: 0;
}

.picker-row {
    height: 3;
    margin-bottom: 1;
}

.picker-row Button {
    width: 1fr;
    margin-right: 1;
    margin-bottom: 0;
}

.picker-row Button:last-of-type {
    width: auto;
    margin-right: 0;
}
"""

# CSS 变量（供上面的样式表引用），与上面的 token 保持一致
CSS_VARIABLES: dict[str, str] = {
    "background": "#1a1b1e",
    "panel": "#24262b",
    "text": TEXT,
    "dim": DIM,
    "subtle": SUBTLE,
    "accent": ACCENT,
    "success": SUCCESS,
    "warning": WARNING,
    "error": ERROR,
    "permission": PERMISSION,
}
