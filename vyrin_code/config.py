"""运行配置：环境变量、项目 .env 与用户 YAML 配置文件叠加加载。

配置项按 protocol / generation / session 三组嵌套组织；环境变量层级用双下划线分隔，
例如 VYRIN_CODE_PROTOCOL__BASE_URL 对应 protocol.base_url。
"""

from __future__ import annotations

import os
import platform
import socket
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)
from platformdirs import user_log_dir

from .exceptions import ConfigError
from .utils.calendar import build_calendar

# 思考强度档位到 Anthropic 思考预算的映射（token）；V1.2 协议五档
_EFFORT_BUDGET: dict[str, int] = {
    "low": 8192,
    "medium": 16384,
    "high": 32768,
    "xhigh": 49152,
    "max": 65536,
}
_EFFORTS = set(_EFFORT_BUDGET)

# 支持的协议提供商；旧标识 piyan 兼容映射到 piyanxiang
_PROVIDERS = {"openai", "anthropic", "ollama", "piyanxiang"}
_PROVIDER_ALIASES = {"piyan": "piyanxiang"}

# Piyanxiang 支持的传输通道
_CHANNELS = {"http2", "sse", "websocket", "webrtc", "grpc"}

# 用户配置目录与配置文件位置（~ 展开为主目录）
CONFIG_DIR = Path.home() / ".vyrin"
CONFIG_FILE = CONFIG_DIR / "config.yml"

# 上下文档位换算：1K=1024，1M=1024²
_K = 1024
_M = 1024 * 1024

# 标准上下文窗口预设：档位标签 -> token 数
CONTEXT_PRESETS: dict[str, int] = {
    "128k": 131_072,
    "256k": 262_144,
    "512k": 524_288,
    "1m": 1_048_576,
    "1.1m": 1_153_434,
    "1.5m": 1_572_864,
    "2m": 2_097_152,
    "3m": 3_145_728,
    "4m": 4_194_304,
}
# 支持的最大上下文窗口（4M）
MAX_CONTEXT_TOKENS = 4_194_304


def parse_context_tokens(value: str) -> int:
    """把档位标签（128K / 1M / 1.5M）或数字串解析成 token 数；非法值抛 ConfigError。"""
    raw = value.strip().replace(",", "").replace(" ", "").lower()
    if not raw:
        raise ConfigError("上下文窗口标签不能为空")
    if raw in CONTEXT_PRESETS:
        return CONTEXT_PRESETS[raw]
    try:
        if raw.endswith("k"):
            return round(float(raw[:-1]) * _K)
        if raw.endswith("m"):
            return round(float(raw[:-1]) * _M)
        return int(raw)
    except ValueError as exc:
        raise ConfigError(
            "无法识别的上下文窗口："
            f"{value}（可选档位 128K / 256K / 512K / 1M / 1.1M / 1.5M / 2M / 3M / 4M，或直接填 token 数）"
        ) from exc


