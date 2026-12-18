# AstrBot Antigravity ACP

[简体中文](README.md) | English

Connect AstrBot to the official Google Antigravity CLI (`agy`) over ACP. The plugin uses the account signed in to the local CLI and does not require a separate API key, reverse proxy, or third-party relay.

[Latest release](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/latest) · [Changelog](CHANGELOG.md) · [Troubleshooting (Chinese)](docs/troubleshooting.md)

<p align="center">
  <img src="docs/assets/dashboard-en.png" width="100%" alt="Antigravity ACP dashboard in English, showing the environment and sign-in tab" />
</p>

<sub>English dashboard preview with sample data.</sub>

## What it does

- Connects to the official `agy acp` process over stdio and uses the models available to your signed-in account. Supports thinking effort, images sent directly by a user, and host-managed MCP tools.
- Provides a dashboard for provider setup, session monitoring and controlled rebuilds, account quota (with visibility-aware auto-refresh on CLI ≥ 1.5.22), and local usage history. There is no Node.js build step for deployment.
- Keeps the CLI's built-in terminal, write-file and browser tools disabled. Other built-in tools are denied by default. With the built-in tool switch enabled, Linux CLI `1.5.17`, `1.5.18` and `1.6.0` support one-time `read_file` access to a top-level `.txt` in the isolated workspace. Experimental `search_web` has a separate setting. Ordinary chats retain the configured read and search restrictions. See [tool permissions](docs/api.md#工具策略).

**Experimental administrator access** carries the system privileges of the CLI process. Use an isolated environment and trusted private chats. Enable `enable_tools`, enter exact unified message origins in `admin_builtin_sessions` (for example `["qq:FriendMessage:12345"]`), then reload. Clear the list and reload to disable. Wildcards are rejected. Both the current AstrBot administrator role and a matching session are required. Chat-only mode, disabled tools, background wakeups and direct provider calls do not qualify.

This grants access to all registered native tools exposed by the CLI over ACP, including shell, file access, browser, subagents and workflows. It overrides ordinary read and search restrictions and automatically approves matching one-time permission requests. Some actions may run before notification. A dedicated workspace does not confine system access. Shared history and external content can influence tool calls. Interactive slash commands remain unavailable.

This is not a way to share a subscription, rotate accounts, bypass quotas, or impersonate a first-party client. The official CLI owns authentication; AstrBot controls approvals for its own tools.

## Account risks and usage limits

