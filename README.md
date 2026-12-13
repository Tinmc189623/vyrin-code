# Vyrin Code

终端里的开源 Agentic 编码助手：模型通过工具调用读写文件、搜索代码、执行 Shell，支持 OpenAI 兼容 Chat Completions、Anthropic Messages、Ollama 原生 `/api/chat` 与 Piyanxiang Message V1.2 XML 四套协议；Piyanxiang 通道覆盖 HTTP/2、SSE、WebSocket、gRPC、WebRTC；HTTP 层全部走 **HTTPX**（异步 + HTTP/2 + 流式），不使用 urllib。

## 能力

- 流式输出模型回复，解析 OpenAI Chat Completions、Anthropic Messages、Ollama `/api/chat` 与 Piyanxiang Message V1.2 XML 四套协议，提取 token 用量
- Agent 循环：文本回复 → 工具调用 → 结果回灌，最多可配轮数
- 内置系统提示约定：范围克制（只改任务所需、不顺手重构或清理无关代码）、复用项目既有模式、根因修复、跑过验证再报完成、失败如实上报；不擅自提交、发包或新建分支
- 启动自动载入全局指令文档 `~/.vyrin/VYRIN.md`，以及工作目录下的 `AGENTS.md`、`AGENT.md`、`VYRIN.md` 项目指令文档，并入系统上下文
- 系统提示注入完整现场信息：公历日期、星期、本地时刻、农历干支生肖月日、当前/上一/下一节气及相距天数、操作系统、主机名、Python 运行时与工作目录；农历与节气由 `lunar-python` 天文历计算，缺库时回退内置节气表
- 分层上下文压缩：工具输出限额折叠、旧结果微压缩（保留首行要点）、轻量裁剪、思考块清理；历史预算扣除输出预留与安全余量，前几步后仍超阈值才自动摘要，摘要可跨轮累积并入，支持 `/compact` 带聚焦指令
- 工具调用权限层：五种审批模式、放行/拒绝名单、写操作目录范围与保护路径；需审批的动作可交互确认本次或会话内放行
- 项目记忆：按工作目录分组存放到 `~/.vyrin/projects/<slug>/memory/`，启动会话把全部记忆条目并入系统上下文；配套写 / 列 / 读 / 删记忆工具
- 技能子系统：扫描用户级与项目级技能目录，解析 `SKILL.md` 元数据；模型可按需读取技能正文，也可按模板创建新技能
- MCP 接入：按配置握手 stdio 子进程或 Streamable HTTP server，发现 tools、resources、prompts 三类原语并桥接成可调用入口，资源按 URI 读取、提示模板按名称与参数获取
- Piyanxiang 传输通道：HTTP/2 请求-响应、SSE 单向分片流、WebSocket 全双工帧、gRPC 一元与双向流、WebRTC DataChannel；WebSocket / gRPC / WebRTC 为可选 extras，未装对应库时仅在选用该通道时报错
- 搜索与资源调用闭环：MCP 资源经 read_resource 桥接工具取回内容并回灌；search_call 在本地未接搜索后端时回灌占位结果，不让模型空转
- 内置编码工具：读文件、写文件、精确替换、列目录、目录树、代码行数/规模统计、glob 找文件、正则全文检索、建目录、移动、复制、删除、跑 Shell、查看 Git 状态/提交历史/分支、HTTP 抓取 URL 文本、会话环境概览；删除与网络抓取归入执行类，需权限确认
- pydantic 入参校验，工具异常回灌模型而不是中断会话
- tiktoken 上下文计数，超限时自动丢弃最旧历史并保持 tool 消息不悬空
- 上下文窗口支持 128K / 256K / 512K / 1M / 1.1M / 1.5M / 2M / 3M / 4M 档位标签，按档位换算 token 数驱动压缩与裁剪，也可直接填 token 数
- Textual 全屏终端界面：可滚动转录区 + 底部状态行（模型 / 目录 / 分支 / 权限模式 / 会话 ID）+ 输入框；审批与右键菜单是独立模态浮层，主界面半透明压暗、不切换整页，菜单出现在右键坐标处；提交会话期间状态行显示转圈指示，模型出字时底部实时显示流式占位预览，整轮结束整块重渲染 Markdown；斜杠命令控制会话；输入框 ↑/↓ 在已提交历史之间翻页，Tab 补全斜杠命令，Ctrl+U 清空输入行；应答文本按 Markdown 解析着色，支持标题、代码块、列表、引用、加粗、行内码；链接输出 OSC8 超链接序列可直接点击，裸地址自动补成链接，代码块内地址保持原样；行内 `$...$` 与块级 `$$...$$` 数学公式经 LaTeX 转 Unicode 后斜体着色展示，代码块内公式不参与解析
- 会话历史落盘：每次会话分配一个会话 ID，消息与标题统一存入 `~/.vyrin/sessions.db`（SQLite），不再使用 JSON 文件存储；启动不自动载入历史，通过 `/resume` 或转录区右键菜单手动选择最近会话恢复；状态行展示短会话 ID，恢复后重放历史消息并复用已有标题，不再重新生成
- 转录区右键菜单：复制最后回复、恢复会话、清空转录区、查看帮助、退出，鼠标右键呼出上下文菜单；点击面板外空白处或按 Esc 取消关闭
- 终端窗口标题：非空会话标题显示为「会话标题 - Vyrin Code」，标题为空时只显示应用名；提交提示词后先填提示词原文，再由模型生成简短标题覆盖；标题随会话入库，恢复历史会话时原样复用；跨平台设置，生成失败不影响主对话

