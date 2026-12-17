# 兼容补丁登记与退役条件

> 插件版本和宿主范围见 [metadata.yaml](../metadata.yaml)。AstrBot 4.30.0 已完成官方 runner/manager 源码契约核对、阶段性适配、staging 冒烟与生产实机验收（2026-12-02：`shanghai` 升级 4.30.0 官方镜像 + 插件 0.10.0，插件加载、host_compat、CLI 检测 `passed`、WebUI 与消息发送由维护者验收通过），宿主范围已放宽到 `>=4.29.4,<4.31`。真实 iframe 完整交互矩阵等其余边界见下。退役前固定宿主、CLI、模型、复现和基线 SHA，按[测试规范](testing.md)核验。

## 宿主/上游定点兼容

| 编号/位置 | 具体边界 | 保留理由 | 退役或调整的证据门槛 |
| --- | --- | --- | --- |
| #14 `system_prompt.py::filter_host_capabilities` | 仅过滤已知 AstrBot 4.29.4/4.30 的失实“本地电脑能力”独立行或可验证完整块；未知结构保留 | 宿主声明超出当前受限工具范围的本机能力；原报告曾独立复现内容相关 429 | 宿主真实提供可协商的能力合同，或目标版本不再注入该声明；与原宿主 system 做字节级差异回归，再按宿主版本逐步删除 |
| #19 `system_prompt.py::_rewrite_safe_mode_rules` | 仅匹配完整 Safe Mode 规则列表内的第 4 条，将 `style/role-play` 等义改成 `style and role-play`，保留规则与语义 | 4.29.4 真实样本出现无明细 429，定点改写在记录的实机链路恢复 | 上游规则文本/服务策略稳定修复；以新旧真实模板和合成规则测试证明无误删、无回归，再撤销 |
| 4.29.4 `host_compat.py` | 仅拦截本 Provider 触发的交付后 fallback/retry，其他 Provider 自身的运行原样透传。#45 通过 runner 步数和 signal 识别无工具收尾 | 宿主 runner 异常处理可能重复生成，甚至重复有副作用工具 | 目标 AstrBot 版本原生保证不重放；须核对该版本真实 runner 的备用 Provider 调用数，并回归正常收尾、超时恢复与拒绝旧结果 |
| 4.30 `host_compat.py` / `routing.py` | 按每轮实际候选切换 `tool_schema_mode`、`req.func_tool` 与临时 `session_id`；结束清理按本次 `_abort_signal` 匹配；读取 4.30 的 `agent.runtime=astrbot`、两参数路由解析和 `request.conversation.cid` | 4.30 runner 可取消并重启同一步，混合备用链会中途切换 Provider；旧逻辑会在原生候选上残留 ACP schema，或在 steering 后误清后续 run | 目标版本原生按候选提供 schema 与独立 run 身份；用真实 runner/manager 回归混合链、steering、工具回填与结束清理后，再按版本拆分或退役 |
| #56 `host_compat.py` / `provider.py` | ACP 请求每步调用宿主计数器，按当前消息估算压缩所需的上下文占用。ACP 累计用量由插件监控与 `/agy cost` 提供 | 4.29.4 将 `LLMResponse.usage.total` 同时用于统计和上下文压缩，累计工具轮用量会让短会话反复压缩 | 核对目标宿主能分开记录用量和上下文，并验证旧会话、工具结果和切换 Provider 后的压缩判断 |
| #33 / #107 `host_turn.py` / `media.py` / `messages.py` | 仅从预期回放排除已确认的当前用户临时文本和图片。对象或字典缺标记时，按原始附加块顺序精确匹配 | AstrBot 4.29.4 至 4.30.5 序列化消息时可能丢失私有标记，持久化时仍会丢弃临时块 | 宿主向 Provider 保留临时标记或直接提供持久化视图，并通过临时图文、真实编辑、工具回填回归后，可移除附加块匹配 |
| #58 `messages.py` / `transport.py` / `turn_runner.py` | 历史、工具交换和瞬态上下文的 JSON 包装体将斜杠编码为 `\u002f`。发送前在纯文本中的内置及当前会话通告的命令斜杠后插入 `\u200b`，宿主消息与指纹保持原值。含斜杠的首轮最多等待 250 ms 接收通告，超时使用内置命令名单 | `agy acp` 1.5.20 扫描整个 prompt，且无 `--disable-slash-commands` 参数 | 官方 CLI 提供显式禁用参数，或确认其仅解析显式命令。用真实 CLI 验证历史、工具结果、附加文本与复用轮后可退役 |
| #7 `notices.py` / `errors.py` | 对 CLI 的跨分片重试提示做有界识别，避免把容量告警当正文并做保守分类 | 上游错误不总有稳定结构化字段；用户曾遇到 `API error (attempt N)` 进入回答 | CLI/ACP 提供可靠的结构化错误，且真实告警/部分正文场景全部通过回归；不能仅凭单条日志删除 |
| #63 `process.py` / `probe.py` / `sessions.py` / `onboarding.py` / `quota.py` | 用已解析路径和文件元数据识别 CLI 替换；检测过程交叉核对版本和帮助，新会话使用当前 CLI，旧报告、权限提示、目录/档位和额度失效；额度探测按 CLI 版本分流 `agy usage --json`（≥ 1.5.22）与兼容 `/usage`（1.5.17～1.5.21） | 官方 CLI 可原子更新，版本、帮助和 ACP 结果属于各自的进程；元数据不一致时不能沿用旧证据，且 ACP 尚无原生额度协议 | 官方提供可绑定本次进程的版本及受协商能力、可确认的 ACP 原生额度接口后，再分别退役探测和门槛；仍需验证更新竞态和在用会话不受影响 |
| #94 `quota.py` | 额度桶缺少 `reset_time` 时投影为 `null` | 官方 `agy usage --json` 可省略重置时间 | 以官方稳定的数据契约和实际返回样本核对缺省、空值及有时间戳的额度桶 |
| Windows #8/#9/#22 `paths.py` / `process.py` / `windows_job.py` | 长路径、进程树清理与 Python 3.12+ 关闭顺序兼容 | 平台和运行时差异客观存在 | 分平台证明旧路径不再需要；不能从 Ubuntu 绿灯推断 Windows 不需要 |