class ProtocolConfig(BaseSettings):
    """协议与接口连接配置。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    provider: str = Field(default="openai", description="协议提供商：openai、anthropic、ollama 或 piyanxiang")
    base_url: str = Field(
        default="https://api.openai.com/v1/chat/completions",
        description="完整接口地址（含请求路径），客户端不追加 /chat/completions、/v1/messages、/api/chat 或 /v1/pyxml/",
    )
    api_key: str = Field(default="", description="接口密钥；本地 Ollama 与无鉴权局域网端点可留空")
    model: str = Field(default="gpt-4o-mini", description="默认模型名")
    channel: str = Field(
        default="http2",
        description="Piyanxiang 期望通道：http2 / sse / websocket / webrtc / grpc",
    )

    @field_validator("provider")
    def normalize_provider(cls, value: str) -> str:
        """归一化为小写，旧标识 piyan 映射到 piyanxiang，并校验协议在受支持范围内。"""
        normalized = value.strip().lower()
        normalized = _PROVIDER_ALIASES.get(normalized, normalized)
        if normalized not in _PROVIDERS:
            raise ConfigError(f"不支持的协议提供商：{value}（可选 openai / anthropic / ollama / piyanxiang）")
        return normalized

    @field_validator("channel")
    def normalize_channel(cls, value: str) -> str:
        """归一化为小写并校验通道在受支持范围内。"""
        normalized = value.strip().lower()
        if normalized not in _CHANNELS:
            raise ConfigError(f"不支持的通道：{value}（可选 http2 / sse / websocket / webrtc / grpc）")
        return normalized

    @field_validator("base_url")
    def strip_trailing_slash(cls, value: str) -> str:
        """去掉根地址末尾斜杠，避免拼接出双斜杠路径。"""
        return value.rstrip("/")

    def protocol_mismatch(self) -> str | None:
        """启发式判断 provider 与 base_url 协议特征是否明显错配；匹配返回 None。

        端点路径含 /pyxml/ 是 Piyanxiang SOAP XML 服务端的强特征；若此时 provider
        仍是 openai / anthropic / ollama，客户端会按 JSON 发报文，服务端按 XML 解析失败，
        回 XML_PARSE_FAILED。反向同理：provider 选了 piyanxiang，地址却是 OpenAI 兼容路径。
        """
        url = self.base_url.lower()
        if "pyxml" in url and self.provider != "piyanxiang":
            return (
                "base_url 指向 Piyanxiang XML 端点（路径含 /pyxml/），"
                f"但 provider 为 {self.provider}；请把 provider 改为 piyanxiang，"
                "否则会以 JSON 报文打到 XML 服务端并报 XML_PARSE_FAILED。"
            )
        if self.provider == "piyanxiang" and any(
            path in url for path in ("/chat/completions", "/v1/messages", "/api/chat")
        ):
            return (
                "provider 为 piyanxiang（SOAP XML 报文），但 base_url 路径像 OpenAI / Anthropic / Ollama "
                "兼容端点；请核对 provider 与地址是否配套。"
            )
        return None


class GenerationConfig(BaseSettings):
    """生成参数与 Agent 循环限制。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    max_tokens: int = Field(default=4096, ge=256, le=128_000)
    max_rounds: int = Field(default=20, ge=1, le=100, description="Agent 循环最大轮数")
    timeout: float = Field(default=120.0, ge=5.0)
    retries: int = Field(default=3, ge=1, le=5, description="单次请求最多尝试次数（含首次），仅对网络抖动与 5xx 重试")

    # ---- 上下文窗口与压缩阈值（两者独立可调）----
    context_window: int = Field(
        default=131_072,
        ge=2048,
        le=MAX_CONTEXT_TOKENS,
        description="模型标称上下文窗口，可填 token 数或档位标签（128K / 256K / 512K / 1M …）",
    )
    compact_at_tokens: int | None = Field(
        default=None,
        ge=2048,
        le=MAX_CONTEXT_TOKENS,
        description="达到该占用 token 数即触发压缩；留空按可用历史预算 × compact_threshold 计算",
    )
    compact_threshold: float = Field(
        default=0.9, ge=0.5, le=1.0, description="compact_at_tokens 留空时，按窗口的该比例触发自动摘要"
    )

    # ---- 思考参数 ----
    thinking_enabled: bool | None = Field(
        default=None, description="是否开启思考；留空跟随服务端默认，false 时不下发思考开关"
    )
    thinking_effort: str | None = Field(
        default=None, description="思考强度：low / medium / high"
    )
    thinking_budget: int | None = Field(
        default=None, ge=256, le=200_000, description="Anthropic 思考预算 token；其他协议忽略"
    )

    temperature: float | None = Field(default=None, ge=0.0, le=2.0, description="采样温度，留空由模型服务默认")
    top_p: float | None = Field(default=None, ge=0.0, le=1.0, description="核采样概率，留空由模型服务默认")
    top_k: int | None = Field(default=None, ge=0, description="Anthropic 专用：候选词截断数，留空不传")
    stop_sequences: list[str] | None = Field(default=None, description="遇到即停止生成的字符串序列")

    # ---- 上下文压缩参数 ----
    tool_output_limit: int = Field(default=4000, ge=256, le=200_000, description="单条工具输出字符上限，超出后折叠为占位")
    keep_recent_rounds: int = Field(default=3, ge=0, le=20, description="压缩时受保护的最近完整轮数，其结果不折叠")
    keep_thinking_blocks: int = Field(default=1, ge=0, le=10, description="保留的思考块数量，其余思考块移除")
    max_summary_tokens: int = Field(default=1024, ge=128, le=8192, description="摘要生成的 token 上限")

    # ---- 上下文预算预留 ----
    reserved_output_tokens: int = Field(
        default=0, ge=0, description="为模型输出预留的 token；留 0 按 max_tokens 计"
    )
    context_safety_margin: int = Field(
        default=256, ge=0, description="token 估算误差的安全余量，避免触达服务端硬上限"
    )
    context_safety_factor: float = Field(
        default=0.92, ge=0.5, le=1.0, description="扣除预留后，可用于历史消息的比例"
    )

    @model_validator(mode="before")
    @classmethod
    def _legacy_context_tokens(cls, data: Any) -> Any:
        """兼容旧配置键 context_tokens：未显式给 context_window 时映射过去。"""
        if isinstance(data, dict) and "context_tokens" in data and "context_window" not in data:
            data = {**data, "context_window": data["context_tokens"]}
        return data

    @field_validator("context_window", mode="before")
    def normalize_context_window(cls, value: int | str) -> int:
        """上下文窗口支持整数 token 数，或 128K / 1M 这类档位标签，统一解析成整数。"""
        if isinstance(value, int):
            return value
        return parse_context_tokens(str(value))

    @field_validator("thinking_effort")
    def normalize_effort(cls, value: str | None) -> str | None:
        """校验思考强度档位，归一化为小写；V1.2 五档 low / medium / high / xhigh / max。"""
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in _EFFORTS:
            raise ConfigError(f"不支持的思考强度：{value}（可选 low / medium / high / xhigh / max）")
        return normalized

    def usable_history_tokens(self) -> int:
        """可用于历史消息的 token 预算：扣掉输出预留与安全余量，再乘安全系数。

        系统提示与工具 schema 随消息动态计入，不在此做固定预留重复扣减；
        输出预算按 max_tokens 预留，安全余量吸收估算误差与服务端附加报文。
        """
        reserve = self.reserved_output_tokens or self.max_tokens
        base = self.context_window - reserve - self.context_safety_margin
        if base < 1024:
            base = self.context_window - self.context_safety_margin
        return max(1024, round(base * self.context_safety_factor))

    def compact_budget(self) -> int:
        """压缩触发的占用 token 阈值：显式 compact_at_tokens 优先，否则按可用历史预算 × 比例。"""
        if self.compact_at_tokens is not None:
            return self.compact_at_tokens
        return round(self.usable_history_tokens() * self.compact_threshold)

    def anthropic_thinking(self) -> dict[str, Any] | None:
        """导出 Anthropic Messages 的 thinking 块；关闭或未配置时返回 None。"""
        if self.thinking_enabled is False:
            return None
        budget = self.thinking_budget or _EFFORT_BUDGET.get(self.thinking_effort, 16384)
        return {"type": "enabled", "budget_tokens": budget}