## 安装

```powershell
uv sync
```

uv 自动创建 `.venv`，解析 `pyproject.toml` 里的依赖并锁定到 `uv.lock`，当前项目以可编辑模式装入。

## 配置

用户级配置文件在 `~/.vyrin/config.yml`，参照项目内 `config.example.yml` 填写：

```yaml
protocol:
  provider: openai
  base_url: https://api.openai.com/v1/chat/completions
  api_key: sk-xxxx
  model: gpt-4o-mini
  channel: http2   # 仅 piyanxiang 生效：http2 / sse / websocket / grpc / webrtc
generation:
  max_tokens: 4096
  max_rounds: 20
  timeout: 120
  retries: 3              # 单次请求最多尝试次数（含首次），仅对网络抖动与 5xx 重试
  context_window: 1M        # 模型标称窗口，可填 token 数或档位：128K / 256K / 512K / 1M …
  compact_at_tokens:       # 达到该占用即压缩；留空按可用历史预算 × compact_threshold 算
  # compact_threshold: 0.9
  # 思考：thinking_enabled（true/false）、thinking_effort（low/medium/high）、thinking_budget（仅 anthropic）
  # 可选：temperature、top_p、stop_sequences；top_k 用于 anthropic 与 ollama
  # 压缩：tool_output_limit、keep_recent_rounds、keep_thinking_blocks、max_summary_tokens
  # 预算：reserved_output_tokens、context_safety_margin、context_safety_factor
permission:
  mode: manual  # manual / accept_edits / plan / auto / bypass
  # allow_tools、deny_tools、additional_dirs、protected_paths
skills:
  include_project: true   # 扫描工作目录下的 .skills/
  # extra_dirs: [D:\Projects\skills]
mcp:
  enabled: true
  servers:
    - name: filesystem
      transport: stdio
      command: npx
      args: ["-y", "@modelcontextprotocol/server-filesystem", "."]
    # - name: weather
    #   transport: http
    #   url: http://127.0.0.1:8080/mcp
```

`protocol.provider` 可选 `openai`（Chat Completions 兼容）、`anthropic`（Messages API）、`ollama`（原生 `/api/chat`）、`piyanxiang`（Piyanxiang Message V1.2 XML 报文）。`base_url` 填完整接口地址（含请求路径），客户端不自动追加 `/chat/completions`、`/v1/messages`、`/api/chat` 或 `/v1/pyxml/`，方便对接其他兼容端点。

