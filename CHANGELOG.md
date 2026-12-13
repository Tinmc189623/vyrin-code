# 变更日志

本项目遵循语义化版本号，格式参照 Keep a Changelog。

## [0.2.0] - 2026-12-13

- 会话存储改为纯 SQLite：移除旧版一文件一会话的 JSON 迁移逻辑，消息与标题统一落 `~/.vyrin/sessions.db`；旧库结构自动补齐标题列。
- 会话标题持久化入库；恢复历史会话时复用已有标题并直接设置窗口标题，不再向模型重新生成。
- 终端窗口标题组合为「会话标题 - Vyrin Code」：会话标题为空时只显示应用名；截断只作用于会话标题，后缀完整保留。
- 系统提示词按编码 Agent 通行做法重构：明确范围克制（只改任务所需、不顺手重构清理）、根因修复、复用优先、验证后再报完成、失败如实上报、不擅自提交或发包；补充无依赖并行调用、用户拒绝不重试与收尾汇报规范。
- 文档同步：补齐内置工具表（目录树、规模统计、文件增删改移复制、Git 日志/分支、网络抓取、环境概览、记忆读写列删）与目录结构；运行入口补默认 REPL 与 `version` / `config` 子命令；配置样例补重试次数项，依赖一览补 `pylatexenc`、`lunar-python`。

## [0.1.3] - 2026-12-13

- 会话持久化从一文件一会话的 JSON 改为 SQLite（`~/.vyrin/sessions.db`）：消息按会话一行存储，upsert 落盘；旧版 JSON 会话记录在首次访问时自动迁移入库，Markdown 导出仍写文件。
- 新增 `read_files` 批量读取工具：去重保序、上限 20 个文件并发读取，单文件失败只返回段内错误，不中断其余文件。
- 新增 `project_overview` 项目概览工具：遍历聚合文件数与行数、按语言归类，收集顶层目录并摘出 README 摘要。
- Agent 主循环把同一轮的多个工具调用改为并发执行，结果按原调用顺序回灌；审批弹窗经锁串行化，避免并发下多个审批同时压栈。
- 会话管理补齐：`/new` 落盘当前会话后开启新会话；`/export` 把当前会话导出为 Markdown；`/delete <ID 或前缀>` 删除历史会话及其导出文件；会话选择浮层每行附删除入口。
- 输入框 ↑/↓ 在已提交历史之间翻页，重复输入不重复入列，翻到末尾清空输入框。
- 新增 `diff_files` 文件对比工具：输出统一格式 diff 与增删行统计，二进制、目录或缺失文件给出友好提示。
- 新增 `/stats` 会话统计：消息总数、角色分布、工具调用次数与估算 token 占用及上下文窗口占比。
- 输入框 Tab 在已注册斜杠命令间按前缀轮换补全，Ctrl+U 清空当前输入行。
- 新增 `vyrin-code config` 子命令：脱敏打印当前配置概览（密钥不回显明文）。
- 请求重试次数改为可配置：`generation.retries`（默认 3，范围 1–5），仅对网络抖动与 5xx 重试。
- 权限审批层加固：补全只读工具分级（`read_files` / `project_overview` / `diff_files` / `list_skills` / `read_skill` / `list_background`）；移动/复制的源路径纳入保护路径校验；保护路径在 `bypass` 模式下仍硬拦截；MCP 只读桥接工具（`__read_resource` / `__get_prompt`）归只读，其余 MCP 工具不自动放行；`kill_shell` 归执行类、`create_skill` 归写类。
- 修复模型正文偶发回不上屏：响应正文标签兜底扩充到 `fragment` / `text` / `reply` / `message` / `answer` / `output`；Markdown 逐段渲染单段失败时降级纯文本，不再让一段异常炸掉整轮回复。
- 修复 `git_status` 在跟踪分支解析失败时抛未兜底的 `ValueError`：分支名与上游解析分别容错，detached / 引用解析异常回退占位，工具异常转友好文本回灌。
- 浮层（右键菜单 / 审批 / 会话选择）点击面板外空白处即取消关闭，与按 Esc 等价；面板内部点击不再误触发关闭。
- 转录区支持复制：右键菜单「复制最后回复」经 OSC 52 把最后一条助手回复写入系统剪贴板，无回复时给出提示。
- 修复用户消息与模型回复紧密粘连：用户消息、助手回复写入前各补分隔空行。
- 修复输入框 ↑/↓ 历史翻页失效：方向键改由输入框部件内部拦截，不再依赖事件冒泡到应用层。
- 系统提示会话现场注入当前模型型号，模型自我介绍时能说清自己的型号。
- 全局指令加载：启动会话时读取 `~/.vyrin/VYRIN.md` 作为全局指令并入系统上下文，先于工作目录项目指令；文件缺失或读取失败不打断会话。
- 项目记忆：按工作目录 slug 分组存放到 `~/.vyrin/projects/<slug>/memory/`，启动会话把全部记忆条目并入系统上下文；配套 `write_memory` / `read_memory` / `list_memory` / `delete_memory` 工具，条目名仅允许字母数字、连字符、下划线，非法名与路径穿越拦截。

