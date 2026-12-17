# 变更记录

记录各版本面向用户的功能、修复、兼容性及升级须知。开发过程与测试详情可查阅对应 PR、Issue 和 Actions 历史。

## 0.15.4（2026-12-17）

### 中文

- **修复 AstrBot 4.30.x 下临时用户内容导致每轮会话重建的问题。** 当其他插件通过 `extra_user_content_parts` 为当前轮注入临时文本或图片时，宿主在传递或重建消息过程中可能丢失临时标记，使插件误判历史被改写、每轮重建原生会话并失去缓存复用。现在插件会精确核对并还原临时标记、将其排除在历史回放比对之外，恢复会话复用与缓存命中；存在歧义时仍保守触发重建，不误删真实用户输入。[#107](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/107)

**升级说明**

- 继续支持 AstrBot `>=4.29.4,<4.31` 和 Python 3.11+。更新后重载插件即可，现有配置、实例和默认权限保持不变；本次没有新增配置项。
- 如需回退，保留配置和数据目录，重新安装 [v0.15.3](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.3) 并重载插件。

### English

- **Fix per-turn session rebuilds triggered by temporary user content on AstrBot 4.30.x.** When other plugins inject temporary text or images into the current turn via `extra_user_content_parts`, the host may lose the temporary markers while serializing or rebuilding messages, causing the plugin to treat the conversation as rewritten, rebuild the native session every turn, and lose cache reuse. The plugin now matches and restores those temporary markers accurately so they are excluded from history replay checks, restoring session reuse and cache hits while staying conservative whenever content is ambiguous to avoid dropping real user input. [#107](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/107)

**Upgrading**

- AstrBot `>=4.29.4,<4.31` and Python 3.11+ remain supported. Reload the plugin after updating. Existing settings, instances and default permissions carry over; no new configuration options were added.
- To roll back, keep your configuration and data directories, reinstall [v0.15.3](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.3) and reload the plugin.

## 0.15.3（2026-12-16）

### 中文

- **修复 Windows 系统钥匙串登录时账号额度闪烁后消失的问题。** Windows 上官方 CLI 使用系统钥匙串保存登录凭据、本地不存在 `antigravity-oauth-token` 文件时，手动或自动刷新额度成功后，缓存此前会被立即清空，导致监控页额度卡片短暂显示后又回到查询中。现在在 Windows 上缺少该文件时会按当前用户与配置目录缓存成功查询到的额度（最长 60 秒）；如果在插件外切换了钥匙串账号，可手动点一次「刷新额度」立即更新。[#105](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/105)

**升级说明**

- 继续支持 AstrBot `>=4.29.4,<4.31` 和 Python 3.11+。更新后重载插件即可，现有配置、实例和默认权限保持不变；本次没有新增配置项。
- 如需回退，保留配置和数据目录，重新安装 [v0.15.2](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.2) 并重载插件。

### English

- **Fix Windows keyring quota disappearing right after refresh.** When the official CLI stores credentials in the Windows system keyring and the local `antigravity-oauth-token` file is absent, successful quota refreshes previously cleared the cache immediately, causing the monitor quota card to vanish within a second. Missing token files on Windows now retain successful quota snapshots per user profile for up to 60 seconds; if you switch accounts in the keyring outside the plugin, click Refresh Quota to update immediately. [#105](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/105)

**Upgrading**

- AstrBot `>=4.29.4,<4.31` and Python 3.11+ remain supported. Reload the plugin after updating. Existing settings, instances and default permissions carry over; no new configuration options were added.
- To roll back, keep your configuration and data directories, reinstall [v0.15.2](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.2) and reload the plugin.

## 0.15.2（2026-12-13）

### 中文

- **地区限制错误不再混入正文。** agy 返回 `⚠ FAILED_PRECONDITION (code 400): User location is not supported...` 时，插件现在将其识别为 `REGION`，停止自动重试并提示检查网络出口地区；尚未交付任何内容时，仍允许 AstrBot 切换到备用模型。[#104](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/104)
- **账号风险保护。** 识别 `Verification Required`、账号停用/限制和违规提示后立即停止自动重试；账号级限制不会触发备用模型重放，避免在多个实例间重复请求。`QUOTA`、`RATE_LIMIT`、`REGION`、`POLICY` 按实例和模型短暂冷却，排队中的请求会在真正启动 CLI 前再次检查，工具续轮不被冷却打断。
- **首次使用风险确认。** 在 WebUI 首次创建或启用 ACP 实例前，会展示 Google 官方条款、账号限制风险和个人使用建议，需要主动勾选确认；确认状态只保存在插件数据目录的说明版本与 UTC 时间，不关联账号身份。选择「稍后」可从页顶横幅重新打开，已有实例继续聊天。
- **脱敏诊断增强。** 「诊断报告」新增近 24 小时请求量、按小时分布、CLI 重试档位、快速中止、账号风险信号以及并发/排队概况，便于区分本地重试、宿主 fallback 与上游限制。报告仍不包含凭据、账号标识或聊天内容。
- 插件提供本地节流、明确受限后的自动重试拦截和脱敏诊断，但无法保证账号不被限流、限制或停用；请遵守官方条款并优先使用本人账号自用。

**升级说明**

- 继续支持 AstrBot `>=4.29.4,<4.31` 和 Python 3.11+。更新后重载插件即可，现有配置、实例和默认权限保持不变；本次没有新增配置项。
- 风险确认只在首次创建或启用实例时出现，已有实例不需要重新确认。
- 如需回退，保留配置和数据目录，重新安装 [v0.15.1](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.1) 并重载插件。

### English

- **Region errors no longer leak into replies.** When agy reports `⚠ FAILED_PRECONDITION (code 400): User location is not supported...`, the plugin classifies it as `REGION`, stops automatic retries and points to the network exit region. If nothing has been delivered yet, AstrBot can still fall back to another model. [#104](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/104)
- **Account-risk protection.** `Verification Required`, account suspension/restriction and policy-violation notices stop automatic retries immediately. Account-level restrictions do not replay against fallback providers. `QUOTA`, `RATE_LIMIT`, `REGION` and `POLICY` failures cool down per instance and model; queued requests re-check before starting the CLI, while tool continuations are not blocked by the cooldown.
- **First-use risk acknowledgement.** Before the first ACP instance is created or enabled in WebUI, the plugin shows Google's official terms, account-limit risks and personal-use guidance and requires an explicit confirmation. Only the notice version and UTC time are stored in the plugin data directory; no account identity is recorded. Choosing Later reopens it from the top banner, and existing instances keep working.
- **Redacted diagnostics.** The diagnostic report now includes 24-hour request counts, hourly distribution, CLI retry levels, fast aborts, account-risk signals and concurrency/queue state, making it easier to tell local retries, host fallback and upstream limits apart. Credentials, account identifiers and chat content remain excluded.
- The plugin adds local throttling, stops automatic retries after explicit restrictions and provides redacted diagnostics, but cannot guarantee that an account will not be throttled, restricted or suspended. Follow the official terms and prefer personal use with your own account.

**Upgrading**

- AstrBot `>=4.29.4,<4.31` and Python 3.11+ remain supported. Reload the plugin after updating. Existing settings, instances and default permissions carry over; no new configuration options were added.
- The risk acknowledgement appears only when creating or enabling an instance for the first time. Existing instances do not need to acknowledge it again.
- To roll back, keep your configuration and data directories, reinstall [v0.15.1](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.15.1) and reload the plugin.

## 0.15.1（2026-12-13）

### 中文

- 修复 AstrBot 4.30 下工具图片预览标签被误拒的问题。工具图片超出预览限制时，AstrBot 会在标签后附加拼图或缩放说明；插件此前会把这类合法返图判为「工具图片消息未通过原始格式校验」，导致后续追问中断。现在按宿主的实际格式接受这些标签，不符合规范的文本仍会被拒绝。感谢 @rainy-rice-moon 提供实现和回归测试。[#103](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/103)

### English

- Fixed valid tool-image preview labels being rejected on AstrBot 4.30. When a tool image exceeds the preview limit, AstrBot appends a montage or resize note to the image label. The plugin previously rejected these valid continuations as a tool-history format mismatch, breaking follow-up turns. These labels are now accepted in the host's actual formats, and non-conforming text is still rejected. Thanks to @rainy-rice-moon for the implementation and regression tests. [#103](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/103)

## 0.15.0（2026-12-12）

### 中文

- **长对话更稳定。** 查询模型列表优先复用最近 5 分钟的握手结果，不再挤掉已有聊天会话。争用最后一个并发名额时聊天优先。模型列表若提示 `BUSY`，稍后刷新即可。
- **图片追问减少重复解码。** 在同一会话里追问时，已校验且未变化的历史图片可跳过重复解码。重建会话时，插件会重新校验实际需要回放的图片。历史图片链接不会被重复下载。
- **上下文预算更准确。** `history_bytes` 按最终发送的 UTF-8 文本计算，包含斜杠命令转义、图片标注和临时上下文。空间不足时先裁剪最早的完整历史轮次。当前输入和必需内容仍超限时，会在发送前提示 `INPUT_LIMIT`。
- **更容易排查会话重建。** 「运行监控」显示反复重建的主要原因和调整建议。调用明细分别列出本轮输入、历史回放和临时上下文的字节数。修复了首轮输入也被计入回放的问题。旧记录缺失的分项显示为未知。
- **按实例查看工具能力。** 在「工具权限」中选择模型实例，即可核对图片输入、AstrBot MCP 工具、CLI 联网搜索和文本读取的配置。预览与全局策略分开展示，配置尚未同步时显示未知。

**升级说明**

- 继续支持 AstrBot `>=4.29.4,<4.31` 和 Python 3.11+。更新后重载插件即可，现有配置和默认权限保持不变。
- 原生 Windows 仍不支持本地图片路径。「环境与认证」会提示改用内嵌 PNG/JPEG 或可访问的图片链接。
- 如需回退，请保留配置和数据目录，重新安装 [v0.14.0](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.14.0) 并重载插件。

### English

- **More reliable long conversations.** Model lookups reuse handshake results for up to five minutes and no longer evict chat sessions. Chats take priority when the last concurrency slot is in use. If a model refresh returns `BUSY`, try again later.
- **Less image processing on follow-ups.** A reused session can skip decoding unchanged images it has already validated. When rebuilding, the plugin revalidates the images selected for replay. It never downloads historical image URLs again.
- **More accurate context limits.** `history_bytes` now counts the final UTF-8 text, including slash command escaping, image labels and transient context. The oldest complete turns are dropped first. If required content still exceeds the limit, the plugin reports `INPUT_LIMIT` before sending the request.
- **Clearer session diagnostics.** Monitoring highlights recurring causes of session rebuilds and suggests adjustments. Turn details show separate byte counts for current input, history replay and transient context. First-turn input no longer counts as replay. Missing breakdowns in older records appear as unknown.
- **Per-instance capability preview.** Select a model instance in Tool permissions to check image input, AstrBot MCP tools, CLI web search and text file access. The preview appears separately from global policy and shows unknown when settings are out of sync.

**Upgrading**

- AstrBot `>=4.29.4,<4.31` and Python 3.11+ remain supported. Reload the plugin after updating. Existing settings and default permissions carry over.
- Native Windows still cannot use local image paths. Environment & sign-in suggests inline PNG/JPEG or an accessible image URL instead.
- To roll back, keep your configuration and data directories, reinstall [v0.14.0](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/tag/v0.14.0) and reload the plugin.

## 0.14.0（2026-12-09）

### 中文

- 启用图片输入后，重建会话可在预算内附上近期历史用户消息的图片。默认保留最近 2 轮，设为 0 时历史图片仅保留哈希占位。历史链接不会重新下载，历史文本优先保留。感谢 @maolbsMd 提供实现和回归测试。[#95](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/95)
- CLI 落盘的 MCP 工具图片继续受默认拒绝的文件读取策略保护。

### English

- With image input enabled, rebuilt sessions can replay images from recent user messages when the budget allows. The default window is two turns. Set it to 0 to keep only image hashes in replayed history. Historical URLs are never downloaded, and text history takes priority. Thanks to @maolbsMd for the implementation and regression tests. [#95](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/95)
- The default-deny file-read policy continues to protect MCP images saved to disk by the CLI.

## 0.13.3（2026-12-09）

### 中文

- 空闲会话回收时间上限提高到 86400 秒（24 小时），历史重放字节预算上限提高到 180224 字节（176 KiB）。默认值仍为 600 秒和 160000 字节。历史上限依据 AGY CLI 实测选定，以降低大请求丢失尾部输入的风险。
- 大历史重放按完整的最近轮次裁剪，减少组装时的重复序列化。感谢 @lq-259 在 #96 提出的优化建议。

### English

- Raised the idle session eviction limit to 86400 seconds (24 hours) and the history replay budget limit to 180224 bytes (176 KiB). The defaults remain 600 seconds and 160000 bytes. The replay cap is based on AGY CLI tests to reduce the risk of losing text at the end of large requests.
- Large replays retain complete recent turns and spend less time re-serializing history. Thanks to @lq-259 for the suggestion in #96.

## 0.13.2（2026-12-09）

### 中文

- 将 v0.13.1 修订包中的 AstrBot 日志兼容、HTTPS 图片下载和官方 CLI 安装指引更新纳入正式版本。

### English

- Packages the AstrBot logging compatibility fix, HTTPS image download protection, and updated official CLI installation guidance from the revised v0.13.1 archive as a formal release.

## 0.13.1（2026-12-09）

### 中文

- 修复 AstrBot 插件市场审核指出的日志兼容问题。模型档位和额度诊断统一使用 AstrBot 日志接口。
- 下载 HTTPS 图片时拒绝跳转到明文 HTTP。
- 设置页的 CLI 安装指引改为 Google 官方文档链接。

### English

- Fixed the logging compatibility issue flagged by the AstrBot plugin marketplace. Model effort and quota diagnostics now use AstrBot's logger throughout.
- HTTPS image downloads now reject redirects to unencrypted HTTP.
- The setup page now links to Google's official CLI installation guide.

## 0.13.0（2026-12-09）

### 中文

- 修复新版 AGY CLI 下 AstrBot 宿主工具调用失败的问题。
- 支持按需提前加载指定 MCP 工具的完整参数表。已在 AGY CLI 1.5.26 验证。
- 修复新版 AGY CLI 在额度尚未使用时无法显示额度信息的问题。

兼容 AstrBot `>=4.29.4,<4.31`，无需迁移配置。

感谢 @maolbsMd 修复宿主工具调用、@Luke-lujunxian 增加选择性加载，以及 @rainy-rice-moon 修复额度显示。 [#91](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/91) · [#93](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/93) · [#94](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/94)

### English

- Fixed AstrBot host tool calls failing with newer AGY CLI versions.
- You can now choose which MCP tools load their full parameter definitions up front. Verified with AGY CLI 1.5.26.
- Fixed missing quota information in newer AGY CLI versions when no quota has been used.

Compatible with AstrBot `>=4.29.4,<4.31`. No configuration migration is required.

Thanks to @maolbsMd for fixing host tool calls, @Luke-lujunxian for adding selective loading, and @rainy-rice-moon for fixing the quota display. [#91](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/91) · [#93](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/93) · [#94](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/94)

## 0.12.1（2026-12-08）

- 修复带 `-low`、`-medium`、`-high`、`-xhigh` 思考后缀的模型变体无法添加的问题（[#89](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/89)）
- 模型管理新增 `xhigh`（极高）档位，实际可用档位由官方 CLI 和所选模型决定
- 兼容已有模型变体配置，改进模型与档位校验及重复实例识别

兼容 AstrBot `>=4.29.4,<4.31`，无需手动迁移配置。感谢 @monbed 提供详细反馈和根因分析

## 0.12.0（2026-12-05）

- 加强官方 CLI 的运行环境隔离，避免将无关的宿主环境变量和凭据传给 CLI
- 保留继承代理、自定义代理及直连三种模式，支持认证代理和自定义 CA
- 修复环境变量并发变更导致的启动异常，避免异常版本输出泄露到诊断信息
- **升级说明**：无需数据迁移，可回退至 v0.11.1；企业认证代理、自签 CA 和 Windows/macOS 实机兼容性仍有待确认

## 0.11.1（2026-12-05）

- AGY CLI 1.5.22 及以上改用官方 `agy usage --json` 查询额度，1.5.17–1.5.21 仍使用旧版 `/usage`
- 监控页支持每 60、120 或 300 秒自动刷新额度，离开页面时暂停，额度重置后自动复查，临时失败后自动恢复
- 改进额度查询来源、过期数据、未登录及未知额度的展示，刷新时不再闪烁
- 自动识别声明类型错误的 PNG/JPEG 图片，按实际格式发送
- 修复工具调用过程中取消对话后并发名额未释放的问题

兼容 AstrBot `>=4.29.4,<4.31`、Python 3.11+，无需数据迁移，可回退至 v0.11.0

感谢 @rainy-rice-moon 提供图片兼容性和工具生命周期修复（[#84](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/84)、[#85](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/85)）

## 0.11.0（2026-12-04）

- ACP 面板新增中英文切换，首次跟随浏览器，记住手动选择
- AstrBot 插件设置跟随宿主语言，脱敏诊断报告跟随面板语言
- 新增英文 README 和英文 Bug Report 表单
- 无需迁移配置，不改变 ACP/MCP 协议或模型路由

## 0.10.3（2026-12-03）

- 修复部分 AstrBot 插件（如 `meme_manager`）在工具执行后缩减工具列表，导致续轮报 `TOOL_CONTEXT` 的问题（[#80](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/80)）
- 已移除的工具不再继续执行，新增或更改工具仍受原有权限和防重放校验约束

## 0.10.2（2026-12-02）

- 扩展工具 JSON Schema 兼容性，支持 `pattern`、`format`、条件校验及更多数组、对象约束，改善复杂 MCP 工具的注册与参数校验（[#77](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/77)）
- 加强正则表达式资源消耗防护，保持宿主原始参数校验和安全限制，不开放高风险或不受支持的关键字
- 改进工具跳过诊断，提供脱敏原因及受限字段位置

## 0.10.1（2026-12-02）

- 修复大型工具集在生成前被拒绝的问题，插件工具声明预算提高至 256 个工具、176 KiB UTF-8 序列化大小（[#74](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/74)）
- 超预算时明确显示超限维度及数值；未生成正文或交接工具的预检失败仍可使用备用模型
- 上限是插件声明预算，不代表所有上游模型均能接受相同规模的工具集

## 0.10.0（2026-12-02）

- 正式适配 AstrBot 4.30.0，支持范围扩展至 `>=4.29.4,<4.31`
- 修复并发工具续轮、会话池排队、取消清理和资源回收问题，增强 ACP/MCP 防重放保护
- 修复模型切换、默认模型及配置漂移问题，避免重载后意外切换模型
- CLI 更新后自动刷新能力、模型目录、思考档位及额度缓存；手动复检不发送模型请求
- 加强认证文件、代理凭据、统计数据及工具调用的安全边界
- 改进用量统计的未知值和不完整数据提示，修复面板并发刷新、旧弹窗状态及窄屏交互
- 新增单会话脱敏诊断及空闲会话重建功能，不删除聊天历史、不重放工具、不打断活跃会话

**升级说明**：无需数据迁移，可回退至 v0.9.6；4.30.0 正式版当时仅完成 staging 与维护者验收，尚无长期生产运行结论

相关改动见 [#63](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/63)

## 0.9.6（2026-12-02）

- 改进 CLI 执行权限诊断，区分缺少执行权限、启动被拒绝和路径访问失败，不自动修改权限或删除备份
- 更准确地区分 OAuth 认证、TLS 和网络错误，临时连接失败时保留额度旧快照
- 修复 CLI 被替换后仍使用旧能力缓存的问题，新会话会重新核对 CLI

无需数据迁移，可回退至 v0.9.5

## 0.9.5（2026-12-01）

- 改善并发排队、会话取消、停机与资源回收，减少残留进程和资源占用
- 修复 ACP 与原生模型混合备用链中的工具声明、会话身份及续轮兼容问题
- 初步适配 AstrBot 4.30 beta 内部接口，正式支持范围仍为 `>=4.29.4,<4.30`
- 修正深色主题每日用量热力图的配色与对比度
- 新增一键复制脱敏诊断报告及 Bug Report 模板，不额外触发模型或额度请求

无需数据迁移，可回退至 v0.9.4

## 0.9.4（2026-11-30）

- 优化额度查询，连续刷新复用 CLI 版本探测结果，CLI 替换后重新检测（[#60](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/60)）
- 改进代理、网络、TLS 及查询失败阶段的诊断，临时目录清理失败不再覆盖实际额度结果
- 新增管理员命令 `/agy quota refresh`，可跳过额度缓存和失败冷却；并发刷新仍合并

无需数据迁移，可回退至 v0.9.3

## 0.9.3（2026-11-30）

- 修复聊天历史、工具结果、记忆和注入文本中的 `/learn`、`/compact`、`/plan` 等斜杠命令被 CLI 意外执行，导致回复偏离或重复的问题（[#58](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/58)）
- 自动识别会话公布的斜杠命令，保留常规 URL 与带目录前缀的路径

**已知限制**：以命令名开头的路径（如 `/plan.txt`）可能包含零宽字符，CLI 对此类路径的处理尚不明确；模型也可能原样复述带零宽字符的命令

无需数据迁移，可回退至 v0.9.2

## 0.9.2（2026-11-29）

- 修复 ACP 累计 Token 用量导致 AstrBot 4.29.4 短会话反复触发上下文压缩的问题（[#56](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/56)）
- 压缩判断改按当前消息和工具结果重新估算，非 ACP 模型不受影响
- **使用说明**：AstrBot 4.29.4 原生统计可能缺少 ACP 用量，仍可通过插件监控和 `/agy cost` 查看；旧会话无需清理或迁移

## 0.9.1（2026-11-28）

- 纯聊天、自检与无工具路径改用默认 Agent，不再使用自定义聊天 Agent，以避免上游自定义 Agent 的 4 倍额度消耗规则（[#52](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/52)）
- 保留人设与无工具权限限制，改进 `minimal` 模式不受支持时的自检与提示
- 原生工具权限仍按 CLI 能力和插件设置限制；精确额度倍率以官方规则和账号实际消耗为准

无需数据迁移，可回退至 v0.9.0

## 0.9.0（2026-11-28）

- 修复工具返回图片后续轮报 `TOOL_HISTORY`、错误切换备用模型的问题（[#48](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/48)）
- 支持通过 MCP 向声明图片能力的 CLI 传递工具返回图片，否则仅发送文字标注
- 优化每日用量热力图悬停与月份标签，新增近 24 小时历史调用记录，支持筛选、分页和展开详情
- **升级须知**：`media_roots` 需包含宿主落盘图片目录（Docker 默认 `/AstrBot/data/temp`），否则本地图片可能触发 `IMAGE_PATH`（[#50](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/50)）

无需数据迁移，可回退至 v0.8.6

## 0.8.6（2026-11-27）

- 修复工具执行超时后，合法迟到结果无法继续生成的问题（[#45](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/45)）
- 修复 AstrBot 4.29.4 达到最大工具步数后，无工具收尾请求误报 `TOOL_CONTEXT` 的问题
- 过期、改写、重复或跨运行的工具回填仍会被拒绝
- **已知限制**：部分情况下宿主仍可能在插件禁止 fallback 后切换备用模型，原因当时尚未明确，见[排障说明](docs/troubleshooting.md)

## 0.8.5（2026-11-26）

- 进入监控页、页面恢复或登录完成时按需刷新额度，复用 60 秒缓存，不进行常驻额度轮询（[#43](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/43)）
- 近 24 小时监控明细支持跨重载恢复，保存脱敏统计，不保存聊天正文、凭据或工具参数
- 旧版未落盘的历史明细无法补回；可回退至 v0.8.4 并保留配置与统计文件

## 0.8.4（2026-11-26）

- 新增独立工具权限页，可管理原生文件读取与实验性网页搜索；网页搜索关闭时的事后拦截存在 CLI 能力限制
- 运行监控新增官方账号额度、每日用量热力图及模型/指标筛选
- 精简私聊管理员命令输出，优化配置引导和监控状态展示
- Linux CLI 1.5.17/1.5.18 支持受限 `read_file`，纯内置工具模式不再启动多余 MCP 桥；目录与检索等会退化为 shell 的工具仍拒绝
- 其他平台及较新 CLI 的原生工具能力以实际检测为准，详见 [原生工具调查](docs/issue41-builtin-tools-probe.md)

## 0.8.3（2026-11-25）

- WebUI 重构为三标签页，新增添加与编辑模型弹窗、全局默认模型摘要及路由异常提示
- 优化模型与思考档位选择，避免后台轮询覆盖正在编辑的配置
- 支持单实例或批量修复配置漂移，停用或删除默认模型前检查引用并提供迁移确认
- 修复默认模型状态与实际路由不一致的问题（[#36](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/36)）

## 0.8.2（2026-11-25）

- 修复 AstrBot 持久化历史时移除临时用户文本，导致后续轮次误报 `history_rewrite` 并重建会话的问题（[#33](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/33)）
- 临时文本仍正常发给模型，真实用户编辑仍触发会话重建

## 0.8.1（2026-11-24）

- 更新监控面板可视化设计，增加环形统计、会话池分段条、上下文进度和 Token/耗时图表
- 保留 v0.8.0 的后端功能、宿主主题和响应式布局
- 高级实例操作可通过宿主原生模型管理完成，后端 API 保留；插件分发无需 Node.js
- 可回退至 v0.8.0

## 0.8.0（2026-11-24）

- 重构 Dashboard，采用宿主 Bridge、本地资源与响应式界面
- 改善模型路由、默认模型保存、停用和删除前的引用检查
- 历史图片改用占位与指纹，不再占用当前附件预算；保留当前附件顺序
- 优化失败分类及脱敏失败记录，已输出正文或交接工具的请求不自动重放
- **兼容性**：AstrBot `>=4.29.4,<4.30`、Python 3.11+；分发包含静态资源，无需 Node.js。建议备份配置后升级，可回退至 v0.7.5

## 0.7.5（正式发布，2026-11-22）

- 修复 AstrBot 设置面板复制按钮失效、Google 授权链接难以复制的问题（[#28](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/28)）
- 支持剪贴板降级与手动复制，授权链接可尝试在新标签页打开
- 后台刷新不再打断文本选择、监控展开和滚动位置，失败自动退避
- 新增自动/浅色/深色主题切换及持久化，优化窄屏布局、错误提示和可读性
- **已知限制**：浏览器禁用剪贴板接口或移除旧版复制接口时需手动复制，个别浏览器可能额外提示剪贴板权限

## 0.7.4（正式发布，2026-11-19）

- 修复会话重建时历史图片被重复作为当前附件发送，造成额外视觉 Token 消耗或模型误判的问题（[#24](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/24)）
- **已知限制**：重建后如需模型重新查看旧图细节，请重新发送；历史图片仍可能因源文件失效或累计媒体预算触发预检错误
- Webchat 本地图片需将附件目录加入 `media_roots`，避免后续追问报 `IMAGE_PATH`

## 0.7.3（正式发布，2026-11-18）

- 修复 Python 3.12+ 工具桥关闭时的死锁及 Windows 进程退出后目录清理失败（[#22](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/22)）
- 改善同会话并发排队和工具结果归属，避免误取消其他请求
- 扩展 Gemini 复合及数组 Schema 兼容性
- 改善 macOS/iOS/Windows 截图及索引色 PNG 的兼容性
- 优化 CLI 探测、长历史裁剪与磁盘读取，增加残留临时目录清理
- 精简安装包内容，补充图片配置提示；上游模型容量不足仍可能导致超时或使用备用模型

## 0.7.2（正式发布，2026-11-17）

- 修复 AstrBot 4.29.4 Safe Mode 特定措辞与上游 429 错误相关的问题（[#19](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/19)）
- 仅调整已知规则中的措辞，保留原有安全规则和语义，不扩大到未知提示词
- 该改动不代表已确认 Google 内部错误机制，也不能解决所有额度、网络或限流错误

## 0.7.1（正式发布，2026-11-17）

- 完善 Agent 文档、安装排障说明与兼容范围提示，支持范围仍为 AstrBot `>=4.29.4,<4.30`
- 完成仓库历史敏感信息清理及 v0.6.0/v0.6.1 安装包替换；受影响历史 tag 的目标提交已变更，旧克隆需重新同步
- 统一插件版本标识。本版基于 0.7.0，后者未被插件市场收录且 Release 与 tag 已撤回，以 0.7.1 重新发布

## 0.7.0（正式发布，2026-11-17）

- 改善 AstrBot 本地能力声明的兼容处理，以及可能与提示内容相关的上游 429 诊断；候选诊断不能证明上游根因
- 重构 WebUI 监控，新增实时概览、详细统计和高级诊断分层
- 精简认证和模型配置文案，优化窄屏、深色主题及折叠交互
- 缺失统计显示为未知，不伪造用量；监控仍仅管理员可读
- **发布说明**：该版本后来撤回，由 v0.7.1 重新发布

## 0.6.1（正式发布，2026-11-16）

- 修复原生工具被拒绝后空回复的错误分类（#11），该改动不能修复 CLI 未返回拒绝结果本身
- 加强 MCP 工具权限与调用归属校验（#12），感谢 Hazukimaki 的参考补丁
- 修复数字、对象及嵌套数组等合法工具参数被错误拒绝的问题（#13）
- 调整 AstrBot 4.29.4 不适用的本地电脑能力声明（#14），上游 429 根因尚不明确
- 限流风暴后可能停留在备用模型的问题（#10）不在本版修复范围内

## 0.6.0（正式发布，2026-11-15）

- 分离上下文占用和计费用量，支持识别可能的上下文压缩并在下一轮重建会话
- 改进额度、限流、容量不足及认证错误分类，避免已有正文或工具调用被自动重放
- 新增 `agy_customizations_mode`（默认 inherit），minimal 仍为受 CLI 能力限制的选项
- `/agy cost` 增加上下文、压缩及分组统计
- 加强 Windows 工具桥认证、进程树托管和取消清理；修复 Unicode 工具结果及明确 quota 错误分类
- 改善 doctor 和设置页的 CLI 能力及运行状态展示，CLI 更新仍由管理员手动操作

**升级说明**：覆盖升级即可，新配置自动补默认值；回滚时整目录替换并清理 `__pycache__`。限流风暴后可能停留在备用模型直至重启（#10）

## 0.5.3（正式发布）

- 修复 Windows 深路径下首轮聊天报 `FileNotFoundError` 的问题（#8），无需开启 LongPathsEnabled
- Windows 会话路径改用扩展长度路径；若 CLI 对 `\\?\` 前缀处理异常，请附 `agy --version` 反馈
- 覆盖升级即可，无需配置迁移，Linux/Docker 行为不变

## 0.5.2（正式发布）

- 统一运行时日志使用 AstrBot 日志记录器，符合插件市场日志要求；无功能、配置或协议行为变更
- 覆盖升级即可，无需配置迁移；依赖宿主 logger 的模块须在 AstrBot 进程内导入，独立 probe 和 MCP bridge 入口不受影响

## 0.5.1（正式发布）

本版合并 0.5.0 功能线与 0.4.4 修复线，两者未单独发布，v0.4.3 用户可直接升级

- 新增严格/结构化会话复用模式，默认 strict；结构化模式依赖宿主可信上下文数据，缺失时自动退回 strict
- 新增聊天/工具调用分流及 `/agy cost` 消耗、缓存、会话复用统计，不额外发起模型请求
- 增加重复空回复抑制、额度冷却和恢复探测，不自动重放工具操作
- 修复模型保存后不显示（#4，部分）、非法配置无法恢复（#5）、微信 JPEG 被误判无效（#6）及上游重试告警泄漏到聊天（#7）

**升级说明**：AstrBot `>=4.29.4,<4.30`、Python 3.11+，需安装并登录官方 CLI；工具默认关闭，历史预算默认 160000 字节，新实例默认 inherit。连通性测试仍进行真实生成，可能耗时 40–80 秒（#4）

## 0.5.0（开发分支，未单独发布；已并入 0.5.1）

- 开发分支，未单独发布，已合并至 v0.5.1
- 会话复用、聊天/工具分流、`/agy cost` 及失败抑制等变更见 v0.5.1

## 0.4.4（修复分支，未单独发布；已并入 0.5.1）

- 修复分支，未单独发布，已合并至 v0.5.1
- 配置自愈、JPEG 兼容、重试告警过滤与模型来源绑定等变更见 v0.5.1

## 0.4.3

- 修复上游 503 容量不足重试告警被当作聊天正文发送的问题
- 只有告警而没有正文时，交由 AstrBot 按额度错误处理和切换备用模型，不再直接展示告警原文

## 0.4.2

- 重构设置面板为极简双栏布局，适配移动端及宿主浅色/深色主题
- 侧栏入口由「首次设置」更名为「Antigravity ACP」
- 精简面板提示与折叠内容，保留检测、登录、思考档位、模型保存及诊断功能

## 0.4.1

- 改善 CLI 路径及 Docker 运行环境提示，区分显式路径无效与默认搜索未找到
- 新增进程启动退出、旧包装脚本、解释器缺失等错误分类，提供脱敏失败阶段和退出码
- 避免背景告警掩盖真实认证或协议错误，显式路径无效时不自动回退到其他 CLI

## 0.4.0

- 新增原生「首次设置」面板，支持环境检测、官方 CLI 登录、模型及思考档位选择、保存与设为默认
- 新增后台无生成检测及管理员 `/agy setup`、`/agy use <provider_id>` 命令
- 支持在管理页面完成官方授权、取消与超时处理，不读取或自行刷新 OAuth token
- 补充 Windows CLI 搜索路径和系统钥匙串认证回退
- 改进模型保存失败重试、认证桥错误、流式网络异常及限流分类

## 0.3.3

- 插件 ID 改为 `sl251/astrbot_plugin_antigravity_acp`，同步更新安装路径及会话数据目录
- 新旧插件共用 `agy_acp` 模型提供商类型，安装新版前请先停用旧插件，并参照 README 迁移配置

## 0.3.2

- 统一 runner 兼容层使用 AstrBot 日志记录器，符合插件市场日志要求

## 0.3.1

- 项目更名为 AstrBot Antigravity ACP，更新显示名及安装链接，保留原插件 ID

## 0.3.0

- 精简面向插件市场的仓库内容，运行时代码及配置与 0.2.0 一致
- 补充上游版权及许可致谢

## 0.2.0

- 新增默认启用的官方 token 文件认证桥，支持关闭以恢复纯隔离
- 新增继承、自定义及直连代理模式，不修改宿主全局环境
- 新增管理员 `/agy doctor` 无生成自检，改进认证、代理、TLS、网络及 CLI 启动错误提示
- 完善安装、模型配置、认证桥和 Docker 文档
- **兼容性**：AstrBot `>=4.29.4,<4.30`，无新增第三方运行依赖；工具和图片默认关闭
- **已知限制**：凭据并发刷新及 Windows/macOS 认证行为仍不明确，建议同一账号避免 CLI 与插件并发高频使用

## 0.1.0

- 初始版本，支持官方 AGY CLI ACP stdio Gemini Provider、模型目录、文本/流式/多轮对话及思考档位
- 支持隔离会话、进程池、默认关闭的宿主工具桥及 PNG/JPEG 图片输入
- 支持取消、重载、进程树回收及错误脱敏；认证由部署侧处理，尚无通用认证桥和插件级代理配置