加载优先级：环境变量 `VYRIN_CODE_*` > 项目 `.env` > `~/.vyrin/config.yml` > 默认值。环境变量按层级用双下划线分隔，如 `VYRIN_CODE_PROTOCOL__BASE_URL`。

### 本地与局域网模型

- **Ollama 原生**：`provider: ollama`，`base_url: http://localhost:11434/api/chat`，`model` 填本地已拉取的模型名（如 `qwen2.5:7b`），无需密钥。
- **OpenAI 兼容端点**：vLLM、LM Studio、LocalAI，以及 Ollama 的 `/v1/chat/completions`，都用 `provider: openai`，`base_url` 填局域网完整地址（如 `http://192.168.1.20:11434/v1/chat/completions`），模型名改为本地模型；无鉴权时 `api_key` 留空。
- 云端服务（DeepSeek、通义百炼等）同样走 `openai`，填对应完整端点与密钥即可。
- **Piyanxiang Message V1.2 端点**：`provider: piyanxiang`，`base_url` 填完整 SOAP 服务路径（如 `http://<主机>:<端口>/v1/pyxml/`），报文为 SOAP 1.2 Envelope，鉴权令牌放在报文 Header，支持单次 XML 响应与 SSE 分片流，携带思考开关、五档推理强度与工具/搜索/资源调用节点。`channel` 选择传输方式：`http2`（默认）、`sse`、`websocket`、`grpc`、`webrtc`；后三者分别需要可选 extras `websocket`、`grpc`、`webrtc`（`uv sync --extra websocket --extra grpc --extra webrtc`）。

### 权限模式

| 模式 | 行为 |
| --- | --- |
| `manual` | 写操作与执行命令前询问，只读工具放行（默认） |
| `accept_edits` | 目录内文件编辑自动放行，执行命令仍询问 |
| `plan` | 仅允许只读操作，写与执行一律拒绝 |
| `auto` | 模型风险分级：低风险放行，中风险转人工，高风险拒绝，模糊转人工；子进程默认永不自动放行 |
| `bypass` | 跳过常规审批与目录范围检查，但保护路径仍硬拦截，高危，谨慎使用 |

规则按拒绝优先求值：`deny_tools` 硬拦截，`allow_tools` 自动放行；写操作限制在工作目录与 `additional_dirs` 内，命中 `protected_paths` 保护路径则拒绝（`bypass` 下同样拦截）。`auto` 模式下，未被硬规则拦截的动作附带当前任务交模型分级：低风险（普通本地操作、清理本次会话新建对象）直接放行；中风险（删除原有文件、生产变更、外部写入、安全修改）转人工确认；高风险（跨边界敏感数据外泄）直接拒绝；判定模糊或审查出错则不自动执行，转人工确认。Shell 子进程在 `auto` 下默认永不自动放行，人工拒绝即为最终结果。询问时可选允许本次、会话内放行该工具或拒绝。

### 技能

每个技能是一个含 `SKILL.md` 的目录：顶部 `---` 包裹 YAML，写 `name` 与 `description`，其余为正文步骤。默认扫用户级 `~/.vyrin/skills/` 与项目级工作目录 `.skills/`，可在 `skills.extra_dirs` 追加目录。会话启动时技能清单并入系统提示，模型可用 `read_skill` 读取正文；`create_skill` 按模板新建技能骨架。

### MCP

`mcp.servers` 列表逐个配置：`transport: stdio` 走本地子进程（`command` / `args` / `env`），`transport: http` 走 Streamable HTTP（`url` / `headers`）。启动时完成 JSON-RPC 握手，依次发现工具、资源、提示模板：工具以 `server__tool` 命名注册；资源经 `server__read_resource` 传 URI 读取；提示模板经 `server__get_prompt` 传名称与参数获取。发现到的资源与提示清单并入系统提示。单个 server 接入失败不影响其余，记录日志后跳过。

## 运行

不带子命令直接启动即进入 REPL；也可显式用 `repl` 子命令：

```powershell
uv run vyrin-code
# 或
uv run vyrin-code repl
# 或
uv run python -m vyrin_code
```

