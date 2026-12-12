"""终端 UI 子包。

注意：本模块不预导入 app，避免 app → agent.loop → ui 形成循环导入；
需要应用类时直接从 .ui.app 子模块导入。
"""

from .renderer import TerminalUI

__all__ = ["TerminalUI"]