Google permits third-party integrations through supported ACP interfaces. Your account may still face verification, throttling, restrictions or suspension. Read the [official terms](https://antigravity.google/terms) and [FAQ](https://antigravity.google/docs/faq/). Use only your own account for personal use. Respect quotas, keep credentials private and avoid high-frequency requests or abusive automation. If asked to verify your account or notified of a restriction, stop retrying and check the official client.

**Read and acknowledge the notice in WebUI before first creating or enabling an instance.** If you choose Later, reopen it from the banner. Existing instances can continue chatting. The plugin limits requests locally, stops automatic retries on explicit restrictions and provides redacted diagnostics. It cannot guarantee that your account will remain unrestricted or avoid suspension. See [diagnostics for appeals (Chinese)](docs/security-hygiene.md#账号风险限流与申诉诊断) and [community reports in #62](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/62).

## Quick start

**Requirements:** AstrBot `>=4.29.4,<4.31`, Python 3.11+, and the official Antigravity CLI on the machine or container that runs AstrBot.

1. Install the [official CLI](https://antigravity.google/docs/getting-started) as the same OS user that runs AstrBot. Run `agy --version` and `agy acp --help` to confirm it is reachable. Windows requires the native `agy.exe`, not a `.cmd` or `.bat` wrapper. The plugin does not install or update the CLI for you.
2. Upload the plugin package from the [latest release](https://github.com/sl251/astrbot_plugin_antigravity_acp/releases/latest) via AstrBot's plugin manager, then reload the plugin. You can also [install from source](README.md#quick-start).
3. Open **Antigravity ACP → Initial setup** in AstrBot WebUI, or send `/agy setup` as an administrator. Use the language selector for English if needed. In **Environment & sign-in**, check the environment and complete official browser sign-in. If prompted for a callback code, paste it in the panel, never in a public chat. Under **Models**, choose **Add model**, select an available model, choose an effort and instance mode, then save. **Chat only** is a good first choice. Set the instance as the global default if you want AstrBot to route new chats to it.

**Upgrading to [v0.15.4](CHANGELOG.md#01542026-12-17)** keeps your existing settings. Reload the plugin and send `/agy status` to check the version. Open Monitoring for session rebuilds and turn details, or go to Tool permissions → Instance capabilities to check a specific model.

### Configuration notes

- **Proxy**: Set the plugin's `proxy_mode=custom` and `proxy_url` if the CLI cannot reach Google directly. This affects the AGY subprocess only. In Docker, use a proxy address reachable **from the container**, not the host's loopback address.
- **Tools and images**: Enable `enable_tools` / `enable_images` here **and** `tool_use` / `image` on the AstrBot provider, then reload the plugin. The instance setting `agy_tools_mode` accepts `chat`, `tools`, and `inherit`.
- **Instance capabilities** in Tool permissions shows the loaded settings for one model instance. Global tool policy applies across tool-enabled instances. Even with web search disabled, the CLI may send a request before the plugin observes the call ([#100](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/100)).
- **Local attachments** require platform support. On native Windows, use inline PNG/JPEG or an accessible image URL. Setting `media_roots` cannot enable local paths there. In Linux containers, add the actual image directory (usually `/AstrBot/data/temp`) to `media_roots` and reload.

With tools enabled, list host tool names in `eager_mcp_tools` to load their full parameter definitions up front, or use `*` for all tools. Reload the plugin to apply the change. An empty list uses the CLI default. Selective loading was verified with AGY CLI 1.5.26.

To keep idle sessions longer or replay more history when rebuilding a session, adjust these options in AstrBot's Antigravity ACP plugin configuration, then save and reload the plugin.

| Setting | Range | Default |
| :--- | :--- | :--- |
| Idle session eviction time (`idle_ttl`) | 30–86400 seconds (up to 24 hours) | 600 seconds |
| History replay byte budget (`history_bytes`) | 4096–180224 bytes (up to 176 KiB) | 160000 bytes |
| History image window (`keep_recent_image_turns`) | 0–8 turns | 2 turns |

New chats can evict idle sessions when the pool is full. Model lookups reuse a handshake result for up to five minutes. If a refresh has no free slot, it can return `BUSY` to preserve existing chats.

`history_bytes` limits the final UTF-8 text, including command escaping, history wrappers, image labels and transient context. Rebuilds prioritize the current input and recent complete turns. Required text that exceeds the budget returns `INPUT_LIMIT`. The cap is based on testing with AGY CLI 1.5.27, where larger requests lost text at the end. Larger replays can take longer and increase model input. The available context depends on the CLI and selected model.

With image input enabled, a rebuilt session can replay local or inline images from the last N prior user messages. Text-only user messages also count toward the window. Images attached to tool results follow the tool continuation rules. Set the window to `0` to keep only image hashes in replayed history. The plugin never downloads historical URLs. Historical images have separate count, byte, and total time budgets. They are attached only if their labels fit after text history is selected. An unchanged, previously validated image can skip decoding on session reuse. Rebuilds revalidate the images selected for replay.

Monitoring highlights recurring causes of session rebuilds. Turn details split prompt text into current input, history replay and transient context.

> An environment allowlist passes user and runtime paths, proxy settings, and CA paths to the official CLI. Login, ACP, and quota checks also receive platform authentication context. The CLI receives the complete URL for authenticated proxies. In Docker, use a proxy and CA paths accessible inside the container. See [subprocess environment isolation](docs/security-hygiene.md#cli-子进程环境隔离) for details.

## Administrator commands

| Command | What it does |
| --- | --- |
| `/agy setup` | Open the dashboard |
| `/agy models` | List configured instances |
| `/agy use <provider_id>` | Switch the current chat to an instance |
| `/agy doctor`, `/agy status` | Check the runtime or show loaded instances |
| `/agy cost` | Show 24-hour token, reuse and session-pool statistics |
| `/agy quota [refresh]` | Read account quota from the official CLI; `refresh` bypasses the quota cache and retry cooldown |
| `/agy usage [30\|90\|365]` | Read local usage and the text heatmap |
| `/agy`, `/agy help` | Show command help |

## Troubleshooting and limits

- A `429` by itself is not proof of a ban. If the upstream client reports a clear account restriction, stop using the integration and check the official guidance.
- `REGION` stops automatic retries for that turn; the host can still fall back if no content has been delivered. Account-level restrictions do not trigger fallback replay. See [account risk, cooldowns and diagnostics](docs/security-hygiene.md#账号风险限流与申诉诊断).
- On Windows, when the CLI uses the system keyring and no token file is present, successful quota snapshots can be retained for up to 60 seconds per user and config directory. Refresh quota manually after switching accounts outside the plugin. [#105](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/105)
- On AstrBot 4.30.x, v0.15.4 verifies and restores temporary text and image markers from `extra_user_content_parts`. Actual history edits and ambiguous matches can still trigger rebuilds. See [session reuse troubleshooting](docs/troubleshooting.md#会话复用与历史重写).
- The environment check, sign-in, model-catalog refresh, and controlled session rebuild do not generate a model response. AstrBot's provider connectivity test does and may consume quota.
- Account quota uses the official standalone `agy usage --json` subcommand on CLI ≥ 1.5.22 (with compatibility preserved for legacy `-p "/usage"` on 1.5.17–1.5.21), rather than an ACP method. When `agy usage` is supported, the monitoring tab enables visibility-aware auto-refresh by default (60s / 120s / 300s configurable; pauses when hidden or off-tab) and performs a single check when a quota reset countdown elapses. There is no background polling when no dashboard view is open. The local usage heatmap is not your Google account allowance.
- The plugin supports MCP image results and validates tool continuations with image attachments. The CLI may save MCP images as local files. Native file-read restrictions still apply to those files, so the model may be unable to see the image. Images sent directly by users follow a separate path. Since v0.15.1, valid AstrBot 4.30 montage or resize preview labels are accepted; images must still match the original tool result. [#103](https://github.com/sl251/astrbot_plugin_antigravity_acp/pull/103) · [#78](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/78)
- If a tool disappears after use and the next turn returns `TOOL_CONTEXT`, update to v0.10.3 or newer. A completed result can be forwarded without allowing the removed tool to run again. Other cases are in the [troubleshooting guide](docs/troubleshooting.md#tool_context-after-tool).

<details>
<summary>More troubleshooting: image paths, tool timeouts, history and commands</summary>

- `IMAGE_PATH`: check the platform and allowed image directories. Native Windows does not enable local paths via `media_roots`.
- `TOOL_STALE` / `TOOL_TIMEOUT`: a late result that matches the original run and history prefix can be summarized once without rerunning the tool. See [late tool results](docs/troubleshooting.md#宿主工具执行超时后的回填).
- `history_rewrite`: check recent edits or summaries and compare consecutive turns in Monitoring. A genuine history edit still rebuilds the session.
- For repeated `429` errors with local Computer Use enabled, try disabling it briefly as a comparison, not as a general fix. See [429 troubleshooting](docs/troubleshooting.md#rate_limit--quota-与-14).
- If generated replies trigger host slash commands, see the known boundaries in [v0.9.3](CHANGELOG.md#0932026-11-30).
- If QQ treats `/agy cost` as ordinary chat, enable `astrbot_plugin_antigravity_acp` in the AstrBot profile actually used by that chat and try again.

</details>

For a bug report, open **Environment & sign-in → Advanced diagnostics** and copy the redacted report. Use the [English bug report form](https://github.com/sl251/astrbot_plugin_antigravity_acp/issues/new?template=bug_report_en.yml) and review the report before submitting. Do not post credentials, authorization codes, or private logs. The report headings follow the plugin dashboard language; diagnostic field names and error codes stay unchanged. The host configuration follows AstrBot's own interface language, independently of the plugin dashboard.

Independent project, not affiliated with Google. [MIT License](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
