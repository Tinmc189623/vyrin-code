"""Vyrin Code 自定义异常层级。"""


class VyrinCodeError(Exception):
    """所有 Vyrin Code 异常的基类。"""


class ConfigError(VyrinCodeError):
    """配置缺失或非法（如未填 API Key）。"""


class LLMRequestError(VyrinCodeError):
    """大模型接口请求失败，包含 HTTP 状态码与响应片段。"""

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"LLM 请求失败 [{status_code}]: {detail}")


class ToolError(VyrinCodeError):
    """工具执行失败，错误信息会回灌给模型而不是中断会话。"""


class ToolArgumentError(ToolError):
    """工具入参未通过 pydantic 校验。"""