## [0.1.2] - 2026-12-12

- 配置项重构为 protocol / generation / session 嵌套分组，环境变量按层级用双下划线分隔（如 `VYRIN_CODE_PROTOCOL__BASE_URL`）。
- 双协议补齐原生采样参数：temperature、top_p、stop_sequences，Anthropic 另支持 top_k；流式响应提取 token 用量（OpenAI prompt/completion，Anthropic input/output）。
- `base_url` 改为填完整接口地址（含请求路径），客户端不再自动拼接 `/chat/completions` 或 `/v1/messages`，便于对接其他兼容端点。
- 新增 `ollama` provider，对接原生 `/api/chat`：ndjson 流式解析、工具调用聚合、用量取 `prompt_eval_count` / `eval_count`，采样参数映射到 `options`；本地 Ollama 与无鉴权局域网端点允许留空密钥。
- 启动自动载入工作目录下的 `AGENTS.md`、`AGENT.md`、`VYRIN.md` 项目指令文档，分段并入系统上下文；文档缺失或读取失败不打断会话。
- 新增分层上下文压缩管线：工具输出限额折叠（豁免工具保留完整结果）、旧结果微压缩、轻量裁剪、思考块数量裁剪；前几步后仍达阈值才调 LLM 生成结构化摘要。新增 `/compact` 斜杠命令，可带聚焦指令；客户端提取并透传 thinking 块。
- 新增工具调用权限层：五种审批模式（manual / accept_edits / plan / auto / bypass），放行与拒绝名单、写操作目录范围校验、保护路径 glob 拦截；`auto` 模式下未被硬规则拦截的动作交模型做风险分级，低风险放行、中风险转人工、高风险拒绝、模糊结论转人工，Shell 子进程默认永不自动放行。
- 终端标题三段式：启动时设为应用名，提交首条提示词后先填入提示词原文（截断 40 字），再由模型生成不超过 12 字的标题覆盖；标题只基于会话首条提示词生成一次，后续追加消息不再刷新窗口标题；跨平台经 OSC 序列设置，旧版 Windows 控制台用控制台 API 兜底；标题去引号与控制字符，生成请求失败保持原标题，不中断主对话。
- 上下文窗口支持档位标签：128K / 256K / 512K / 1M / 1.1M / 1.5M / 2M / 3M / 4M，按 1K=1024、1M=1024² 换算 token 数，也可直接填 token 数；上限 4M，非法档位与越界值在配置加载时拦截。
- 新增 `piyan` 协议提供商：SOAP 1.2 Envelope 报文，Header 携带 message_id/trace_id/channel/stream，Body 内 PiyanRequest 含 model、control 与 prompt_stack；内部消息映射 system/user/assistant/tool 角色，工具调用映射 tool_call；支持单次 XML 响应与 SSE PiyanChunk 分片流，soap:Fault / PiyanError 错误码映射到请求异常。
- 新增 Anthropic Messages API 协议支持：独立鉴权头、system 字段抽离、tool_use / tool_result 块转换与 SSE 流式解析；配置 `provider` 切换 openai / anthropic。
- 新增用户级 YAML 配置文件 `~/.vyrin/config.yml`，优先级为环境变量 `VYRIN_CODE_*` > 项目 `.env` > YAML > 默认值。
- 命令历史文件跟随配置目录，落在 `~/.vyrin/history.txt`。
- 加入 pyyaml 依赖解析 YAML 配置。
- 新增技能子系统：扫描用户级 `~/.vyrin/skills/` 与项目级 `.skills/`（可追加 `extra_dirs`），解析 `SKILL.md` frontmatter 列出清单；会话启动把可用技能并入系统提示，内置 `list_skills` / `read_skill` / `create_skill` 工具，支持按模板创建新技能骨架。
- 新增 MCP 接入：按配置握手 stdio 子进程与 Streamable HTTP 两类通道，JSON-RPC 完成 initialize 握手；发现 tools、resources、prompts 三类原语，工具以 `server__tool` 命名桥接注册，资源经 `server__read_resource` 按 URI 读取，提示模板经 `server__get_prompt` 按名称与参数获取，资源与提示清单并入系统提示；单个 server 失败不影响其余，退出时统一关闭连接。
- 上下文窗口与压缩阈值解耦：旧 `context_tokens` 拆为 `context_window`（模型标称窗口，裁剪历史的绝对上限）与 `compact_at_tokens`（显式压缩触发占用 token，留空按 `context_window × compact_threshold` 计算）；旧键 `context_tokens` 仍兼容映射到 `context_window`。
- 新增思考参数透传：`thinking_enabled` 开关、`thinking_effort`（low / medium / high / xhigh / max）、`thinking_budget`（仅 Anthropic）；OpenAI 兼容端点映射 `reasoning_effort`，Anthropic 映射 `thinking` 块与预算，Ollama 映射 `think` 布尔开关。
- 协议提供商 `piyan` 更名 `piyanxiang`（旧标识兼容映射），按 Piyanxiang Message V1.2 规范适配：control 补 `enable_thinking` / `reasoning_effort` / `channel_hint`，prompt_stack 支持独立 `thinking` 节点与 `search_call` / `resource_call` 调用节点，响应解析提取思考分片、搜索调用与资源调用；XML 业务标签 `PiyanRequest` / `PiyanResponse` / `PiyanChunk` / `PiyanError` 保持不变。
- 修复终端 Markdown 链接不可点击：Windows 下 rich 默认判定 legacy 终端跳过 OSC8 超链接序列，显式关闭 legacy_windows 后链接正常输出可点序列；裸 http(s) 地址自动补成 Markdown 链接，已有链接与代码块内地址保持原样，结尾标点不并入地址。
- 接入数学公式渲染：识别行内 `$...$` 与块级 `$$...$$`，经 pylatexenc 把 LaTeX 转成 Unicode 纯文本后斜体品红着色；公式定界符不再裸露，转换失败回退原文；围栏代码块整体保护，块内 `$` 不参与公式解析。
- 重构文件系统工具：写入改为同目录临时文件落盘后原子替换，保留原权限位；读取先做二进制识别（NUL 字节）拒绝二进制文件，头部返回大小与总行数，起始越界友好提示；编辑拦截空 `old_string`，返回替换处数与字节增减；目录列举移入线程池 scandir，目录优先排序，区分符号链接，汇总条目数、文件数与总大小；入参补空路径校验。
- Shell 工具接入后台任务与解释器选择：新增进程注册表，`run_shell` 支持 `background=true` 登记后台任务并返回 ID，`kill_shell` 按 ID 终止，`list_background` 查看状态与输出规模；解释器可选 `bash` / `pwsh` / `cmd`，留空按平台默认（非 Windows 用 bash，Windows 探测 pwsh 缺失回退 cmd）；命令经 argv 传递，前台保留超时与输出截断。
- 检索工具优化：遍历与读文件移入线程池，统一跳过依赖目录、二进制后缀与 gitignore 忽略项；单文件超 512KB 跳过；命中行截断展示并限制结果上限；正则非法与空模式明确报错。
- Git 状态工具增强：移入线程池，补充上游跟踪分支与最近 5 条提交，改动按已暂存/未暂存/未跟踪分组列出；非仓库、detached HEAD 与命令错误分别容错。
- 技能工具增强：列表附文件路径、正文行数与字节数；读取校验文件存在与空正文；创建校验名称、简介非空与来源枚举，重名与非法名由技能层拦截并返回创建路径。
- Piyanxiang 多通道传输层：按 `protocol.channel` 分发到 http2（请求-响应）、sse（单向分片流）、websocket（全双工帧）、grpc（一元与双向流）、webrtc（DataChannel）；WebSocket / gRPC / WebRTC 登记为可选 extras（websockets / grpcio / aiortc），通道库在模块内延迟导入，未安装时仅选用该通道才报错。
- Agent 循环补齐 `resource_call` / `search_call` 闭环：MCP 资源经 `server__read_resource` 桥接工具按 URI 取回内容并以 tool 消息回灌；搜索调用在本地未接搜索后端时回灌占位结果；assistant 消息携带两类调用节点，供下一轮报文回灌。
- 五个通道统一识别 `soap:Fault` / `PiyanError` 业务错误：HTTP 200 包裹的 Fault 不再被当成空成功响应静默结束，按错误码与描述抛成请求异常；非流式整包、SSE 事件帧、WebSocket/gRPC/WebRTC 帧入口均先判 Fault 再聚合。
- 应答文本接入 Markdown 解析渲染：基于 rich Markdown（markdown-it-py 解析 CommonMark），标题、代码块（ansi_dark 高亮）、有序/无序列表、引用、加粗、行内码与链接在终端着色；每轮拿到完整应答后统一渲染，流式缓冲在轮次间清空，避免跨轮文本混叠。
- 系统提示注入完整内置工具清单：Piyanxiang 协议不在请求报文里下发 tools 字段，启动时把注册表内全部工具的名称、用途与入参渲染成清单并入 system 消息，模型据此发起结构化工具调用，不再只在回复里复述命令；响应解析兼容 SSE 独立事件帧根标签 `PiyanToolCall` / `PiyanSearchCall` / `PiyanResource`，工具与资源调用节点改为递归查找，避免嵌套帧漏提取。
- 系统提示词全面重写：拆成角色定位、当前会话现场、核心职责、工作流程、工具约定、输出规范、文件改动规范、安全边界与协作原则等段落；现场信息注入公历日期、星期、本地时刻、农历干支生肖月日、当前/上一/下一节气及相距天数、操作系统、主机名、Python 运行时与工作目录。新增 `utils/calendar.py` 日历节气模块，优先用 `lunar-python` 天文历计算农历与节气，缺失或异常时回退内置二十四节气表兜底，不阻断会话启动。
- 扩充内置编码工具至 23 个：新增目录树 `file_tree`、代码统计 `code_stats`、建目录 `create_directory`、移动 `move_path`、复制 `copy_path`、删除 `delete_path`、Git 提交历史 `git_log`、分支列表 `git_branch`、HTTP 抓取 `http_fetch`、环境概览 `env_info`；按只读/写/执行归入权限分类，写操作目标纳入允许目录与保护路径校验，删除禁止作用于工作目录本身。
- 工具调用兜底与诊断：结构化 tool_call 缺失时，扫描回复围栏代码块内的 JSON 调用片段并映射为已注册工具（仅采纳注册表命中的工具名）；循环记录本轮工具调用数量与名称的调试日志；系统提示补充工具调用契约，明确禁止在正文复述命令即当作已执行。
- 兜底解析补上上游内联伪 XML 标签调用：模型把工具调用写进正文 `seed:tool_call` / `function` / `parameter` 标签片段时，提取工具名与键值参数映射为已注册工具，标签残片从正文整体剥离、不随自然语言渲染或写回历史；数值参数规整为整数或浮点数，注册表未命中的调用丢弃；与围栏 JSON 片段解析并存。
- 修复 Piyanxiang 报文被服务端判 `XML_PARSE_FAILED`：工具输出与历史文本夹带 XML 1.0 非法控制字符（ESC、响铃、垂直制表、NUL 等）时，CDATA 无法承载，序列化前统一剔除为空格；参数元素名做合法字符净化，工具入参 JSON 字符串正确解析回参数表；发送前增加本地 XML 良构校验，不合法报文提前落盘并报错，不发给服务端。
- 工具调用参数解析加固：兼容协议等价节点 `tool_use`（字段 id / name / input）与独立事件帧 `PiyanToolUse`；参数容器标签按 `tool_args` / `arguments` / `args` / `input` 等多种命名依次查找，无显式容器时回退整节点子元素；名称与 ID 标签兼容 `tool_name` / `name`、`tool_id` / `id`；叶子数值与布尔规整为对应类型。
- 流式入参分片累积：`tool_args_partial` 增量片段按序号缓存，末帧整体拼接解析为入参结构，不逐片解析；聚合层对分片调用去重并在收尾统一冲刷。
- Agent 循环兜底补参：结构化调用参数为空时，用正文内联标签解析出的同名参数补齐；结构化未覆盖的兜底调用再补入；内联解析同时兼容成对 `parameter` 标签、自闭合属性参数与块内直接子标签三种写法。
- 诊断落盘：非流式响应与 SSE 分片原始报文写入 `_tmp_piyan_response.xml` / `_tmp_piyan_sse.txt`，请求信封写入 `_tmp_envelope.xml`，便于对照真实节点结构定位解析缺口；临时文件已纳入 `.gitignore`。
- Piyanxiang 请求报文按协议 `control/tools` 节点下发工具定义：工具名、用途、入参方案（参数名/类型/必填/描述）以 `input_schema` XML 片段承载，各通道随信封透传；此前模型只凭 system 文字清单猜参数，容易发出空参数调用。
- Shell 命令规范化：剥掉命令开头重复的解释器前缀（`cmd /c`、`bash -c`、`pwsh -Command`），避免被二次包装成嵌套调用导致引号解析失败；后台登记与结果展示统一使用规范化后的命令。
- 工具调用名清洗与白名单过滤：模型把伪 XML 属性尾巴混进工具名（如 `list_directory" string="true`）时，只提取首个合法标识符；结构化与兜底调用统一清洗名字后，必须命中注册表才进入审批与执行，残缺或未注册调用直接丢弃并记日志。
- 修复历史工具调用参数回灌丢参：assistant 历史消息的工具入参直接由 `arguments` dict 序列化为 JSON 写入，不再复用格式不一致的 `raw_arguments`；此前参数被包进 `_raw` 转义 XML，模型在历史里看不到正确填参样例，容易反复发空参数调用。
- 必填参数前置校验：工具分发前按 schema 核对必填参数，缺失或空值直接回灌明确的缺参提示，不再撞到工具层 pydantic 校验报错；非必填参数（如目录路径）留空按默认值放行。
- 检索工具入参语义对齐：`glob_files` / `search_text` 的 `path` 参数标明是目录路径、不要传具体文件；目录不存在的报错补充"path 需为目录"提示。
- 上下文预算模型重构：可用历史 token 预算扣除输出预留（max_tokens）与安全余量后再乘安全系数，不再把整扇窗口都分给历史；压缩触发阈值基于可用历史预算计算，新增 `reserved_output_tokens` / `context_safety_margin` / `context_safety_factor` 可调项。
- 摘要跨轮累积：再次压缩时把上一轮摘要并入待摘要文本，早期结论、路径与约束不丢失；摘要按结构化分段输出（用户原始指令逐字保留、已完成结论、待办、约束偏好、工具要点）；重建时保留全部 system 消息与最近若干轮原文。
- 修复思考块裁剪失效：此前保留档位 ≥1 时不裁剪，现在只保留最近指定数量的思考块，更早的思考块移除。
- 压缩结果持久化回写会话历史：自动摘要后不再只作用于本轮请求，下一轮基于已压缩历史继续，避免每轮打回全量重新压缩。
- 旧工具结果微折叠保留首行要点与工具名；历史裁剪投影改用可用历史预算，而非整扇上下文窗口。

## [0.1.1] - 2026-12-12

- 随包打入 Apache-2.0 LICENSE 全文。
- 清理 README 与代码注释中的对标表述，保持客观技术陈述。

## [0.1.0] - 2026-12-12

- 首个发布版本。
- HTTPX 异步 SSE 流式客户端，解析 OpenAI 兼容 Chat Completions 协议，支持 tool_call 分片聚合与错误退避重试。
- Agent 主循环：文本回复、工具调用、结果回灌，可配最大轮数。
- 内置 8 个工具：读文件、写文件、精确替换、列目录、glob 找文件、正则全文检索、跑 Shell、查看 Git 状态。
- rich 终端渲染与 prompt_toolkit 命令历史，斜杠命令控制会话。