常用参数：

| 参数 | 作用 |
| --- | --- |
| `--model <名称>` | 覆盖默认模型 |
| `--workdir <路径>` | 覆盖工作目录 |
| `--provider <名称>` | 覆盖协议提供商：openai / anthropic / ollama / piyanxiang |
| `--debug` | 开启 DEBUG 日志 |

其他子命令：

| 命令 | 作用 |
| --- | --- |
| `version` | 打印版本号 |
| `config` | 打印当前配置概览（密钥脱敏，不回显明文） |

### 斜杠命令

| 命令 | 作用 |
| --- | --- |
| `/help` | 查看帮助 |
| `/tools` | 列出全部可用工具 |
| `/skills` | 列出全部可用技能 |
| `/resume` | 手动列出最近会话并载入，不自动恢复历史 |
| `/delete <ID 或前缀>` | 删除指定历史会话及其导出文件 |
| `/model <名称>` | 切换模型 |
| `/clear` | 清空会话历史 |
| `/new` | 落盘当前会话后开启全新会话 |
| `/export` | 把当前会话导出为 Markdown 文件 |
| `/stats` | 统计消息数、角色分布、工具调用次数与估算 token 占用 |
| `/compact [重点]` | 摘要压缩会话历史，可带聚焦指令指定保留重点 |
| `/exit` | 退出 |

## 内置工具

| 工具 | 说明 |
| --- | --- |
| `read_file` | 按行号读取文本片段，头部给出大小与总行数；自动识别二进制文件并拒绝，起始越界友好提示 |
| `read_files` | 批量读取多个文件，去重保序、上限 20 个，并发读取；单文件失败只返回段内错误，不中断其余 |
| `project_overview` | 一轮汇总项目全貌：顶层目录、按语言聚合的文件数与行数、文件总量，附 README 开头摘要 |
| `diff_files` | 对比两个文本文件，输出统一格式 diff 与增删行统计；二进制、目录或缺失文件给出提示 |
| `write_file` | 覆写文件并自动创建父目录；临时文件落盘后原子替换，保留原权限，返回字节数与行数 |
| `edit_file` | 精确字符串替换，支持全量替换；原子写入，返回替换处数与字节增减；空片段与多匹配未授权时拦截 |
| `list_directory` | 目录优先排序列出文件与子目录，附文件大小、符号链接标记与条目/总大小汇总 |
| `file_tree` | 以树形结构列出目录文件与子目录（目录优先、附大小），可限制递归深度；跳过依赖目录、二进制与忽略文件 |
| `code_stats` | 统计目录内文本文件数量、总行数与字节数，按后缀分组汇总；跳过依赖目录、二进制与超大文件 |
| `create_directory` | 创建目录（父目录一并创建），目录已存在时不报错 |
| `move_path` | 移动 / 重命名文件或目录到目标路径，目标父目录自动创建 |
| `copy_path` | 复制文件或整棵目录树到目标路径，保留文件元数据，目标父目录自动创建 |
| `delete_path` | 删除文件或目录；目录默认只能删空目录，`recursive=true` 递归删除；高风险操作需权限确认，禁止删除工作目录本身 |
| `glob_files` | glob 模式递归匹配文件名，跳过依赖目录、二进制与忽略文件，结果限上限 |
| `search_text` | 正则全文检索，输出 文件:行号:内容，跳过二进制与超大文件，命中行截断展示 |
| `run_shell` | 执行 Shell 命令，可选 bash / pwsh / cmd 解释器；`background=true` 放后台运行并返回任务 ID，前台带超时与输出截断 |
| `kill_shell` | 按后台任务 ID 终止仍在运行的命令，已退出任务返回当前状态 |
| `list_background` | 列出后台任务：ID、解释器、状态、运行时长与输出字节数 |
| `git_status` | 分支与上游、最近提交、暂存/未暂存/未跟踪改动概览 |
| `git_log` | 查看最近提交历史，按时间倒序列出短哈希、作者、日期与信息首行 |
| `git_branch` | 列出本地分支，当前分支用 `*` 标记，并给出远程分支名 |
| `http_fetch` | 经 HTTPX 发起 GET 抓取网页或接口文本，返回状态码与截断正文；只做读取，不提交表单、不向外部写入 |
| `env_info` | 汇总当前会话环境：工作目录、操作系统、Python 版本、主机名、协议提供商与模型；不读取或打印敏感环境变量值 |
| `list_skills` | 列出可用技能的名称、简介、来源、路径与正文规模 |
| `read_skill` | 按名称读取技能正文步骤，校验文件存在与空正文 |
| `create_skill` | 校验名称与重名后按模板创建技能目录与 `SKILL.md`，返回路径 |
| `list_memory` | 列出当前工作目录对应项目的全部记忆条目，返回名称、更新时间与正文规模 |
| `read_memory` | 按名称读取一条项目记忆的正文内容 |
| `write_memory` | 写入或覆盖一条项目记忆；同名条目替换，用于记录本项目偏好、约定与累积要点 |
| `delete_memory` | 按名称删除一条项目记忆 |
| `<server>__read_resource` | 读取该 MCP server 暴露的资源（传 URI） |
| `<server>__get_prompt` | 调用该 MCP server 的提示模板（传名称与参数） |