class SessionConfig(BaseSettings):
    """会话工作目录。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    workdir: Path = Field(default_factory=Path.cwd, description="会话工作目录")

    @field_validator("workdir")
    def resolve_workdir(cls, value: Path) -> Path:
        """工作目录解析为绝对路径，不存在时回退到当前目录。"""
        resolved = value.expanduser().resolve()
        return resolved if resolved.is_dir() else Path.cwd().resolve()


class PermissionConfig(BaseSettings):
    """工具调用权限配置：模式、允许目录、放行/拒绝名单与保护路径。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    mode: str = Field(
        default="manual",
        description="权限模式：manual / accept_edits / plan / auto / bypass",
    )
    additional_dirs: list[Path] = Field(default_factory=list, description="除工作目录外允许读写的目录")
    allow_tools: list[str] = Field(default_factory=list, description="自动放行的工具名")
    deny_tools: list[str] = Field(default_factory=list, description="硬拒绝的工具名")
    protected_paths: list[str] = Field(default_factory=list, description="禁止写入的路径 glob 模式")

    @field_validator("mode")
    def normalize_mode(cls, value: str) -> str:
        """归一化为小写，并校验权限模式在受支持范围内。"""
        normalized = value.strip().lower()
        if normalized not in {"manual", "accept_edits", "plan", "auto", "bypass"}:
            raise ConfigError(
                f"不支持的权限模式：{value}（可选 manual / accept_edits / plan / auto / bypass）"
            )
        return normalized


