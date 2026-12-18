# Agent 排障 SOP

先记录部署 SHA、插件/宿主/Python/CLI 版本、服务用户和容器内路径。管理员可执行 `/agy doctor`，保留脱敏 `stage`、`error_code`、CLI `exit_code`、是否已发 prompt、可见输出、工具交接/结果与 fallback 次数。未知字段保留未知。沿发现/启动 → 认证 → 握手/目录 → 保存 → 生成 → 工具审批/执行/回填定位阶段。输出或工具副作用之后停止自动重试，详细边界见[架构](architecture.md#会话历史与防重放)。

不以重登、重装、清空目录或放开内置能力作为通用修复。

## 故障定位索引

源码与测试列给出首读入口，命令见[定向回归](testing.md#定向回归)。

| 症状 / 错误码 | 源码 | 测试 | 排障 |
| --- | --- | --- | --- |
| 找不到或启动失败 `NOT_INSTALLED` / `COMMAND_NOT_FOUND` / `PERMISSION` / `LAUNCH` / `STARTUP_EXIT` / `CLI_WRAPPER` | [process.py](../agy_provider/process.py)、[paths.py](../agy_provider/paths.py)、[windows_job.py](../agy_provider/windows_job.py) | [启动与清理](../tests/test_process_hardening.py)、[路径](../tests/test_paths.py)、[启动诊断](../tests/test_diagnostics.py)、[ACP 握手与包装脚本](../tests/test_acp.py)、[子进程环境](../tests/test_child_env.py) | [同用户检测](#无生成检测与实际服务对照)、[环境变量缺失](#cli-因缺少环境变量失败) |
| `AUTH` / `AUTH_BRIDGE`、登录后仍无模型 | [auth.py](../agy_provider/auth.py)、[login.py](../agy_provider/login.py)、[probe.py](../agy_provider/probe.py) | [认证](../tests/test_auth_config.py)、[登录](../tests/test_login.py)、[自检](../tests/test_diagnostics.py) | [启动与登录](#启动登录与模型设置) |
| `POLICY`、账号停用或条款违规 | [notices.py](../agy_provider/notices.py)、[errors.py](../agy_provider/errors.py) | [终端通知](../tests/test_notices.py)、[冷却短路](../tests/test_failure_guard.py) | 停止自动化和重试，到官方客户端核对账号状态与[条款](https://antigravity.google/terms)，按官方指引申诉。 |
| `AUTH` 且提示 `Verification Required` | [notices.py](../agy_provider/notices.py) | [防重放](../tests/test_host_replay.py) | 停止重试，在官方客户端完成验证。此类请求禁止宿主 fallback，验证后无需等待生成冷却。 |
| `REGION`、`FAILED_PRECONDITION` 提示地区不受支持（#104） | [notices.py](../agy_provider/notices.py)、[errors.py](../agy_provider/errors.py) | [终端通知](../tests/test_notices.py)、[失败与 fallback](../tests/test_failure_guard.py) | 核对 AstrBot 运行环境的网络出口地区或代理节点地区是否在上游 API 的服务范围内。 |
| `MODEL` / `NO_MODELS`、默认路由异常、漂移、`REFERENCE_BLOCKED`、保存部分成功 | [onboarding.py](../agy_provider/onboarding.py)、[routing.py](../agy_provider/routing.py)、[main.py](../main.py) | [路由](../tests/test_routing.py)、[设置](../tests/test_onboarding.py)、[初始化](../tests/test_main_init.py)、[DOM](../tests/setup.test.mjs) | [模型设置](#启动登录与模型设置) |
| `RATE_LIMIT` / `QUOTA`、重试告警出现在正文、#14/#19 | [notices.py](../agy_provider/notices.py)、[errors.py](../agy_provider/errors.py)、[failure_guard.py](../agy_provider/failure_guard.py)、[system_prompt.py](../agy_provider/system_prompt.py) | [告警](../tests/test_notices.py)、[候选](../tests/test_content_429.py)、[宿主能力声明](../tests/test_system_prompt.py)、[Safe Mode](../tests/test_safe_mode_rule.py)、[冷却](../tests/test_failure_guard.py) | [429](#rate_limit--quota-与-14) |
| `EMPTY` / `TOOL_PERMISSION`、合法 MCP 被取消 | [transport.py](../agy_provider/transport.py) `_permission_option`、[tools.py](../agy_provider/tools.py) `ToolBroker.authorize_permission`、[tool_turn.py](../agy_provider/tool_turn.py) | [一次性权限](../tests/test_mcp_permissions.py)、[拒绝归因](../tests/test_permission_attribution.py)、[工具链](../tests/test_tool_pipeline.py) | [权限及空回复](#empty权限拒绝与-12) |
| `TOOL_ARGUMENTS` / `TOOL_SCHEMA`，工具被跳过或参数被拒 | [tool_schema.py](../agy_provider/tool_schema.py)、[tool_snapshot.py](../agy_provider/tool_snapshot.py) `ToolSnapshot`、[tools.py](../agy_provider/tools.py) `ToolBroker.dispatch`、[schema_regex.py](../agy_provider/schema_regex.py)、[schema_formats.py](../agy_provider/schema_formats.py) | [schema](../tests/test_tool_schemas.py)、[#77](../tests/test_issue77_schema_compat.py) | [原始契约](#tool_arguments-与-13) |
| private_companion 日历返回 `growth_source_unavailable`（#110） | [host_turn.py](../agy_provider/host_turn.py)、[tool_turn.py](../agy_provider/tool_turn.py) | [本轮材料与工具回填](../tests/test_tool_pipeline.py) | [本轮证据句柄](#turn-evidence) |
| `TOOLS_DISABLED` / `TOOL_CHOICE`、原生读取不可用或实验搜索被中止 | [builtin_tools.py](../agy_provider/builtin_tools.py)、[host_turn.py](../agy_provider/host_turn.py) `resolve_tools_mode` / `format_builtin_denied_notice`、[provider.py](../agy_provider/provider.py)、[sessions.py](../agy_provider/sessions.py) | [策略](../tests/test_issue38_permissions.py)、[只读/无 MCP](../tests/test_issue41_readonly_builtins.py)、[DOM](../tests/setup.test.mjs) | [工具检查](#工具图片与监控) |
| `TOOL_TIMEOUT` / `TOOL_STALE`，长工具返回后无关回复或尝试 fallback | [tools.py](../agy_provider/tools.py)、[turn_runner.py](../agy_provider/turn_runner.py) `TimedOutTool` / `validate_recovery_gate` / `settle_turn_exit`、[tool_turn.py](../agy_provider/tool_turn.py) `chat_events` | [迟到结果/收尾](../tests/test_tool_pipeline.py)、[防重放](../tests/test_host_replay.py) | [超时回填](#宿主工具执行超时后的回填) |
| `TOOL_CONTEXT` / `TOOL_HISTORY`、工具图片续轮、步数用尽或交接后发生重放 | [host_compat.py](../agy_provider/host_compat.py) `max_steps_notice`、[host_turn.py](../agy_provider/host_turn.py) `prepare_host_turn`、[provider.py](../agy_provider/provider.py)、[messages.py](../agy_provider/messages.py) `tool_continuation_tail`、[tool_turn.py](../agy_provider/tool_turn.py) | [图片回填与收尾](../tests/test_tool_pipeline.py)、[runner fallback](../tests/test_host_replay.py)、[副作用](../tests/test_b06_side_effects.py) | [工具图片](#工具图片与监控)、[步数收尾](#步数耗尽后的收尾) |
| `IMAGE_PATH 图片不在已授权媒体目录内`，带附加图片的消息整轮 fallback | [media.py](../agy_provider/media.py) `_local` 与 `media_roots` 校验 | [test_auth_config.py](../tests/test_auth_config.py)、[test_b07_b08_regressions.py](../tests/test_b07_b08_regressions.py) | — |
| `UNSUPPORTED` 且 `agy_customizations_mode=minimal`，或自检通过但对话全 `UNSUPPORTED` | [probe.py](../agy_provider/probe.py)、[onboarding.py](../agy_provider/onboarding.py) `next_step`、[process.py](../agy_provider/process.py) `launch_args` | [自检](../tests/test_diagnostics.py)、[握手](../tests/test_acp.py) | 改回 `inherit` 后重载；旧 CLI 不支持 `--include-default-customizations` |
| `history_rewrite` 频发、图片重复或丢失 | [messages.py](../agy_provider/messages.py)、[session_policy.py](../agy_provider/session_policy.py) `compare_history` / `decide_reuse`、[turn_runner.py](../agy_provider/turn_runner.py)、[sessions.py](../agy_provider/sessions.py)、[media.py](../agy_provider/media.py) | [会话池](../tests/test_sessions.py)、[模式](../tests/test_tools_mode.py)、[历史图片](../tests/test_prompt_images.py)、[媒体](../tests/test_media.py) | [会话复用](#会话复用与历史重写)、[图片检查](#工具图片与监控) |
| 额度为空、过期或登录中 `LOGIN_BUSY` | [quota.py](../agy_provider/quota.py)、[onboarding.py](../agy_provider/onboarding.py)、[app.js](../views/setup/app.js) | [缓存与环境](../tests/test_issue38_quota.py)、[端点与 CSRF](../tests/test_onboarding.py)、[页面刷新](../tests/setup.test.mjs) | [额度与统计](#额度与统计) |
| `STORAGE_UNAVAILABLE`、「仅内存统计」、监控 401/403 | [monitoring.py](../agy_provider/monitoring.py)、[host_registry.py](../agy_provider/host_registry.py)、[daily_usage.py](../agy_provider/daily_usage.py)、[turn_history.py](../agy_provider/turn_history.py)、[telemetry.py](../agy_provider/telemetry.py) | [监控](../tests/test_monitoring.py)、[每日](../tests/test_issue38_daily.py)、[明细](../tests/test_turn_history.py)、[失败记录](../tests/test_failure_events.py) | [额度与统计](#额度与统计) |
| 私聊 `/agy` 落入 LLM | [main.py](../main.py)、[onboarding.py](../agy_provider/onboarding.py) `command_scope_warning` | [命令路由](../tests/test_commands.py) | [可用插件](#私聊中-agy-cost-被当成对话) |
| 历史或注入文本中的 `/learn`、`/plan` 等被当成真命令（`<LEARN>`/`<PLAN>` 劫持、复述死循环） | [messages.py](../agy_provider/messages.py) `_dump_quoted_json` / `neutralize_slash_commands`、[transport.py](../agy_provider/transport.py) `available_commands`、[turn_runner.py](../agy_provider/turn_runner.py) `prepare_turn_prompt` | [斜杠命令](../tests/test_slash_commands.py)、[会话](../tests/test_sessions.py) | 升级至包含该修复且兼容当前宿主的版本，AstrBot 4.30.0 用 v0.10.0。修复见 [v0.9.3 发行记录](../CHANGELOG.md#0932026-11-30) |

## 无生成检测与实际服务对照

在 AstrBot 实际服务用户和环境、插件根目录运行以下命令。替换 CLI 绝对路径，Windows 用 `agy.exe`。

```sh
/absolute/path/to/agy --version
/absolute/path/to/agy acp --help
python -m agy_provider.probe --command /absolute/path/to/agy --timeout 60
```

独立 probe 以 `inherit` 模式传递终端白名单内的代理变量，可用 `--data-root` 指向插件实际数据根。对照服务时核对用户/HOME、`command`、代理模式与数据根。probe 退出 0 表示检查通过，2 为阻塞。报告里的 `exit_code` 来自 CLI，仍须结合握手/目录阶段。

`PERMISSION` 在 POSIX 上会区分缺少执行权限位、已有执行位但无法执行，以及路径访问失败。同目录可执行的数字后缀 `.old` 备份是自更新失权的线索。确认文件来源后，可按安装方式手动恢复服务用户所需的执行位。已有执行位时，检查文件归属、父目录权限、ACL 及挂载点的 `noexec` 选项。

`NETWORK`、`TLS`、`TIMEOUT` 先查阶段、出口/DNS、证书、代理与时限；`PROXY_AUTH` / `PROXY` 查 407、代理协议和容器可达性。`TRANSPORT` / `PROTOCOL` 查 JSON-RPC、EOF 和实际退出码。显式 RPC 错误不被泛化 stderr 覆盖，只有同阶段已识别的 stderr 信号才可辅助细化通用错误。通用 `-32000` 或 403 无法单独判断登录或封禁。错误映射见 [errors.py](../agy_provider/errors.py)。

收到 `Verification Required` 时，先在官方客户端完成账号验证。其他 `AUTH` 表示认证检查未通过。此前已登录时，先核对 AstrBot 运行环境的代理和 Google 认证域名连通性，再重新检测。首次登录或确认授权失效时，用 AstrBot 服务用户完成官方登录。登录命令成功后仍需通过 ACP 会话检查。

若提示账号被限制、停用或违反条款，不要反复登录、切换实例或继续发送测试消息。保留出错时间，参照[账号风险、限流与申诉诊断](security-hygiene.md#账号风险限流与申诉诊断)核对实发与短路次数。冷却结束并不代表官方已解除限制。

### CLI 因缺少环境变量失败

终端直接运行 `agy` 成功而插件失败时，先按脱敏 `stage` 确定失败来自版本/帮助探测、登录、会话还是额度查询。在 AstrBot 实际服务用户与容器内，核对该用途所需的白名单键是否可用，检查 `PATH`、用户与临时目录、容器内代理可达性及 CA 路径可读性。认证依赖桌面会话时，按平台核对认证定位信息。只在服务环境补齐所需的白名单变量。若自定义包装脚本依赖未放行变量，改用官方原生可执行文件的绝对路径。报告仅记录缺失的键名与脱敏错误码，禁止输出完整环境或带凭据的代理 URL。白名单以 [process.py](../agy_provider/process.py) 的 `build_child_env()` 为准。

## RATE_LIMIT / QUOTA 与 #14

1. 区分 RPC 错误、CLI 告警与答案内容。查看 `request_sent`、`usage_status`、`has_output`、`origin_turn_id` 和 `retry_after`。后两项可指向本地冷却或去重。只有明确耗尽信号才能支持额度归因，`e.g. check quota` 等示例文案不证明余额为零。
2. #14 查宿主本地能力声明是否属于定点过滤；#19 查 4.29.4 Safe Mode 第 4 条是否在完整规则列表内等义改写。用合成 system 验证，避免复制完整真实提示词。`content_429_candidate` 可随已有输出出现，归因仍未知。参见[定点兼容](compatibility.md)。
3. 冷却默认 60 秒、最长 300 秒，期满允许单个 half-open 探测；EMPTY 默认去重 30 秒。确认无输出或副作用且在授权范围后，可手工进行单次同模型/档位、同环境、无工具的最小对照。保持防重放、冷却和原 system 语义。

## EMPTY、权限拒绝与 #12

按单轮追踪工具观察、ACP permission、MCP `tools/call`、宿主审批/执行、结果回填和最终正文。交接后暂时无正文是中间态。上游明确错误优先；无上游错误且本轮权限拒绝导致无正文时看 `TOOL_PERMISSION`，其余 `EMPTY` 再核对终态。计费输出 Token 无法代替正文证据。

合法 MCP 被拒时核对活跃 prompt、名称/ID/状态、唯一 `allow_once` 与终态时序。终态后、过期、重复、跨会话、未知工具及永久许可（`allow_always`）继续拒绝。已许可却无 `tools/call` 查 CLI/relay；到宿主后查原始 schema、预算、审批和回填。本轮尚无正文、工具执行及交接时，已识别的内置拒止可由 Provider 本地提示结束；只有搜索通知文案提示请求可能已发出。见[工具策略](api.md#工具策略)。

若名称为 `call_mcp_tool`，先检查服务名为 `astrbot`，目标工具仍在当前轮清单内，再核对观察帧与权限请求的调用 ID 和参数。无参数工具仍报 `TOOL_ARGUMENTS` 时，检查实际插件版本和原始 schema 的必填项。复现使用合成工具及参数。[权限与 schema](architecture.md#mcp-的两层权限与两份-schema)

## TOOL_ARGUMENTS 与 #13

用合成工具对比 `to_host_schema` 和模型 `inputSchema`，定位错误发生在模型、桥校验还是宿主执行。验证缺失 `items`、显式 string、空/嵌套数组以及源对象不变。两份 schema 变化均应更新指纹。参见[权限与 schema](architecture.md#mcp-的两层权限与两份-schema)。

若看到本地告警 `AGY 工具桥跳过 N 个不兼容工具 schema：...`，日志会安全列出受控截断后的工具名、错误码及结构路径原因（如 `unsupported_keyword=$ref @ properties.x`、`invalid_pattern`、`unsafe_pattern`），不会记录参数默认值、枚举或描述原文；公开脱敏诊断报告仅保留 `TOOL_SCHEMA` 计数与错误码。若报 `TOOL_SCHEMA 工具集超过预算`，按报错中的脱敏计数与字节数核对可注册的活跃工具是否超过 256 个，或其 UTF-8 序列化声明是否超过 2 MiB。AstrBot 4.30 下 ACP 候选会请求完整 `full` 工具集，装有大量 MCP 工具时更易触顶，可精简未用工具或 MCP 服务。注册预算与工具调用次数、参数和结果预算各自生效。CLI 与模型对大工具集的实际承载仍须以实机为准。

<a id="turn-evidence"></a>
## private_companion 日历缺少本轮证据句柄（#110）

先区分两条路径。private_companion 7.5.12 的 [模型消息组装](https://github.com/menglimi/astrbot_plugin_private_companion/blob/a6f2ae02eb60a29b8049fc168e30220e05f543e2/companion_v2/adapters/astrbot/model_wire.py#L262-L273) 可把 `growth_evidence_handles` 放进当前用户 JSON 的 `materials`。AstrBot [原生工具路径](https://github.com/menglimi/astrbot_plugin_private_companion/blob/a6f2ae02eb60a29b8049fc168e30220e05f543e2/astrbot_host/core_reply_tools.py#L1049-L1063) 则由 `companion_v2_turn_evidence`（`turn.evidence`）返回本轮 `evidence_handles`，供 `companion_v2_calendar_command` 引用。只在首条 prompt 中搜索句柄无法判定它是否丢失。

1. 核对当前工具清单是否包含取证工具。若已提供但模型跳过取证，可在 [`eager_mcp_tools`](api.md#工具策略) 中加入 `companion_v2_turn_evidence`，重载插件并新建会话做对照。提前加载只影响声明，不能保证模型调用。
2. 按顺序核对取证调用、宿主审批、结果回填和日历调用。正常回填经原 MCP 调用返回，无需另发 prompt。只记录各阶段是否发生、是否成功和句柄是否匹配，不记录实际值、参数或正文。
3. 缺少有效句柄时停止写入，不猜测、跨轮复用或自动重试。用合成材料运行 `python -m unittest tests.test_tool_pipeline -k issue110 -v` 可分别检查用户输入和无参数工具回填。

## 启动、登录与模型设置

- 核对同用户原生 CLI 入口、退出码、挂载、文件元数据和隔离目录。已有不安全认证文件须修复元数据。保留数据根、CLI HOME 与登录态。通过 WebUI 或官方 `agy acp --login`，不支持时按 CLI 提示交互登录。WebUI 只收 1–4096 字符的单行授权码，属于当前登录发起者；完整回调 URL 不能提交。登录后重做 ACP 目录检查。
- 目录或档位不符时显式刷新目录，按缓存重新选择。换模型且保留已有 ID 用原位编辑。先读后台终态，再按 `result` 和 `action_error` 判断部分成功。宿主自带模型连通测试会生成一次，插件环境检测及模型保存检查无生成。
- 路由异常分别核对配置主项、实际解析、服务观测、当前会话偏好。看到「需同步」先查看 `config_errors`，使用单项或批量修复。停用/删除先看影响预览，确认替代默认或显式清空后再核对实际路由。全库会话及辅助引用需独立检查。见[模型管理 API](api.md#模型管理与路由)。

## 会话复用与历史重写

「运行监控」会给出近 24 小时最多 100 轮样本中重复出现的主要重建原因。先查看对应调用的当前输入、历史回放和临时上下文字节数。命令转义、图片标注和临时块也消耗 `history_bytes`。遇到 `INPUT_LIMIT` 时优先缩短当前输入或临时块。模型列表刷新报 `BUSY` 时，等待空位后重试即可，已有聊天无需重建。

同会话、同模型/档位、人格和工具连续发送两条短文本，核对 `reused`、`history_relation`、`primary_reason`。反复 `history_rewrite` 时检查真实历史编辑、摘要替换和 `_no_save` 临时内容匹配。v0.15.4 对 AstrBot 4.30.x 的 `extra_user_content_parts` 文本与图片恢复临时标记，无法可靠匹配时仍按历史变化处理；`no_identity` 先查宿主会话身份。上游缓存率和 ACP 复用率各有独立口径。见[复用机制](architecture.md#会话历史与防重放)。

<a id="tool_context-after-tool"></a>
## 工具成功后报 TOOL_CONTEXT

如果日志中工具先返回成功，随后出现 `TOOL_CONTEXT`，先看是否有扩展为了限制每轮调用次数，从当前请求移除了该工具。已知示例是 `meme_manager` 的 `search_memes`（[#80](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/80)）。

从 v0.10.3 起，已校验的结果可在同轮工具清单仅收窄、且其余工具定义及上下文一致时继续回填。待交接或随后发起的已移除工具调用不会执行。报错仍可能由身份、模型、权限、人格、上下文或保留工具定义发生变化触发；不要据此放开权限或重放已经执行的工具。若升级后仍出现，保留工具成功和错误先后顺序、宿主/CLI 版本及脱敏诊断报告。

## 步数耗尽后的收尾

核对告警属于主 runner 还是子 Agent，再检查是否到达宿主强制收尾、`func_tool` 是否已清空、是否还有属于该运行的保留 prompt。受支持的收尾使用闭合文本历史生成，MCP 与原生工具均关闭。只有同运行、活会话且匹配已完成收尾的一个闭合交换可以随后纳入，旧 `TOOL_STALE` 或一般 `TOOL_CONTEXT` 不能靠放行所有空工具集请求解决。见[收尾契约](architecture.md#无工具收尾与超时恢复)。

## 宿主工具执行超时后的回填

先关联脱敏交接记录、执行时限（默认 120 秒）、宿主完成时间和会话存活，区分工具执行超时、审批超时、取消与重载。宿主可能仍在执行，禁止重发工具。允许的迟到结果由宿主带回，同一 signal 和历史等条件通过后生成一次无工具总结。核对已识别的超时失效/重复返回 `TOOL_TIMEOUT`，重载后无超时证据的旧结果返回 `TOOL_STALE`。恢复失败后也不得自动 retry/fallback。若日志记录禁止 fallback 却看到切换，核对宿主版本及真实 runner 的实际备用 Provider 调用数。见[完整校验条件](architecture.md#无工具收尾与超时恢复)、[回归](testing.md#宿主源码离线检查)。

## 工具、图片与监控

- 工具总闸、实例模式、宿主 `tool_use` 与 `tool_choice` 分别核对。MCP 另查 ToolSet、身份和取消信号；原生工具可不带 MCP，但仍按版本、策略、当前会话和预算核验。保存权限后重载并读 `effective`。搜索关闭时的取消仅是事后观察。见[工具策略](api.md#工具策略)。
- 选择性提前加载无预期效果时，重载后新建 ACP 会话，核对配置名称与 `tools/list` 条目。用相同的合成工具分别测试空配置和单个名称，观察直接调用或 `call_mcp_tool`，并记录 CLI 版本。[配置与实测](api.md#工具策略)
- 原生 Windows 下本地路径不可用，请改用内嵌 PNG/JPEG 或可访问的图片链接。在 Linux 容器中，先核对「环境与认证」再将插件实际可见的落盘目录加入 `media_roots` 并重载。
- 图片核对总闸、宿主 `image`、CLI 能力及文件格式。带图续轮遇到 `TOOL_HISTORY` 时，检查闭合交换是否位于尾部、图片标注与缓存段落是否逐一匹配，以及宿主预览是否截掉了缓存段落。报告仅收脱敏数量、来源类型和错误码。
- iframe 复制在用户手势内尝试 Clipboard API，再同步 `execCommand("copy")`，失败则选中文本。HTTP 或 sandbox 下 Clipboard API 可能缺失，弹窗可能被宿主拦截。轮询勿重写未变化的输入值，避免折叠选区。

### 额度与统计

- 额度先查 `fetched_at`、`stale`、`query_method`、`retry_mode`、`error.code` 及当前登录环境。登录中等待结束；暂态失败遵循 `60s -> 120s -> 240s -> 300s` 冷却或手动刷新；认证错误与旧版不支持自动刷新的 CLI 均不会自动重试，请按提示完成登录或升级 CLI 至 1.5.22+。重置倒计时仅在首次越过重置点后自动触发一次复核，不会因旧重置时间循环查询。见[额度接口](api.md#官方-cli-额度)。
- Windows 使用官方钥匙串且没有凭据文件时，成功快照仍按当前用户和配置目录保留，最长 60 秒。在插件外切换钥匙串账号后，手动刷新，不要把上一份快照当成新账号额度。
- 额度比例可见而缺少重置时间时，检查快照是否为 `reset_time: null`。这是 CLI 省略该字段时的有效结果。若返回 `QUOTA_FORMAT`，用脱敏的合成样本核对插件版本、必填字段和时间戳格式。[额度接口](api.md#官方-cli-额度)
- 查询失败先看插件日志中的 `AGY quota stage=... method=...` 行：`resolve`/`version` 表示 CLI 定位或版本探测，`usage` 表示官方 `agy usage --json`（≥ 1.5.22）或兼容 `-p "/usage"`（1.5.17～1.5.21）调用，`method=usage_subcommand` 失败不会回退到旧版 `/usage`；`cleanup` 告警只说明临时目录未删净，不影响已解析结果。普通 `/agy quota` 与自动刷新复用 60 秒成功缓存并受失败冷却约束；要绕过缓存和冷却立即重查，用管理员命令 `/agy quota refresh`（并发刷新仍合并）。
- 「仅内存统计」核对实例身份标记、数据目录和 SQLite 文件/旁路文件的权限、类型及锁。纠正故障后重载再检查，保留统计文件。每日库故障单独呈现。活跃会话池和上下文应从新运行时建立。见[保留上限与降级](architecture.md#监控明细存储)。
- 401/403 核对 Dashboard 登录及配置中的管理员用户名，聊天管理员和 API key 均不能替代面板身份。见[面板错误](api.md#面板错误)。

## 检查通过但聊天仍失败

`CLI_CHANGED` 表示检测期间文件变化或旧能力缓存已失效。等待外部更新结束后用面板「重新检测」或 `/agy doctor`；旧额度需再次按需查询。CLI 帮助的参数、ACP 声明及完成的无生成检查分别显示。`minimal` 启动通过只覆盖握手与建会话，图片、MCP 或工具仍需另验。若自检通过但聊天失败，核对模型/档位、会话偏好、前置上下文、图片、工具模式与输出/队列限制，按[验收分层](testing.md#实机验收)记录真实生成和宿主路径。

## 私聊中 /agy cost 被当成对话

在该会话实际使用的 AstrBot 配置把插件加入「可用插件」（`plugin_set`），检查会话级插件开关、唤醒前缀和管理员 ID。用管理员发送 `/agy help` / `/agy cost`，再确认非管理员只收到权限提示。`/new` 单独有效不说明 `/agy` 已被分发。
