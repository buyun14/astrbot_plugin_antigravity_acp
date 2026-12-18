# WebUI 后端接口

路径相对 AstrBot 插件视图 bridge。下文返回值指面板解包后的 `data`。[Onboarding.handle()](../agy_provider/onboarding.py) 和 [Monitoring.handle()](../agy_provider/monitoring.py) 二次校验 Dashboard 管理员，拒绝 API key。响应使用 `Cache-Control: no-store` 和 `Referrer-Policy: no-referrer`。`setup/*` POST 需要 `application/json`、至多 16 KiB 及本次加载的 `setup/status.csrf`。聊天指令使用独立的宿主管理员判定。

## 面板错误

处理器错误保留 HTTP 状态，JSON 形如 `{"status":"error","message":"[AGY:CODE] 说明","data":{"code":"CODE"}}`。仅收到 `message` 时，面板按前缀 `^\[AGY:([A-Z][A-Z0-9_]*)\] ` 取稳定码。宿主提前拒绝时可能仅有宿主文案。

| HTTP | 稳定码 |
| --- | --- |
| 401 | `UNAUTHENTICATED`（无面板会话） |
| 403 | `FORBIDDEN`（身份不符）、`CSRF_EXPIRED` |
| 404 | `PROVIDER_NOT_FOUND`、`SESSION_NOT_FOUND` |
| 409 | `BUSY`（操作冲突）、`TOOL_RESULT_PENDING`、`FINALIZATION_PENDING`、`PROVIDER_INACTIVE`、`LOGIN_BUSY` |
| 503 | `CLOSED`（`monitor/*`、`setup/session-rebuild`、`setup/tool-policy`、`setup/quota-refresh`）、`CLEANUP_PENDING`、`STORAGE_UNAVAILABLE`、`QUOTA_UNAVAILABLE` |
| 400 | `CONFIG`、`UNSUPPORTED` 等业务错误；原有 `setup/*` 停用时 `CLOSED` 也是 400 |
| 500 | `INTERNAL`（本地操作失败） |

## 账号风险确认

GET `setup/status` 增加 `"risk_notice":{"version":1,"acknowledged":false,"terms_url":"https://antigravity.google/terms"}`。POST `setup/risk-ack` 仅接受 `{"csrf":"<本次加载的 csrf>","version":1,"accepted":true}`。须为当前整数版本且明确接受，缺键、额外或重复键、类型和版本不符均返回 `400 CONFIG`，错误的 CSRF 字符串返回 `403 CSRF_EXPIRED`。成功返回与状态接口相同的快照，其中 `risk_notice.acknowledged=true`，重复确认不更新首次确认时间。

未确认时 `setup/apply`（创建或复用并启用）及 `setup/provider-toggle` 的 `enabled=true` 返回 `400 CONFIG`。停用、环境检查、登录、额度刷新、只读查询和已有实例聊天不受影响。

## 模型管理与路由

GET `setup/status` 返回 `cached_models`、`efforts_by_model`、`providers`、`routing`、`busy`、`operation`、`report`、`result` 和 `action_error` 等。切换下拉模型使用缓存，显式刷新目录走 `setup/check`，暂态失败保留已发现的目录。后台操作先返回快照，轮询至 `busy=false` 并检查结果。新建若保存成功但切默认失败，`result.provider_id` 仍保留，`default_selected=false` 和 `action_error` 表示部分成功。

检测和缓存随 CLI 路径及文件元数据变化失效。顶层 `cli_revision` 是本次插件加载期间供面板判断目录和档位是否失效的计数。`report.cli_flags` 来自 CLI 帮助，`advertised_capabilities` 来自 ACP 握手，`verified_checks` 仅记录已通过的 `initialize`、`session_new` 及明确确认模型时的 `model_selection`。缺项为未知或未验证；`verified_read` 表示命中已有验证门槛，检测自身不调用工具、不发送模型 prompt。`minimal` 能完成握手和会话创建也不证明工具已实际精简。检测期间替换 CLI 时可返回 `CLI_CHANGED`，不保留旧版证据。

保存依赖检测证据时，写入前复核 CLI 文件身份。来源写入、复用实例启用及携带检测证据的实例编辑在宿主资源锁内复核，检测后发生替换可使操作以 `CLI_CHANGED` 结束。