## 协议适配及安全不变量（不可按“临时补丁”直接删除）

| 位置 | 必须维持的契约 |
| --- | --- |
| #12 `transport.py` / `tool_turn.py` | 只允许当前活跃 prompt 中已观测、匹配的 MCP 调用获得一次性许可；宿主审批、工具身份、预算和结果回填继续生效。内置工具按[当前策略](api.md#工具策略)单独处理，固定拒绝项保持拒绝 |
| #91 / #93 `tool_snapshot.py` / `tools.py` / `transport.py` | 直调与懒加载共用分层权限。CLI 转发的空参数在执行入口按空对象校验。选择性提前加载只影响活动工具清单的声明。以官方 CLI 的实际调用形式核验两条路径。[实测记录](testing.md#v0130-宿主工具与额度回归) |
| #13 `tool_schema.py` / `tool_snapshot.py` / `tools.py` | Gemini wire schema 和宿主原始 schema 分离，模型侧补充兼容字段不应收窄宿主可接受参数；原始参数继续由宿主执行前校验 |
| #80 `tool_turn.py` / `tools.py` | 同轮可收窄工具清单，但剩余工具定义与权限上下文必须一致；允许已审计结果回填，已移除工具不得再交接或执行，不能在本轮重新加入 |
| #24 / #95 / #101 `messages.py` / `media.py` | 当前附件始终完整校验。历史图片按规范哈希比对，复用时可跳过同会话已验证且未变化的图片解码。重建时仅在轮数、数量、字节和超时预算内附加重新校验通过的本地或内嵌图片。其余保留哈希占位，历史链接不发起下载。 |
| #101 `sessions.py` | 模型目录探测不得淘汰聊天或绕开并发上限。聊天握手可唤醒等待者，最后一个等待者退出后取消探测。登录状态或 CLI 身份变化后不复用旧目录。 |
| `failure_guard.py` / `telemetry.py` | 限流/配额冷却与候选 429 遥测是本地防雪崩和观测机制；`content_429_candidate` **不证明**上游 429 的根因 |
| `media.py` | 图片 CRC、大小、目录和 SSRF 校验是输入安全边界，不能为了兼容截图或解决预检而绕开 |
| PR #87 [process.py](../agy_provider/process.py) | CLI 各用途按白名单构造环境。Windows 各用途保留 `SYSTEMROOT`、`USERPROFILE`、`APPDATA` 等系统和用户配置目录，键名不区分大小写并统一为大写。macOS 的登录、会话与额度查询保留 `__CF_USER_TEXT_ENCODING`，Linux 的相应用途保留 `XDG_RUNTIME_DIR`、`DBUS_SESSION_BUS_ADDRESS` 及 `DISPLAY`、`WAYLAND_DISPLAY`、`XAUTHORITY`。`probe` 不显式传入这些 POSIX 认证变量。 |

## 仍需关注的验证边界

- **历史图片预算** 从 v0.14.0 开始支持有界回放。v0.15.0 的复用和重建已在 Linux 容器验证。原生 Windows 缺少安全读取本地路径所需的文件接口，设置 `media_roots` 也无法启用。见[实机验收](testing.md#v0150-长对话与会话诊断验收)。
- **4.30 其余实机边界**。正式版 `b6dfe22` 与 beta.2 `6ee16ac` 的 manager 文件相同；正式版 runner `step()` 优先读取 `LLMResponse.context_token_usage`，工具图片回填增加 `tool_result_index` 和 `_turn_continuation`。2026-12-02 已完成官方 4.30.0 镜像 staging 冒烟与 `shanghai` 生产升级实机验收（插件 0.10.0 加载、host_compat、CLI 检测与消息发送），宿主范围放宽到 `>=4.29.4,<4.31`。真实 iframe 完整交互矩阵、QQ 端到端工具链、长期高并发与生产延迟分布仍待对应实机证据。
- **v0.12.0 子进程环境**。`shanghai` 的 Linux 生产容器通过真实 webchat 冒烟。Windows 矩阵与 macOS 合成测试覆盖环境映射。macOS 启动器可自行生成默认 CF 用户编码，测试核对插件传入的值。Windows 的 Job Object、`taskkill` 与 macOS 钥匙串仍待实机验收。见[v0.12.0 验收](testing.md#v0120-cli-子进程环境隔离验收)。
- 新版可能让旧补丁不再触发；应先用诊断或测试记录命中率与真实模板，再逐项退役，不要一次性全删。

见[无工具收尾与超时恢复](architecture.md#无工具收尾与超时恢复)和[故障定位索引](troubleshooting.md#故障定位索引)。