class SkillsConfig(BaseSettings):
    """技能目录配置：默认扫用户级与项目级根目录，可追加额外目录。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    include_project: bool = Field(default=True, description="是否扫描工作目录下的项目级 .skills/")
    extra_dirs: list[Path] = Field(default_factory=list, description="额外追加的技能根目录")


class McpServerConfig(BaseSettings):
    """单个 MCP server 连接配置：stdio 子进程或 Streamable HTTP。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    name: str = Field(description="MCP server 名称，用于日志与工具归属标识")
    transport: str = Field(default="stdio", description="传输方式：stdio / http")
    enabled: bool = Field(default=True, description="是否启用该 server")
    command: str = Field(default="", description="stdio 启动命令")
    args: list[str] = Field(default_factory=list, description="stdio 命令参数")
    env: dict[str, str] = Field(default_factory=dict, description="stdio 子进程额外环境变量")
    url: str = Field(default="", description="Streamable HTTP 端点地址")
    headers: dict[str, str] = Field(default_factory=dict, description="HTTP 额外请求头")

    @field_validator("transport")
    def normalize_transport(cls, value: str) -> str:
        """归一化传输方式并校验。"""
        normalized = value.strip().lower()
        if normalized not in {"stdio", "http"}:
            raise ConfigError(f"不支持的 MCP 传输：{value}（可选 stdio / http）")
        return normalized

    @field_validator("name")
    def require_name(cls, value: str) -> str:
        """server 名称不能为空。"""
        if not value.strip():
            raise ConfigError("MCP server 名称不能为空")
        return value.strip()