目录中的思考变体在基础模型也出现在 ACP 模型选项时附带 `base_model` 和 `effort`。选择这种变体会固定对应档位。新增和编辑经复检后保存基础模型和档位，提交与后缀冲突的显式档位返回 `CONFIG`。`efforts_by_model` 只记录该模型经检测取得的 `thought_level` 选项。CLI 未提供所选档位时返回 `UNSUPPORTED`。

`quota_diagnostic` 是现有额度缓存的摘要（含 `cli_revision`、`env_revision`、`capability`、`cli_version`、`query_method`、`auto_refresh_supported`、`retry_mode`、`fetched_at`、`stale`、`groups_count`、`error_code`，不含 `login_env` 等环境指纹）。服务端核对登录环境和 CLI 文件元数据；不读取令牌内容、不启动 CLI、不刷新额度。面板复制报告只使用已收到的快照，不发起请求。

| POST（均带 `csrf`） | 参数与行为 |
| --- | --- |
| `setup/check` | 可选 `model`。无生成启动、握手及目录检查。 |
| `setup/apply` | `model` 来自目录，`effort` 默认 `default`，`use_default` 和 `create_only` 默认 `false`，可选 `tools_mode`。先复检；同模型/档位/模式的唯一匹配可复用，`create_only=true` 或多重匹配时报错。旧请求省略模式时查重匹配任意模式，新建使用 `chat`。 |
| `setup/provider-update` | `provider_id`、`model`、`effort`、`tools_mode`。原地更新保留 ID，按需复检并重载，换模型重建会话。`effort` 取 `default/low/medium/high/xhigh`，`tools_mode` 取 `inherit/chat/tools`。 |
| `setup/provider-repair` | `provider_id` 或 `all: true`，二选一。修复无效档位/模式、来源、配置与运行态漂移，重算模态并移除残留 `audio`。 |
| `setup/provider-default` | `provider_id`、`confirm: true`，设置并核验全局默认路由。`/agy use` 单独切换会话偏好。 |
| `setup/provider-impact` | `provider_id`。同步返回 `{impact}`，预览已加载配置中的主项、fallback、已知辅助字段及已观测会话引用，`session_scan="unknown"` 表示未全库扫描。 |
| `setup/provider-toggle` / `setup/provider-delete` | `provider_id`、`confirm: true`；toggle 另需布尔 `enabled`。停用/删除按影响要求选择可解析的 `migrate_default_to`，或用空串加 `force_confirm: true` 显式清空全局主项；有其他可见引用或需确认的情形还需 `force_confirm`。 |

[routing.py](../agy_provider/routing.py) 以宿主合并配置计算有效档位、工具模式、`expected_modalities` 与 `config_errors`。`runtime_active` 只表示实例已加载。`routing` 分别给出 `configured_primary_id`、`resolved_primary_id`、`resolution_reason`、显式/失效 fallback、非默认 profile 覆盖数及最近服务观测。下线时在宿主锁内处理全局路由和实例变更；只清理显式确认下的全局 fallback 引用，其他 profile、辅助项和会话偏好需另行核对。切换或清空后重新读取实际解析，宿主仍可能隐式选首个实例。

## 官方 CLI 登录

下列操作成功时返回与 `setup/status` 相同的快照。`login` 状态中，活跃登录的 `ticket` 和等待授权时的 `url` 仅向发起者返回。授权码只交给官方 CLI。[login.py](../agy_provider/login.py)

| POST（均带 `csrf`） | 参数与行为 |
| --- | --- |
| `setup/login` | 发起官方登录，无需额外参数。 |
| `setup/login-code` | `ticket`、`code`。仅当前发起者可提交，授权码须为 1–4096 字符的非空白、可打印单行字符串。 |
| `setup/login-cancel` | `ticket`。取消当前发起者的活跃登录。 |

## 工具策略

面板返回普通会话策略。宿主插件配置的 `admin_builtin_sessions` 默认为空，保存并重载生效，不通过此接口读写。原生 runner 的当前消息必须同时通过管理员、发送者、会话 UMO、Provider 和取消信号检查，且工具总闸、实例和本轮均允许工具。权限或管理员身份变化时重建 CLI 会话，仍会传入宿主提供的历史。

