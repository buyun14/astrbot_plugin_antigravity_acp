# Agent 工作入口

官方 `agy acp` 通过 stdio 接入 AstrBot `agy_acp` Provider。宿主范围为 `>=4.29.4,<4.31`，Python 3.11+。以 [metadata.yaml](metadata.yaml) 和任务基线源码确定当前版本与契约。

当前文档基线为 v0.15.4，见[版本变更](CHANGELOG.md#01542026-12-17)。作为历史验收，v0.15.0 的候选代码在 AstrBot 4.30.0 Linux 容器内使用官方 CLI 1.5.29 验证了图片追问、会话重建和模型目录调度。详情见[长对话与会话诊断验收](docs/testing.md#v0150-长对话与会话诊断验收)。早期工具交接与跨平台证据见[宿主工具与额度回归](docs/testing.md#v0130-宿主工具与额度回归)和[兼容登记](docs/compatibility.md)。

## 必须保持的边界

- 只走官方 CLI，禁止反代、客户端伪造、号池和破限。保持每会话的 CLI 配置、数据和工作目录隔离。认证由官方 CLI 管理，文件桥只核验元数据和建立单文件链接。禁止读取、复制、记录 OAuth 内容，或在日志、报告、聊天中暴露授权材料、代理凭据、原始提示词或敏感工具数据。
- CLI 安装和更新由用户按 Google 官方文档操作。设置页提供文档链接，禁止内置下载并直接执行的安装命令。
- CLI 子进程按 `probe`、`login`、`session`、`quota` 的用途只放行所需的运行路径、用户/配置及临时目录、本地化、代理与 CA 等环境变量，禁止回退到全量继承 `os.environ`。认证代理 URL 可含凭据，禁止记录或打印。Windows 保留系统与用户配置目录，键名匹配忽略大小写，传入时统一大写。登录、会话和额度查询另保留 macOS 的 `__CF_USER_TEXT_ENCODING` 或 Linux 的桌面认证定位变量（XDG runtime 目录、D-Bus 地址与图形会话定位），版本与帮助探测不显式传入这些变量。清单以 [process.py](agy_provider/process.py) 的 `build_child_env()` 为准。
- 内置工具默认拒绝，仅开放[登记的受限能力](docs/api.md#工具策略)，遵守 Linux 验证版本及私有工作区顶层文本读取约束、实验性搜索的事后中止和共享预算。ACP 仅对当前活跃 prompt 中匹配的调用选择唯一有效的 `allow_once`，不得授予 `allow_always`。跨会话、过期、终态后、重复和未知工具请求继续拒绝。终端、写入、浏览器保持拒绝。MCP 仍经宿主审批，执行校验原始 schema，模型适配不得收窄它。
- 宿主 MCP 同时支持直调 `mcp_astrbot_<wire_name>` 和懒加载 `call_mcp_tool`。两种调用都须核对当前工具清单、已观察的调用和参数。同轮收窄后拒绝已移除的工具。CLI 转发的空参数只在 MCP 执行入口按空对象校验。`eager_mcp_tools` 仅影响工具声明的提前加载标记。见[MCP 权限与 schema](docs/architecture.md#mcp-的两层权限与两份-schema)。
- 已输出正文、内置工具已记为使用、交接工具或进入工具结果续轮后失败，必须保留 `no_retry` 和 `no_fallback`。仅思考/进度、未交接且未执行工具的失败才可保留显式 fallback 资格，不得仅凭无正文推断无副作用。校验通过后把已完成的结果用于[一次无工具生成](docs/architecture.md#无工具收尾与超时恢复)，允许总结，禁止重复执行工具或自动重放原请求。
- 只定点处理已知失实宿主能力声明与 Safe Mode 规则。保留其余人格和历史，禁止通用净化重试。监控只暴露脱敏统计，只读接口不触发生成。监控与验收中缺失 usage、退出码及未观测计数均填未知，不得填成 0 或成功。
- 插件运行日志统一使用 `from astrbot.api import logger`。独立预检与 MCP relay 须能在 AstrBot 宿主外启动。改动日志或入口导入时，运行[日志与分发定向检查](docs/testing.md#定向回归)。
- 保持[三层单向架构边界](docs/architecture.md#核心模块分层与依赖边界)：纯逻辑叶模块（`tool_schema`、`tool_snapshot`、`session_policy`、`messages`、`schema_formats`、`schema_regex`、`errors`、`notices`、`telemetry`、`config`、`builtin_tools`、`context_usage`）零 `astrbot` 与运行时依赖；核心运行时层（`tools`、`transport`、`tool_turn`、`turn_runner`、`sessions`）不反向依赖宿主适配或 WebUI 模块（`astrbot` 依赖仅限 `logger`）；工具权限与观察账本归 `ToolBroker`，共享实例注册表与同步监控投影归 `host_registry.py`，`LLMResponse` 构造与宿主防重放守卫收敛于 `provider.py`。修改模块导入或权限状态归属后运行[架构边界定向检查](docs/testing.md#定向回归)。
- 修改宿主兼容层须核对声明版本的真实 runner 行为，不能只依赖异常属性。

## 开发与交付

- 开工前确认基线和 `git status --short --branch`，保护已有改动。任务只改相关模块，文档专项仅改文档。若安排多 Agent 并行，使用独立分支或 worktree，并明确文件归属、接口依赖和集成顺序。
- 使用[测试与交付规范](docs/testing.md)，分别记录离线、CI、真实 CLI、宿主和生产证据。维护者补做实机后同步验收摘要。文档专项做一致性与链接检查即可。

## 发版

- 维护者确认验收后，同步 `metadata.yaml`、`agy_provider/_version.py` 和 `CHANGELOG.md` 的版本，提交并推送到 `main`。等目标提交的 CI 全绿，再给该提交打 `vX.Y.Z` tag 并单独推送。
- [发布工作流](.github/workflows/release.yml) 在 tag 上复用完整测试矩阵，校验版本与变更记录，打包并发布 GitHub Release。`vX.Y.Z-beta.1`、`vX.Y.Z-rc.1` 等作为预发布，只有正式版设为 Latest。
- 禁止覆盖已有 Release，禁止删除、移动、重打或强推历史 tag。操作步骤、失败处理和市场兼容性见[发版流程](docs/release.md)。

## 按任务阅读

| 要做什么 | 首读 |
| --- | --- |
| 安装、配置、用户操作 | [README](README.md) |
| 会话、工具桥、认证、存储 | [架构](docs/architecture.md) |
| 模块分层、依赖方向与状态所有权 | [架构边界](docs/architecture.md#核心模块分层与依赖边界) |
| 模型管理、工具权限、额度、用量 API | [接口](docs/api.md) |
| WebUI 入口与前端模块 | [设置页前端模块](docs/architecture.md#设置页前端模块) |
| 单会话诊断与受控重建 | [管理接口](docs/api.md#当前会话与受控重建)、[退役机制](docs/architecture.md#单会话受控退役) |
| 从症状或错误码定位源码、测试和操作 | [排障索引](docs/troubleshooting.md#故障定位索引) |
| 找测试命令或验收口径 | [测试与交付](docs/testing.md) |
| 调整宿主兼容补丁 | [兼容登记](docs/compatibility.md) |
| 查关闭项、验收证据或旧方案 | [计划状态](docs/plan-status.md) |