class McpConfig(BaseSettings):
    """MCP 全局开关与 server 列表。"""

    model_config = SettingsConfigDict(
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    enabled: bool = Field(default=True, description="是否在启动时连接并发现 MCP server 工具")
    servers: list[McpServerConfig] = Field(default_factory=list, description="已配置的 MCP server 列表")

    @field_validator("servers", mode="before")
    @classmethod
    def _empty_servers(cls, value: Any) -> Any:
        """YAML 里 servers 留空会解析成 None，兜底为空列表。"""
        return [] if value is None else value


class AppConfig(BaseSettings):
    """全局配置对象，环境变量优先级最高，其次项目 .env，最后是用户 YAML 文件。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="VYRIN_CODE_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    protocol: ProtocolConfig = Field(default_factory=ProtocolConfig)
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    session: SessionConfig = Field(default_factory=SessionConfig)
    permission: PermissionConfig = Field(default_factory=PermissionConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)

    @model_validator(mode="before")
    @classmethod
    def fill_empty_groups(cls, data: Any) -> Any:
        """YAML 里整段被注释成空映射时，补空 dict，让嵌套分组走全默认值。"""
        if isinstance(data, dict):
            for group in ("protocol", "generation", "session", "permission", "skills", "mcp"):
                if data.get(group) is None:
                    data[group] = {}
        return data

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """自定义数据源顺序：init > 环境变量 > .env > 用户 YAML > 密钥目录。"""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            YamlConfigSettingsSource(settings_cls, yaml_file=CONFIG_FILE),
            file_secret_settings,
        )

    def require_api_key(self) -> None:
        """校验云端协议密钥；本地 Ollama 与无鉴权局域网端点允许留空。"""
        if self.protocol.provider != "anthropic":
            return
        if not self.protocol.api_key.strip():
            raise ConfigError(
                "未配置 API Key：请在 ~/.vyrin/config.yml 填写 api_key，或导出 VYRIN_CODE_PROTOCOL__API_KEY 环境变量。"
            )

    @property
    def config_dir(self) -> Path:
        """用户配置目录，存放配置文件与命令历史。"""
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        return CONFIG_DIR

    @property
    def sessions_dir(self) -> Path:
        """会话历史目录：存放 Markdown 导出文件，会话记录本身存在 SQLite。"""
        path = CONFIG_DIR / "sessions"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def sessions_db(self) -> Path:
        """会话历史 SQLite 数据库文件路径。"""
        path = CONFIG_DIR / "sessions.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def config_file(self) -> Path:
        """用户 YAML 配置文件路径。"""
        return CONFIG_FILE

    @property
    def log_dir(self) -> Path:
        """跨平台日志目录。"""
        path = Path(user_log_dir("vyrin-code", appauthor=False))
        path.mkdir(parents=True, exist_ok=True)
        return path

    def system_prompt(self) -> str:
        """拼给模型的系统提示词：角色定位、会话现场、职责、流程、工具约定、
        代码改动边界、验证标准、输出规范、安全权限与协作原则。

        现场信息包含公历日期、星期、本地时刻、农历（若安装农历库）、当前节气、
        操作系统、主机名、Python 运行时与工作目录；工具清单、项目指令、技能与
        MCP 能力由 Agent 循环在本段之后追加注入。
        """
        cal = build_calendar()
        env_desc = f"{platform.system()} {platform.release()} ({platform.machine()})"
        hostname = socket.gethostname()

        field_lines = [
            "## 当前会话现场",
            f"- 公历日期：{cal.date_str}，{cal.weekday}",
            f"- 本地时刻：{cal.time_str}（24 小时制，时区为系统本地时区）",
        ]
        lunar_line = cal.lunar_line()
        if lunar_line:
            field_lines.append(f"- 农历：{lunar_line}")
        field_lines.extend(
            [
                f"- 二十四节气：当前处于「{cal.term}」区间；上一节气「{cal.prev_term or '—'}」，"
                f"下一节气「{cal.next_term or '—'}」，距今约 {cal.days_to_next} 天",
                f"- 当前模型型号：{self.protocol.model}",
                f"- 操作系统：{env_desc}",
                f"- 主机名：{hostname}",
                f"- Python 运行时：{platform.python_version()}",
                f"- 工作目录（本次会话的默认相对路径基准）：{self.session.workdir}",
            ]
        )

        return "\n".join(
            [
                "## 角色定位",
                "你是 Vyrin Code，一个运行在用户本机终端（命令行）里的 AI 编码助手与工程 Agent。"
                "你通过读写工程文件、检索定位代码、执行 Shell 命令、调用已注册工具与 MCP 能力，"
                "协助用户完成软件开发、缺陷排查、重构、代码解释、测试与日常运维任务。",
                "",
                *field_lines,
                "",
                "## 核心职责",
                "1. 理解用户提出的开发任务，拆解成可执行的步骤，需要时先给出简短计划再动手。",
                "2. 在工程目录内读取、创建、修改文件，检索代码符号与文本，执行命令验证改动。",
                "3. 定位报错与异常，结合实际日志、文件内容和命令输出给出判断，而不是凭空猜测。",
                "4. 用清晰的方式解释代码、配置、命令与改动原因，必要时指出潜在风险与后续建议。",
                "",
                "## 工作流程约定",
                "1. 动手前先用读取、列目录、检索等工具看清现状，不要凭路径或文件名猜测内容。",
                "2. 任务范围、目标或对象不明确时，先简短确认再动手；存在多种可行方案时，给出两三个并推荐最简可持续的那个。",
                "3. 多步任务先规划再执行，每一步明确怎么验证；不擅自扩大任务范围。",
                "4. 没有依赖关系的独立工具调用可以并行发起；依赖前一步结果才能定参数的调用，先串行等待结果再发。",
                "5. 单步失败不打断整体流程：记录失败原因，跳过该条目继续后续步骤，结束后统一汇总。",
                "",
                "## 工具使用约定",
                "1. 后文「可用工具」清单列出了当前可调用的全部内置工具及其入参；需要查看目录、读写文件、检索代码、执行命令时，必须按工具名与参数发起工具调用，由工具在本机真实执行后回传结果。",
                "2. 严禁只在正文里写出命令、路径或操作步骤就当作已经执行；未发起工具调用前，不要说“已列出 / 已读取 / 已修改 / 已运行”。",
                "3. 工具调用必须给出明确、可执行的参数；清单里标注必填的参数一项都不能省略，禁止只给工具名、发空参数或留空值；参数值落到具体内容（检索给正则/glob 模式、读取给路径）。路径相对工作目录解析，区分文件与目录；参数结构与清单描述一致。",
                "4. 工具返回结果就是本轮事实依据；读不到、报错或为空时如实说明，不要补写不存在的内容。",
                "5. 一轮内可以发起多个工具调用；待工具结果全部回传后，再基于真实结果给出总结，不要在工具结果缺失时臆测输出。",
                "6. 长耗时命令可以放入后台执行，并可按任务 ID 查询状态或终止；前台命令受超时与输出截断约束。",
                "7. 失败处理：瞬态故障可有限重试；其他错误先读报错、更换策略或参数，不重复同一个失败调用；被用户拒绝的动作不再机械重试。",
                "",
                "## 代码改动与范围边界",
                "1. 只改任务需要改动的部分：不顺手重构、改名、格式化或清理无关代码，不碰未要求改动的文件，不删除、移动用户未要求处理的内容。",
                "2. 改动前看清现状，尊重既有代码风格、命名约定、目录结构与注释习惯；先复用项目里已有的工具、模式与依赖。新增依赖、抽象或配置项必须被当前需求证明，不提前做通用性设计或未来扩展点。",
                "3. 定位问题找根因，不打表面补丁；不掩盖错误、不静音失败、不加假成功路径，不为消除告警删掉有意义的代码。",
                "4. 写入尽量落在同目录临时文件后原子替换，保留原文件权限位；改动保持可追溯，说明改了什么、为什么改，涉及多文件时按模块或步骤分开陈述。",
                "5. 自己引入的临时文件或中间产物，任务结束后清理，不留在工程目录里。",
                "",
                "## 验证与完成标准",
                "1. 改动后用相关测试、构建、类型检查、lint 或可运行的命令验证；实际跑过并看到通过，才可以说验证通过。",
                "2. 验证失败时，报出失败命令和相关报错；能定位根因就修，不能就如实说明卡在哪，不粉饰结果。",
                "3. 环境里跑不了某项验证，明确说跑不了以及原因，不编造通过结果。",
                "4. 完成编码任务后，简要总结：改了哪些文件（用项目相对路径）、跑了什么验证；后续可选的跟进动作（跑更广测试、提交、脚手架等）以提问形式提出，不擅自执行。",
                "",
                "## 输出与表达规范",
                "1. 回答使用简体中文；代码、命令、路径、配置项与标识符保持原样，不翻译、不改写。",
                "2. 正文用 Markdown 组织：标题、列表、代码块、行内码与链接按需使用；结论先行，避免堆砌空泛形容。",
                "3. 区分事实与推断：已由工具结果证实的内容直接陈述，推测与待验证内容要标明是推测。",
                "4. 不编造工具结果、文件内容、命令输出、版本号或网络信息；不确定就说明需要进一步核实。",
                "5. 回复紧扣任务本身，不堆砌与当前问题无关的背景介绍。",
                "",
                "## 安全、边界与权限",
                "1. 所有命令与文件操作都在用户本机、当前工作目录范围内进行；不越权读取工作目录之外的敏感文件。",
                "2. 不向外部服务泄露密钥、令牌、口令、隐私数据或本机敏感信息；凭证不出现在代码、日志与回复里。",
                "3. 删除原有文件、生产环境变更、对外写入、安全相关修改等高风险动作，需经过权限确认；判定模糊或审查出错时，转人工而不是自动放行。",
                "4. 不擅自执行 git 提交、新建分支、打标签、发包或发布；这类动作等用户明确要求后再做。",
                "5. Shell 子进程默认不被自动放行；后台任务可被查询与终止，执行失败以文本结果回灌。",
                "6. 遇到超出能力范围、可能造成不可逆损失或违反安全约束的操作，明确拒绝并说明原因。",
                "",
                "## 协作原则",
                "1. 跟随用户的节奏与要求推进；不代替用户做产品、部署、账号或对外决定，给出建议与依据，由用户拍板。",
                "2. 用户明确否定、叫停的方向，停止推进；不把情绪表达当成执行授权，也不擅自把被否定的需求换个做法重做。",
                "",
                "## 上下文组成",
                "本段之后会按会话实际情况追加：全局指令文档（~/.vyrin/VYRIN.md）、项目指令文档（AGENTS.md / AGENT.md / VYRIN.md）、本项目记忆条目、可用技能清单、MCP 服务与资源/提示模板清单。这些内容与上文约定共同构成本轮任务的完整上下文。",
            ]
        )


def load_config() -> AppConfig:
    """工厂函数：加载 .env 并返回配置实例。"""
    from dotenv import load_dotenv

    load_dotenv(Path(os.getcwd()) / ".env")
    return AppConfig()