匹配时允许 `BUILTIN_SPECS` 登记的原生工具，覆盖下表的普通读取、搜索和固定拒绝规则。每个调用在首次通知时占用一次共享预算。对请求审批的工具，仅为活跃会话中已观察、待审批且 ID、名称和参数摘要一致的调用自动选择唯一的 `allow_once`。CLI 无需审批即可启动的工具只能事后计数。未知工具、重复授权和永久授权均不放行。保留独立工作目录、严格权限请求模式和 AstrBot 的 MCP 审批流程。风险与关闭方法见 [README](../README.md)。

`setup/status` 返回的 `environment.local_image_paths_supported` 表示宿主 Python 是否具备读取本地图片路径所需的文件操作能力。此值为真时仍需配置 `media_roots`。工具权限页按实例展示图片、MCP、搜索与读取的已加载配置。未加载、已停用或配置漂移时，面板将能力标为未知。预览切换不修改配置，实际调用还取决于模型和当轮宿主条件。

GET `setup/status` 的 `tool_policy` 字段与 POST `setup/tool-policy` 的成功响应使用相同的策略对象。POST 至少带一个已知工具字段，`read_file: "deny"|"allow_once"`、`search_web: "deny"|"allow"`，二者默认拒绝。仅持久化提交的 `builtin_read_file` / `builtin_search_web`；存盘失败回滚。工具行的 `policy` 为保存值，`effective` 为加载策略在所需条件满足时的全局可用性，`choices` 由后台决定。任一保存值待重载则顶层 `reload_required=true`。总闸由宿主插件配置保存，实例模式走 `provider-update`。

