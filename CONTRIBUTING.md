# 贡献指南

## 环境准备

- Python 3.10 或更高版本
- [uv](https://docs.astral.sh/uv/) 管理依赖

克隆仓库后在根目录执行：

```powershell
uv sync
```

uv 会创建 `.venv`，按 `pyproject.toml` 解析依赖并锁定到 `uv.lock`，当前项目以可编辑模式装入。

## 本地运行

不带子命令直接启动即进入 REPL；也可用 `repl` 子命令或模块方式：

```powershell
uv run vyrin-code
# 或
uv run vyrin-code repl
# 或
uv run python -m vyrin_code
```

## 代码约定

- 包内模块之间使用相对导入，导入目录名保持 `vyrin_code`。
- HTTP 请求一律走 HTTPX 异步客户端，不使用 urllib。
- 每个对外函数和类补一行职责说明，参数与返回值保持类型标注。
- 接口密钥只从环境变量、项目 `.env` 或 `~/.vyrin/config.yml` 读取，不写入日志、会话历史或提交到仓库。
- 工具入参用 pydantic 模型校验，工具异常回灌给模型，不让异常直接中断会话。

## 提交前自查

```powershell
python -m compileall -q vyrin_code
uv build
```

确认编译通过、wheel 正常打出，再准备提交。

## 提交流程

1. Fork 仓库，从主干拉出特性分支。
2. 在分支上完成改动，保持提交信息说明清楚做了什么。
3. 跑通上面的自查命令。
4. 发起 Pull Request，说明改动目的、影响范围和手动验证结果。

## 新增工具

在 `tools/` 下实现 `BaseTool` 子类并在 `tools/__init__.py` 的 `build_registry` 中登记，步骤参照 README 的「扩展新工具」一节。

## 发布说明

发布到 PyPI 属于维护者操作，贡献者不要自行执行 `uv publish`。版本号在 `pyproject.toml` 中统一维护。
