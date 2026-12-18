# 当前架构与源码导航

运行范围见 [metadata.yaml](../metadata.yaml)，Python 3.11+。从报错切入用[故障定位索引](troubleshooting.md#故障定位索引)，修改接口先查[后端契约](api.md)。

## 请求与工具数据流

```mermaid
flowchart LR
  H[AstrBot runner] --> P[agy_acp Provider]
  P --> N[规范化消息与过滤 system]
  N --> S[Runtime 会话池]
  S <-->|ACP stdio| A[官方 agy acp]
  A --> M[MCP relay]
  M --> B[ToolBroker]
  B --> K[ToolTurn 交接与回填]
  K <-->|宿主审批与执行| H
```

[main.py](../main.py) 注入配置、注册指令与视图，初始化诊断并恢复 Provider，停用时关闭相应服务。[host_turn.py](../agy_provider/host_turn.py) 标准化宿主请求、校验模型与工具模式，通过 `PreparedHostTurn` 传递请求、计量器和入口截止时间，并管理取消包装。[provider.py](../agy_provider/provider.py) 取得入口后选择事件源，保留全部 `LLMResponse` 构造、交付及防重放保护。[process.py](../agy_provider/process.py) 发现、探测和启动官方 CLI，[transport.py](../agy_provider/transport.py) 管理 JSON-RPC、事件、权限和取消。

## 会话、历史与防重放

- [sessions.py](../agy_provider/sessions.py) 管理会话池、租约、CLI 启动、模型目录和回收。宿主入口按 Provider、宿主会话和 conversation 确定身份。工具轮交接后，入口按所有者令牌释放，并以事件唤醒等待者。活跃工具轮等待回填时，同会话新请求按 `queue_timeout` 等待。
- 普通 `session/new` 握手可更新模型目录。缓存有效期 300 秒，校验 CLI 身份和失效代次。并发查询共享一次探测，最后一名等待者离开后取消未完成的探测。探测只能使用空位，池满时可返回 `BUSY`。探测占用最后一个并发名额时，聊天优先，查询可收到 `BUSY`。新聊天在探测清理期间等待释放空位，遵守既有的排队上限和超时。聊天握手刷新目录后会直接唤醒等待中的查询。
- [turn_runner.py](../agy_provider/turn_runner.py) 用 `TurnExecutionState` 集中保存单轮执行状态，分阶段完成恢复校验（`validate_recovery_gate`）、EMPTY 去重（`check_empty_dedupe`）、提示词准备（`prepare_turn_prompt`）、终态提交（`finalize_turn_done`）和退出结算（`settle_turn_exit`）。`Runtime.stream()` 同步构造延迟 `TurnHooks` 工厂并直接返回 `run_stream_turn()` 原生异步生成器，保留 `athrow()`/`aclose()` 等价语义，并在关闭事件源与结算退出后释放租约。会话复用策略仍由 [session_policy.py](../agy_provider/session_policy.py) 提供：`compare_history()` 用 `host_expected` 核验宿主历史，`sent_window` 单独记录实际发送窗口。相同尾部不足以证明可复用。
- [messages.py](../agy_provider/messages.py) 将当前输入与有界历史分开。确认的 `_no_save` 临时文本和图片照常发送，只从预期回放排除。宿主序列化丢标记时，按原消息位置或原始附加块顺序精确核对内容，回放结果有歧义时保留原块。默认 `strict`，`structured` 只接受验证过的 `agy_context_parts`。模型、档位、稳定 system、工具指纹或历史变化均可能重建。历史图片统一以规范哈希参与会话复用。
- `plan_prompt()` 按最终文本块的 UTF-8 字节预留必需内容，计入斜杠命令转义、结构化临时块及分隔符。新 CLI 宣告动态命令后按需重新规划，发送前复核总量。超限时按整轮裁掉最早历史，必需内容超限则报 `INPUT_LIMIT`。
- [media.py](../agy_provider/media.py) 对有稳定身份的普通请求复用本会话已校验的图片指纹，本地图片还需匹配文件元数据。任一待延迟来源未命中时按原顺序完整校验。延迟引用仅在该请求中保存，重建时只加载保留下来且标注能放入预算的图片，并复核内容哈希。重建时，`keep_recent_image_turns`（默认 2，范围 0–8）限定最近的历史用户消息，包含纯文本消息，不计入宿主工具图片附注。可读取的本地或内嵌图片经完整校验后进入独立的历史图片数量、字节和总超时预算。历史 URL 只检查语法，其他未能加载的图片以哈希占位。重放先保留预算内最近的完整文本轮次，再用剩余预算附加图片及标注。当前用户轮图片及工具续轮附图仍须通过完整媒体校验。
- [context_usage.py](../agy_provider/context_usage.py) 用同一窗口的有效 `used/size` 判断疑似压缩，配置阈值命中后在本轮及工具回填完成后退休。上下文占用与计费 usage 各有独立来源。
- Provider 在可见正文、内置工具已记为使用、工具交接或工具结果续轮后失败时标记 `no_retry` 和 `no_fallback`。[host_compat.py](../agy_provider/host_compat.py) 包装受支持的 runner，阻止后续 fallback Provider 被调用。仅思考/进度且未交接、未执行工具的失败可保留宿主显式 fallback 资格。

### 无工具收尾与超时恢复

普通 MCP 续轮通过 `ToolTurn.accept()` 审计调用和结果，然后继续同一个 ACP prompt。隔离的两条无工具路径由 `chat_events()` 分派。

AstrBot 可在一条 `role=tool` 结果后附一条图片 `role=user` 消息。标注须匹配本次工具名及文本结果中同序的缓存路径，每张图片须为 data URL。兼容 AstrBot 的原图标签，以及符合宿主格式的 3×3 拼图、带尺寸和坐标换算的缩放预览后缀；任意附言或不匹配的工具名和路径仍会被拒绝。[messages.py](../agy_provider/messages.py) 对 4.30.0 的 `image_url.tool_result_index` 接受整数 `0`，兼容缺省或 `null`。完整交换计入会话基线，跨轮图片以哈希对齐。CLI 声明图片能力时，MCP 结果附带标注与已验证的 PNG/JPEG，否则仅附标注。文本和标注计入 `tool_result_bytes`，图片使用媒体预算，桥响应上限为 15 MiB。

| 触发 | 执行与边界 |
| --- | --- |
| 已交接工具超过 `tool_execution_timeout` | `ToolBroker.dispatch()` 置 `execution_timed_out` 并抛出 `TOOL_TIMEOUT`，由 `ToolTurn` 关闭 `Runtime.stream()` 以结束原 prompt。[turn_runner.py](../agy_provider/turn_runner.py) 在 `settle_turn_exit()` 记录有界调用 ID，仅在原 CLI 会话仍活、宿主 signal 未取消时保留有效期为 `idle_ttl`（最长 3600 秒）的 `TimedOutTool`。宿主实际返回闭合结果后，由 `validate_recovery_gate()` 匹配同会话、同一未取消 signal、存活的 CLI、模型/档位、稳定 system、`source_revision`、`transient_hash` 及包含原调用名称和参数的历史哈希；先用 `check_result()` 校验结果，再消耗恢复标记。 |
| 受支持 runner 到达 `max_steps` | `host_compat.max_steps_notice()` 根据当前 runner、signal、步数和拔掉的工具集识别收尾。属于同一运行的保留工具 prompt 会退休，由已闭合历史生成总结。若完成收尾后又收到一组闭合工具交换，仅在当前会话仍活、同一 signal、历史前缀及模型/档位/system 匹配、调用未登记为已处理时允许一次文本收尾。 |

两条路径都把已完成结果送入一次新无工具 prompt，禁用 MCP 和可选原生工具。较早的工具图片以哈希占位。近期普通用户图片按重放预算附加，合法尾部工具图片随该 prompt 发送并要求 CLI 声明图片能力。收尾或恢复失败仍受防重放保护，即使宿主已裁掉旧工具历史。超时路径通过校验后即消耗标记，生成失败也不可再次提交。已识别的超时回填失配、失效或重复报 `TOOL_TIMEOUT`，禁 retry/fallback。缺少超时证据的旧回填（如重载后）或不匹配的收尾回填报 `TOOL_STALE`。格式、预算错误保留对应错误码。两组回归见 [test_tool_pipeline.py](../tests/test_tool_pipeline.py) 和[宿主源码离线检查](testing.md#宿主源码离线检查)。

## MCP 的两层权限与两份 schema

- `ToolBroker.observe()` 接受直调 `mcp_astrbot_<wire_name>`，以及 `ServerName="astrbot"`、`ToolName` 命中宿主工具映射的 `call_mcp_tool`。包装调用只接受这两个字段和可选的 `Arguments`，其值可为对象或 `null`。同时提供的 `args` 和 `rawInput` 必须一致，后续携带的参数和调用形式也须与已观察记录一致。
- `AcpClient._permission_option()` 先验证传输与当前活跃会话门禁，再委托 `ToolBroker.authorize_permission()` 核验工具账本、状态、参数和读取预算，最后仅选择唯一有效的 `allow_once` 并在回包前通过 `ToolBroker.record_permission_grant()` 登记。终态关闭授权窗口，同轮移除的工具失去授权资格。`ToolBroker.dispatch()` 再校验会话、当前工具清单、预算和原始 schema。CLI 若将 `Arguments: null` 转成 `tools/call` 的 `arguments: null`，此时按空对象校验，必填参数仍受原始 schema 约束。`ToolTurn` 交宿主审批执行并审计回填。
- `eager_mcp_tools` 仅在 `tools/list` 的命中项上附加 `_meta["antigravity/alwaysLoad"]=true`。工具定义、快照指纹和审批按原契约处理，返回的清单以当前快照为准。配置写法见[工具策略](api.md#工具策略)，真实 CLI 行为见[实测记录](testing.md#v0130-宿主工具与额度回归)。
- [tool_schema.py](../agy_provider/tool_schema.py) 承载 JSON 与 JSON Schema 校验及 Gemini `array.items` 适配，[tool_snapshot.py](../agy_provider/tool_snapshot.py) 承载 `ToolSnapshot` 目录快照与结果文本字节预算；[tools.py](../agy_provider/tools.py) 聚焦 `PendingCall` 与 `ToolBroker` 并发调度，并保留兼容重导出。`ToolSnapshot.to_host_schema` 与 `tools[].inputSchema` 分开复制，两份皆参与指纹。模型 wire 可为缺失或元组化的 array `items` 补 string（含组合、条件和联合分支）；桥执行使用原始 schema，保留原本合法数组与约束，显式 string 仍约束元素。`pattern` 与 `patternProperties` 由 [schema_regex.py](../agy_provider/schema_regex.py) 编译为受编译与步数预算保护的无回溯 ECMA-262 NFA/懒加载 DFA，超长或高风险特性（反向引用、后行断言、非行首锚定前瞻、超预算量词）在预检拒绝；`format` 由 [schema_formats.py](../agy_provider/schema_formats.py) 按方言区分语义（Draft-04/06/07 或开启 `format-assertion` 时校验已知标准格式，Draft 2019-09/2020-12 默认及未声明方言作标注放行，未知格式始终放行）。未支持结构（如 `$ref`）跳过该工具，`ToolSnapshot.skipped` 与公开报告保持脱敏，仅本地日志输出受控的工具名与结构原因。
- [builtin_tools.py](../agy_provider/builtin_tools.py) 的 `BUILTIN_SPECS` 是原生工具注册表。`provider.py`、`sessions.py` 和 `process.py` 让纯聊天与受控原生工具统一使用默认 agent + `workspace/AGENTS.md`（避免 `--agent` 自定义智能体在 CLI ≥ 1.5.17 下触发 4 倍额度消耗）；`chat` 或 `tool_choice=none` 不挂载工具桥（`mcpServers: []`，无 relay 子进程），由无工具护栏、严格权限拒绝与 `tool_broker is None` 的即时中止保护（未登记内置工具同样标记 `no_retry` / `no_fallback`）。因默认 agent 会向模型声明原生工具，对 `search_web` 等免事前审批的内置工具同样受限于护栏与事后中止（发现时联网请求可能已发出），不再具备旧版 `tools: []` 声明级隔离。具体版本、许可与共享预算只在[工具策略](api.md#工具策略)维护。
- CLI 落盘的 MCP 图片仍受原生文件读取策略限制。MCP 返图不授予内置 `read_file` 权限，也不触发落盘目录扫描。

## system 过滤与 429 的证据边界

[system_prompt.py](../agy_provider/system_prompt.py) 在请求规范化后处理稳定 system。先锚定完整 Safe Mode 规则列表，定点等义改写已知第 4 条（#19）；再移除已知本地能力的完整块或精确独占行（#14）。未知结构中的已知精确声明行仍适用第二步。保留其余人格、历史及可信 transient。4.30 的文案识别范围见[兼容登记](compatibility.md)。

[notices.py](../agy_provider/notices.py) 有界识别 CLI 告警。[FailureGuard](../agy_provider/failure_guard.py) 对 `QUOTA`、`RATE_LIMIT`、`REGION`、`POLICY` 按 `(provider_id, model)` 冷却。新请求在入口和取得租约后检查。明确验证要求（`AUTH`）和 `POLICY` 同时禁止重试与 fallback，`AUTH` 不冷却。`REGION` 禁止重试，保留原 fallback 边界。`EMPTY` 优先按 `(provider_id, "req", logical_request_id)` 去重，否则按 `(provider_id, "sess", session_key, request_fingerprint)`，缺少有效键则不去重。`content_429_candidate` 仅记录脱敏哈希、大小、输出标记与 attempt，可出现在已有输出的轮次，无法归因到上游内容过滤或账号额度。见 [429 排障](troubleshooting.md#rate_limit--quota-与-14)。

## 用量、认证与 WebUI

- [onboarding.py](../agy_provider/onboarding.py) 启动时读取插件目录下的 `risk-ack.json`。管理员在 WebUI 主动确认后，同目录临时文件通过原子替换保存版本与 UTC 时间。此状态只控制设置页创建、启用入口，不进入聊天路径。
- [telemetry.py](../agy_provider/telemetry.py) 在 `summarize()` 从现有 24 小时历史计算 `traffic`。[host_registry.py](../agy_provider/host_registry.py) 通过 `monitor_summary()` 和 `pool_stats()` 投影每实例汇总与实时并发，不新增存储或后台采集。会话运行时和插件入口分别传入用量日志与存储降级警告回调。

- [auth.py](../agy_provider/auth.py) 只核验认证源元数据并链接单文件。源缺失可尝试原生认证，已有不安全文件报 `AUTH_BRIDGE`。[login.py](../agy_provider/login.py) 按发起者返回临时授权信息，将单行 code 交给官方 CLI。登录退出成功后仍需 [probe.py](../agy_provider/probe.py) 验证握手、会话与目录。
- [onboarding.py](../agy_provider/onboarding.py) 管理检测、缓存和宿主模型保存，[routing.py](../agy_provider/routing.py) 读取及修复路由。端点见[模型管理](api.md#模型管理与路由)。
- [host_registry.py](../agy_provider/host_registry.py) 统一持有共享配置、`WeakSet` 实例注册表及同步监控投影（`instance_monitor_snapshots`、`instance_turn_history_snapshots`、`session_admin_instance`）；仅在快照函数内部按需导入 `telemetry`，使 `host_registry`、`host_compat` 与 `routing` 脱离循环懒导入且可在无 AstrBot 宿主环境独立导入。[provider.py](../agy_provider/provider.py) 通过动态 `__getattr__` 保持 `_settings` 同步并共享同一 `_instances` 对象。

### 核心模块分层与依赖边界

代码依赖保持单向且顶层静态无环（跳过 `if TYPE_CHECKING:` 类型守卫），由 [test_architecture_boundaries.py](../tests/test_architecture_boundaries.py)、[test_state_ownership.py](../tests/test_state_ownership.py) 与 [test_turn_boundaries.py](../tests/test_turn_boundaries.py) 锁定：

| 层级 | 包含模块 | 依赖约束与状态所有权 |
| --- | --- | --- |
| 纯逻辑叶模块 | `tool_schema`、`tool_snapshot`、`session_policy`、`messages`、`schema_formats`、`schema_regex`、`errors`、`notices`、`telemetry`、`config`、`builtin_tools`、`context_usage` | 零 `astrbot` 与运行时依赖；负责 Schema 校验、目录快照、历史复用决策、报文规范化、通知分类和诊断汇总。 |
| 核心运行时层 | `tools`、`transport`、`tool_turn`、`turn_runner`、`sessions` | 不反向依赖宿主适配或 WebUI 模块，`astrbot` 仅限 `logger`；权限与观察账本归 `ToolBroker`，单轮状态与清理归 `turn_runner`，会话池与启动管理归 `sessions`。 |
| 宿主适配与管理层 | `host_registry`、`host_turn`、`provider`、`host_compat`、`onboarding`、`monitoring`、`session_admin`、`routing`、`main` | 不再对 `provider` 做循环懒导入；宿主输入标准化归 `host_turn`，`LLMResponse` 构造与宿主防重放守卫收敛于 `provider`。 |
- [telemetry.py](../agy_provider/telemetry.py) 区分 `reported`（取得 usage）、`not_sent`（未发模型 prompt，可记零）、`unavailable`（已发出，缺失量保持 `null`）。[monitoring.py](../agy_provider/monitoring.py) 只读本地快照，[quota.py](../agy_provider/quota.py) 是独立的官方 CLI 额度查询服务：CLI ≥ 1.5.22 使用官方子命令 `agy usage --json`，CLI 1.5.17～1.5.21 保留兼容旧版 `-p "/usage"`，统一投影结构并支持 60s 缓存、singleflight 并发合并、指数退避冷却与重置边界复核。

### CLI 子进程环境隔离

每次启动由 [process.py](../agy_provider/process.py) 的 `build_child_env(settings, purpose=...)` 先确定白名单，再读取允许的宿主值。`probe` 用于版本与帮助探测，保留运行路径、用户/配置及临时目录、本地化、代理和 CA 等变量。`login`、`session` 与 `quota` 由 [login.py](../agy_provider/login.py)、[transport.py](../agy_provider/transport.py) 与 [quota.py](../agy_provider/quota.py) 使用，额外允许对应平台的认证会话信息。Windows 的系统和用户配置目录属于各用途的基础环境。`spawn()` 未收到显式环境时与 `taskkill` 降级路径均使用基础白名单。

`proxy_mode=inherit` 只沿用白名单内的宿主代理键。`custom` 仅向 CLI 子进程注入 `proxy_url`，并设置回环例外 `localhost,127.0.0.1,::1`。`direct` 省去代理服务器变量并保留已有的 `NO_PROXY` 例外。POSIX 精确匹配键名，保留允许的代理键大小写变体，Windows 统一为大写键。认证代理 URL 可含凭据，禁止记录或打印。见[安全卫生](security-hygiene.md#cli-子进程环境隔离)。

CLI 发现时，版本与帮助各自的 stdout/stderr 读取上限为每流 64 KiB。版本输出去除首尾空白后取首行的前 120 个字符，经版本语法匹配后才缓存为版本，无法识别时记 `unknown`。

### 设置页前端模块

[views/setup/](../views/setup/) 直接分发原生 HTML/CSS/JS，无需构建工具。[index.html](../views/setup/index.html) 以 `type="module"` 加载 [app.js](../views/setup/app.js)，由 `mountSetupPage()` 装配模块、协调切页、轮询与页面生命周期。[modules/](../views/setup/modules/) 中的 `state.js`、`dom.js`、`theme.js`、`api.js`、`clipboard.js` 和 `formatters.js` 提供共享状态、DOM、主题、bridge 请求、复制和格式化。功能模块为 `risk-notice.js`、`providers.js`、`tool-preview.js`、`tool-policy.js`、`environment.js`、`quota.js`、`monitor.js`、`sessions.js`、`turn-history.js`、`daily-usage.js` 和 `diagnostics.js`。`tool-preview.js` 根据已加载的实例配置展示能力，切换实例不会提交更改。`tool-policy.js` 负责全局策略草稿和保存。语法与交互检查见[定向回归](testing.md#定向回归)。

设置页通过 `AstrBotPluginView` 调用相对接口，不访问父页面 DOM 或 Dashboard token，本地存储仅用于非敏感界面偏好（主题、语言及支持新版官方额度查询时的自动刷新开关与间隔）。默认页为运行监控，其余为模型管理、环境与认证、工具权限。受限 iframe 的复制降级见[排障](troubleshooting.md#工具图片与监控)。

### 单会话受控退役

当前会话诊断由 [modules/sessions.js](../views/setup/modules/sessions.js) 按需读取，[monitoring.py](../agy_provider/monitoring.py) 提供只读入口，[session_admin.py](../agy_provider/session_admin.py) 生成脱敏投影、签发和验证句柄，并处理 [onboarding.py](../agy_provider/onboarding.py) 分派的重建请求。[sessions.py](../agy_provider/sessions.py) 管理代次、退役槽和清理任务，[telemetry.py](../agy_provider/telemetry.py) 生成本代最近一轮结算投影。

每个 runtime 独立生成 32 字节管理密钥。稳定会话创建及原地重开之初生成随机 128 位代次，只在内存保存本代最近结算的安全投影。管理句柄以 HMAC 绑定用途、插件加载、实例 ID、代次和单调时钟的 60 秒截止值。匿名聊天与目录探测租约在整个退役期间均保持临时标记。面板收起、离开监控页、隐藏或插件重载即丢弃句柄。历史库、失败摘要和复制报告各自沿用原有投影。[接口契约](api.md#当前会话与受控重建)

写请求取得池锁后复核服务、唯一启用配置、当前实例和会话代次。在同一临界区内检查租约、工具轮、入口、退役、预留以及回填和收尾保护，然后同步调用 `_retire(key, session, "manual_rebuild")`。runtime 持有清理任务，HTTP 请求在锁外以 `asyncio.shield()` 等待，取消请求不会取消清理。退役槽在成功清理前继续计入容量，同 key 新请求按原排队期限等待，其他现有会话仍可获租约。清理失败由 sweeper 或 shutdown 汇合重试。下一次正常消息按宿主历史冷启动，在退役原因的保留期内记录 `manual_rebuild`。管理操作只回收目标 ACP 资源，宿主聊天历史、配置、工具账本和防重放守卫沿用原状态。

### 监控明细存储

| 数据 | 存储与故障行为 |
| --- | --- |
| [每日用量](../agy_provider/daily_usage.py) | `daily-usage-v1.sqlite3` 按结算时宿主本地日历和模型汇总，每次入账清理早于 365 日窗口的行。只存聚合数值；不可用时每日接口返回 `STORAGE_UNAVAILABLE`，生成继续。 |
| [逐轮明细](../agy_provider/turn_history.py) | `turn-history-v1.sqlite3` 独立版本化。UTC 时间窗口为 24 小时，读取排除过期和未来记录。每实例 100 轮、全库 2,000 轮、主库 8 MiB 上限，另有 SQLite 临时回滚日志。锁、权限、库损坏或不支持的 schema 导致内存降级；重载重试，保留原文件。 |
| [失败诊断](../agy_provider/failure_events.py) | `failure-events-v1.json` 独立保存 7 天、最多 128 条、64 KiB 的脱敏事件。明细恢复不重记失败事件或每日用量。 |

逐轮明细白名单包括匿名实例/样本键、UTC 时间、模型/模式、状态/错误码、耗时、已知 Token、复用/缓存和重建原因等脱敏字段。聊天、提示词、图片、工具参数/结果、凭据、原始会话标识、上下文状态不得落盘。宿主配置中随机 `agy_history_id` 和实例 ID 导出持久匿名键。原位编辑保留身份，旧样本保留原模型；删除重建分配新键，未补标或身份不唯一时仅内存记录。

结算时写入短事务，同一实例和样本键去重。恢复只填入 tracker 窗口并换算单调时间，不走结算流程。ACP 进程、会话池、工具账本/授权及当前上下文从新运行时建立。没有落盘的旧轮次无法回填。`agy.turn` 详细日志受 `cost_log_enabled` 独立控制，默认关闭。

## 关键配置

完整默认值和范围见 [_conf_schema.json](../_conf_schema.json)、[Settings.from_dict()](../agy_provider/config.py)。

- `command` 留空自动发现，显式值为原生可执行绝对路径。代理和证书变量按[子进程白名单](#cli-子进程环境隔离)传递。隔离 `--gemini-dir`、`--app-data-dir` 和工作目录。POSIX 使用进程组，Windows 用 Job Object 并保留 `taskkill /T` 降级。进程启动与 Job Object 绑定并非原子操作，宿主被强杀后仍可能残留子进程。
- `enable_tools`、`enable_images` 默认关闭。工具模式 `inherit/chat/tools` 受总闸控制；MCP 需实际 ToolSet、宿主会话身份及取消信号，图片需宿主 `image` 模态及 CLI 能力。当前图片遵守 [media.py](../agy_provider/media.py) 的格式/CRC、根目录、SSRF、大小和像素预算。远程图片的每次跳转都重新校验目标，HTTPS 链接不得降级为 HTTP。
- `agy_thought_level` 调用覆盖优先于实例设置。普通模型的 `default` 继承全局，后缀变体的 `default` 使用变体自带档位。CLI 宣告基础模型后，[models.py](../agy_provider/models.py) 先提交基础模型，再按切换后的 `thought_level` 选项验证档位。仅有旧版模型目录时按原 ID 选择。旧实例保留配置，运行时以请求值核对复用，以 CLI 回执确认协商模型。
- `agy_customizations_mode=minimal` 在支持该参数的默认 agent（覆盖纯聊天、工具会话与 `probe` 自检）上附加 `--include-default-customizations=false`，不支持时自检与会话均报 `UNSUPPORTED`，真实 A/B 另验。

## 故障定位索引

见[症状 → 源码 → 测试 → 排障](troubleshooting.md#故障定位索引)。