| 能力 | 运行边界 |
| --- | --- |
| 宿主 MCP | 受总闸与实例模式控制，快照来自宿主，审批与执行仍由宿主管理。[两层权限与 schema](architecture.md#mcp-的两层权限与两份-schema) |
| `read_file` | 仅 Linux 官方 CLI `1.5.17` / `1.5.18` / `1.6.0`，版本探测与实际 ACP 握手均须通过，并使用 `strict`。活跃调用需匹配唯一 `allow_once` 及权限帧。仅当前私有工作区顶层、同属主、无组/其他写权限的普通单链接 `.txt`。合法 `StartLine` / `EndLine` / `ByteOffset` 为严格整数，参数在更新/权限帧之间须一致；拒绝 `file:///`、跨目录与软链接。插件核验元数据，CLI 读取。许可回包前计入次数预算。面板未确认时只提供 `deny`，启用请求返 `UNSUPPORTED`。CLI 落盘的 MCP 图片也按此策略拒绝读取。 |
| `search_web` | 实验性。CLI 自动执行，关闭时（包括 `enable_tools=false` 或 `agy_tools_mode=chat` 的默认 agent 纯聊天路径）均依赖模型护栏与事后观测中止，发现时联网请求可能已发出。开启时每个新调用在通知后计入次数预算，超预算中止当前轮。策略行显示 `pre_execution_approval=false`、`enforcement="post_observation"`。预算无法保证实际联网次数。 |
| 普通会话固定拒绝 | 终端、写/改文件、网页读取/执行、浏览器、CLI 调度、子代理及工作流等。保持未知调用拒绝；以 [BUILTIN_SPECS](../agy_provider/builtin_tools.py) 为准。 |

两项可选原生工具都需要 `enable_tools`，受 `agy_tools_mode` 和 `tool_choice` 限制，可在没有宿主 MCP 时独立激活。MCP、读取和搜索共享本轮 `tool_max_calls`。预算及超时配置以 [schema](../_conf_schema.json) 为准。CLI 调查仅用于[追溯实测证据](issue41-builtin-tools-probe.md)。

`eager_mcp_tools` 在 AstrBot 的插件配置中保存，重载后应用。填写宿主工具名或 MCP 暴露名，也可填 `["*"]` 为当前可用的全部工具启用提前加载。省略或填 `[]` 时沿用 CLI 默认加载方式。选择性加载已在官方 AGY CLI 1.5.26 的 ACP 会话中验证。[配置定义](../_conf_schema.json) · [实测记录](testing.md#v0130-宿主工具与额度回归)

## 官方 CLI 额度

GET `monitor/quota` 仅读内存缓存并核验环境，不启动 CLI。进入监控、页面恢复或登录结束时先 GET，缺失或过期才尝试一次按需 POST。GET 失败、缺少面板就绪条件或登录忙碌时跳过自动 POST。常规监控轮询不触发额度查询；仅在 `query_method="usage_subcommand"`（CLI ≥ 1.5.22）且 `auto_refresh_supported=true` 时，面板会在监控页可见期间按本地偏好（默认开启，60/120/300 秒可调）先 GET 核对缓存新鲜度再按需刷新，并在某额度桶跨过 `fetched_at < reset_time <= now` 时触发一次复核，已过期重置时间不会循环重查。

POST `setup/quota-refresh` 仅接受 `csrf` 与可选严格布尔值 `force`，省略或 `true` 跳过成功缓存和失败冷却。`force=false` 与 `/agy quota` 走 60 秒缓存；登录环境标记未变化时，暂态失败按 `60s -> 120s -> 240s -> 300s` 指数退避，非暂态错误（`AUTH`、`POLICY`、`REGION`、`NOT_INSTALLED`、`PERMISSION`、`UNSUPPORTED`）标记 `retry_mode="manual"` 等待手动刷新或环境变化。并发合并。`QuotaService` 复用已探明且未替换的 CLI 版本，CLI ≥ 1.5.22 使用官方 `agy usage --json`，CLI 1.5.17～1.5.21 保留兼容 `agy -p "/usage" --output-format json`，低于 1.5.17 拒绝启动并标 `unsupported`；新版命令失败时不回退到旧版 `/usage`。总超时 30 秒，仅接受 `usage` 命令结果，存在 `num_turns` 时必须为整数 0。子进程按用途接收白名单内的运行及认证环境，插件仅读认证文件元数据。`proxy_mode=inherit` 沿用白名单内的代理变量，`custom` 注入 `proxy_url`，`direct` 清除代理服务器变量并保留 `NO_PROXY`。详见[子进程环境隔离](security-hygiene.md#cli-子进程环境隔离)。

管理员可用 `/agy quota refresh` 跳过额度缓存和失败冷却，与 WebUI 手动刷新一样合并正在执行的查询。服务复用同一可执行文件已确认的版本，路径或文件元数据变化后重新探测。查询失败时，插件日志记录方法、阶段、错误分类、可用的退出码和耗时。临时目录删除失败单独告警，已解析的额度仍可返回。

快照为 schema v1，`source="official_cli"`，包含 `login_env`、`cli_revision`、`env_revision`、`cli_version`、`capability`（`unknown/supported/unsupported`）、`query_method`（`usage_subcommand/legacy_slash_usage/unsupported/unknown`）、`auto_refresh_supported`、`cache_ttl_seconds`（60）、`retry_mode`（`none/cooldown/manual`）、`retry_after_seconds`、`consecutive_failures`、`fetched_at`、`stale`、`groups` 与 `error`。`fetched_at` 是实际 UTC 采样时间，初始为 `null`，`groups=[]`、`error=null`。`groups[]` 含 `name`、`models_shared` 和 `buckets`，每个 bucket 有 `id`、`name`、`window`、`remaining_fraction`（0–1）、`reset_time`（UTC 或 `null`）。同组共享额度，不推算绝对额度。

CLI 额度桶的 `reset_time` 缺失、为 `null` 或为空字符串时，快照统一返回 `reset_time: null`，仍显示有效的剩余额度比例。倒计时和跨重置点复核需要有效的时间戳。其余必填字段及已提供时间戳继续校验。[额度解析](../agy_provider/quota.py)

查询失败通过 HTTP 200 快照内的脱敏 `error.code/message` 表达，代码见 [quota.py](../agy_provider/quota.py)。同环境的 `TLS`、`NETWORK`、`TIMEOUT` 等暂态失败可保留上次成功值并标 `stale=true`（HTTP 暂态失败时前端同样保留同认证环境最后一次有效结果并标过期）。登录流程、环境变更及额度查询返回 `AUTH` 时废弃旧值，`login_env` 为服务内匿名标记，`env_revision` 随环境失效递增。CLI 文件变化同时废弃额度和冷却；额度自己的 `cli_revision` 随文件变化递增，旧实例的在途查询结果以 `CLI_CHANGED` 丢弃。插件停用取消查询并清空缓存。

Windows 上缺少官方认证文件时，CLI 可使用系统钥匙串。服务端按用户和配置目录区分登录环境，成功查询后最多复用额度 60 秒。到期后即使仍在退避，读取快照也会清空 `groups` 和 `fetched_at`，保留重试状态。同一环境下在插件外换号无法即时识别，换号后请手动刷新额度。macOS 和 Linux 缺少认证文件、任一平台无法访问文件元数据或路径为非普通文件时，额度仅随当次查询返回，后续仍保留失败退避状态。

## 近 24 小时运行统计

GET `monitor/status` 使用 schema v2，含 `routing`、失败摘要、窗口及 `instances`。每实例 `summary` 和 `recent_turns` 使用合并后的实时和已恢复样本；保留最多 100 轮，接口返回最近 20 轮。`/agy cost` 同源。`historical: true` 表示已恢复样本，`history_storage` 为 `available` / `memory_only`，未加载为 `null`。`pool`、`latest_context` 与运行状态来自当前 runtime。缺失用量保持 `null`，复用率按实际发出的轮次计算。额度查询不进入生成统计。[落盘字段、保留期限及降级](architecture.md#监控明细存储)

以下字段为 schema v2 的可选增量。未激活实例的 `summary` 和 `pool` 仍为 `null`，旧快照缺失字段时显示未知。

- `summary.traffic.window_hours=24`。与现有统计共用最多 100 轮样本。`requests_sent` 为实际写出 prompt 的轮数，`requests_short_circuited` 为未发出的轮数（含预检拦截）。`hourly_requests` 从旧到新列出当前 UTC 自然小时及之前 23 小时的实发数，按记录时间分桶，无效时间跳过。`peak_hourly_requests` 为桶最大值。滚动窗口最早的零散时段可能仅计入总数。
- `cli_retry_attempts` 以已观察到的 CLI 档位字符串为键、轮数为值。`cli_retry_turns` 只计档位大于 1 的轮次，`max_cli_retry_attempt` 在没有观察值时为 `null`。恢复的旧历史不补猜档位。`fast_abort_turns` 为快速中止轮数。`risk_signals` 仅列出出现过的 `AUTH/QUOTA/RATE_LIMIT/REGION/POLICY`，每项为 `{code,count,first_at,last_at}`，首末时间为 UTC ISO 8601，无有效时间则为 `null`。短路也可产生风险信号。
- `pool` 保留原字段，新增 `waiting_callers`、`active_requests`（当前租约数）、`max_concurrent`、`max_pending` 和 `queue_timeout`（秒），反映当前状态。

`summary.rebuild_summary` 仅统计已发送、有稳定会话身份且排除 `cold_start` 和 `no_identity` 的重建。每轮只计一个主因。`total` 为重建总数，`reason` 和 `count` 是最常见主因及其次数。无样本时返回 `null`。同一主因出现至少两次时，面板可显示对应提示。

完成计量的轮次满足 `prompt_bytes = current_bytes + replay_bytes + transient_wire_bytes`。三项依次为必需的当前输入或工具交换、历史文本和图片标注、带包装和分隔符的临时上下文，均以 UTF-8 计量，图片二进制数据单独限额。旧记录缺少分项时不推算回放量，计量前终止的请求将未知字节数和裁剪条数记为 `null`。

GET `monitor/turns` 使用 schema v1，仅由前端折叠明细面板按需读取（同样校验 Dashboard 管理员与 `no-store`、不触发任何 CLI 或模型请求），返回 `sampled_at`、`window` 及 `instances[].turns`（每实例近 24 小时最多 100 轮脱敏调用记录，最新在前，字段投影与 `recent_turns` 一致）。

## 当前会话与受控重建

GET `monitor/sessions?instance=...` 只接受一个 `instance` 参数，值取自 `monitor/status.instances[].instance_id`，为加载期生成的 32 字符小写十六进制不透明标识。缺失、重复、额外参数或标识格式非法返回 `400 CONFIG`。返回 `200 {schema_version: 1, instance, sampled_at, sessions: [...]}`，采样时间为 UTC。只读枚举该实例内有稳定身份的会话及其退役项。找不到唯一匹配的加载实例、配置缺失/重复或类型不符返回 `404 PROVIDER_NOT_FOUND`，配置未启用返回 `409 PROVIDER_INACTIVE`，服务或 runtime 已关闭返回 `503 CLOSED`。[实例核验](../agy_provider/host_registry.py)

| 每行字段 | 语义 |
| --- | --- |
| `session_tag`、`session_handle` | 当前代次的 10 字符短标签和 60 秒有效的操作句柄。面板只显示短标签，完整句柄仅留内存用于 POST 正文。 |
| `state`、`client_alive` | 状态为 `idle/busy/retiring/cleanup_failed`。已有子进程时按退出状态判断存活，无进程对象时用客户端状态，原地重开清理旧客户端期间为 `false`。上下文采样另需可用连接。 |
| `busy`、`active_tool_turn`、`entry_locked`、`reserved` | 分别表示持有租约、已登记工具轮、入口占用、已有槽位预留。 |
| `timed_out_tool_pending`、`finalization_pending` | 原工具结果或同一宿主运行的收尾仍受保护。 |
| `selected_model`、`negotiated_model`、`context` | 本地选择与仍可归属的协商模型，未知为 `null`。上下文含 `context_used/context_window_size/observed_at`。 |
| `completed_turns`、`reuse_count`、`idle_seconds` | 本代成功完成轮数、`max(0, completed_turns - 1)`、距释放租约的空闲秒数。仅 `idle` 返回时长。单独的待回填或收尾标记仍允许统计空闲，但禁止退役。 |
| `last_turn` | 本代最后一次结算的 `reused/primary_reason/rebuild_reasons/history_relation/tool_handed_off/tool_result_supplied/fallback_allowed/fallback_reason`。尚无结算时为 `null`。fallback 字段只说明结算时的资格。 |
| `can_rebuild`、`block_code` | 采样时可否退役及阻止码，写入时重新检查。 |

POST `setup/session-rebuild` 仅接受 JSON 对象 `{csrf, instance, session_handle, confirm: true}`，拒绝缺失、额外或重复键，要求严格布尔确认和 1–256 字符的字符串句柄。请求体或实例标识格式不合规返回 `400 CONFIG`，CSRF 不匹配返回 `403 CSRF_EXPIRED`。清理成功返回 `200 {state: "retired", next_open: "on_request"}`，下一次正常消息才建立新会话。目标占用或退役中返回 `409 BUSY`，工具结果待回填和收尾待认领分别返回 `409 TOOL_RESULT_PENDING`、`409 FINALIZATION_PENDING`，配置未启用返回 `409 PROVIDER_INACTIVE`。句柄未通过格式（112 字符小写十六进制）、验签、有效期或代次校验，或实例失效时，返回 `404 SESSION_NOT_FOUND`。服务或 runtime 已关闭返回 `503 CLOSED`，本次清理失败返回 `503 CLEANUP_PENDING`，槽位保留待后台或停机重试。面板在冲突或失效时重新取样，写请求由管理员单次确认触发。[退役机制](architecture.md#单会话受控退役)

## 每日用量

GET `monitor/daily/30`、`monitor/daily/90`、`monitor/daily/365` 返回 schema v1，`timezone="host_local"`。`range` 含 `days/start/end`，`end` 是宿主今天。`models` 为区间模型列表，`days` 仅含已入账的日期，含 `date` 及 `by_model`，同一组数值列在日级、模型级均有。`partial_days` 列出区间内曾遇到入账失败、数据可能不完整的日期，有此类日期时 `partial_data=true`。

- `requests` 含失败、取消及本地短路，`success` 只计 `ok`，其余计 `failed`。
- `input_tokens` 含 `cached_tokens`，`total_tokens` 是已知输入与输出（`output_tokens`）之和。全未知列为 `null`，已知零和无记录分别显示。
- `usage_unknown_turns` 为已发送但未获可用 usage 的轮次。模型名以实际本地轮次为准；额度组另由官方 CLI 提供。每日库不可用时返回 503。

## 聊天管理员指令

| 指令 | 用途 |
| --- | --- |
| `/agy`、`/agy help` | 帮助 |
| `/agy setup`、`/agy models` | 设置入口、模型和实例 |
| `/agy use <provider_id>` | 切换当前会话 |
| `/agy status`、`/agy doctor` | 加载状态、无生成自检 |
| `/agy cost`、`/agy quota [refresh]` | 本地成本统计、官方额度 |
| `/agy usage [30&#124;90&#124;365]` | 每日用量摘要，默认 90 天，附最近 28 天文本热力图 |

需插件启用且宿主已分发该消息。非管理员裸命令或已注册子命令只收到 `FORBIDDEN`。`setup/status.command_scope_warning` 只检查默认配置的插件范围，会话独立配置由管理员核对。