## 目录结构

```
vyrin_code/
├── __init__.py         # 版本号与包导出
├── __main__.py         # python -m 入口
├── cli.py              # typer 入口、repl / version / config 子命令与默认 REPL
├── config.py           # pydantic-settings 配置
├── exceptions.py       # 异常层级
├── context.py          # 全局与项目指令文档加载
├── session_store.py    # 会话 ID 分配、SQLite 历史落盘 / 恢复
├── llm/
│   ├── client.py       # HTTPX 异步流式客户端
│   ├── types.py       # 跨协议共享的调用与结果结构
│   ├── piyanxiang.py   # Piyanxiang Message V1.2 XML 报文构造与解析
│   └── transport/      # 多通道传输：http/sse/websocket/grpc/webrtc 与分片聚合
├── agent/
│   ├── loop.py         # Agent 主循环与消息历史
│   ├── compact.py      # 分层上下文压缩管线
│   ├── permissions.py  # 工具调用权限决策层
│   └── tool_parse.py  # 内联伪 XML 工具调用标签解析
├── skills/             # 技能发现、读取与创建（manager.py）
├── memory/             # 项目记忆条目存储、加载与读写（manager.py）
├── mcp/                # MCP 连接、发现与桥接调用（connection / rpc / stdio / http / tool）
├── tools/              # 工具基类、注册表与内置工具
├── ui/
│   ├── app.py          # Textual 应用装配、repl 主循环与 UI 门面
│   ├── theme.py        # 配色 token 与全局样式表
│   ├── widgets.py      # 转录区 / 状态行 / 审批弹窗
│   └── renderer.py     # Markdown 公式转换、链接化等复用纯函数
└── utils/
    ├── calendar.py     # 公历、农历与节气计算
    ├── logging.py     # 日志初始化
    └── tokenize.py    # token 计数与历史截断
```

## 扩展新工具

1. 在 `tools/` 下新建文件，继承 `BaseTool`，声明 `name`、`description`、`parameters`（JSON Schema）；
2. 实现 `async run(ctx, args) -> str`，入参用 pydantic 模型校验；
3. 在 `tools/__init__.py` 的 `build_registry` 里登记实例。

## 依赖一览

httpx[http2]、orjson、rich、prompt-toolkit、textual、typer、pydantic、pydantic-settings、python-dotenv、aiofiles、GitPython、tenacity、loguru、platformdirs、tiktoken、pathspec、packaging、pyyaml、pylatexenc（LaTeX 公式转 Unicode）、lunar-python（农历与节气）。

可选 extras（按通道按需安装）：

| extra | 库 | 通道 |
| --- | --- | --- |
| `websocket` | websockets | WebSocket 全双工帧 |
| `grpc` | grpcio | gRPC 一元与双向流 |
| `webrtc` | aiortc | WebRTC DataChannel |
