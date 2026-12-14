"""Offline ACP fixture. Never connects to a service or accesses credentials."""

import json
import os
import sys
import time

# Windows 上 Python 默认 cp1252 会污染插件写入的 UTF-8 JSON-RPC：试验夹具强制 UTF-8。
for _stream in (sys.stdin, sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, OSError, ValueError):
        pass

scenario = sys.argv[1]
variant_models = ("gemini-3.8-flash", "gemini-4-hydrogen")
variant_efforts = ("low", "medium", "high", "xhigh")
model = variant_models[0] if scenario == "variant-catalog" else "gemini-test"
effort = "low"
prompt_seq = 0
_test_log = os.environ.get("AGY_TEST_LOG")


def record(event, **fields):
    if not _test_log:
        return
    with open(_test_log, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"event": event, **fields}) + "\n")


def config():
    models = [
        {"value": "gemini-test", "name": "Gemini Test"},
        {"value": "opaque-id", "name": "Gemini Other"},
        {"value": "other", "name": "Not supported"},
    ]
    efforts = ("low", "high") if model == "gemini-test" else ("medium",)
    if scenario == "variant-catalog":
        models = [{"value": value, "name": value} for value in variant_models]
        efforts = variant_efforts if model == variant_models[1] else variant_efforts[:-1]
    return {
        "configOptions": [
            {
                "id": "model",
                "currentValue": model,
                "options": models,
            },
            {
                "id": "thought_level",
                "currentValue": effort,
                "options": [
                    {"value": value, "name": value}
                    for value in efforts
                ],
            },
        ]
    }


def active_scenario():
    path = os.environ.get("AGY_SCENARIO_FILE")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            text = fh.read().strip()
        if text:
            return text
    return scenario


def send(obj):
    print(json.dumps({"jsonrpc": "2.0", **obj}), flush=True)


def advertise_commands(session_id, *names):
    send({"method": "session/update", "params": {
        "sessionId": session_id,
        "update": {
            "sessionUpdate": "available_commands_update",
            "availableCommands": [{"name": name} for name in names],
        },
    }})


for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if "id" not in request:
        if method == "session/cancel":
            record("cancel")
        continue
    result = {}
    if method == "initialize":
        record("init", argv=sys.argv[1:])
        if scenario in {"startup-exit", "startup-zero", "wrapper-exit", "network-exit"}:
            message = {
                "startup-exit": "Deployment script stopped FAKE-PRIVATE /private/test",
                "startup-zero": "Deployment script stopped FAKE-PRIVATE",
                "wrapper-exit": "Refusing auth bridge outside AGY plugin session directory FAKE-PRIVATE",
                "network-exit": "DNS resolution failed FAKE-PRIVATE",
            }[scenario]
            for char in message:
                sys.stderr.write(char)
                sys.stderr.flush()
            raise SystemExit(0 if scenario == "startup-zero" else 23)
        if scenario in {"wrapper-warning", "auth-with-wrapper-warning"}:
            print(
                "Refusing auth bridge outside AGY plugin session directory FAKE-PRIVATE",
                file=sys.stderr,
                flush=True,
            )
        if scenario == "hang":
            time.sleep(60)
        result = {
            "protocolVersion": 1,
            "agentCapabilities": {
                "promptCapabilities": {
                    "image": scenario != "no-image",
                    "private": "must-not-publish",
                }
            },
        }
    elif method == "session/new":
        record("new")
        if scenario == "post-init-exit":
            raise SystemExit(23)
        if scenario in {"auth", "auth-with-wrapper-warning", "refresh-tls", "refresh-denied", "policy-on-open"}:
            message = {
                "policy-on-open": "Account suspended",
                "refresh-tls": "Could not refresh credential: [SSL: UNEXPECTED_EOF_WHILE_READING]",
                "refresh-denied": 'Could not refresh credential: OAuth response {"error":"invalid_grant"}',
            }.get(scenario, "Authentication required")
            send(
                {
                    "id": request["id"],
                    "error": {
                        "code": -32000,
                        "message": message + " FAKE-PRIVATE /private/test",
                    },
                }
            )
            continue
        result = {"sessionId": "fake-session", **config()}
        if scenario == "variant-catalog":
            result["models"] = {
                "currentModelId": f"{model}-{effort}",
                "availableModels": [
                    {"modelId": f"{variant_models[1]}-{level}"} for level in variant_efforts
                ],
            }
        if scenario == "no-models":
            result = {"sessionId": "fake-session"}
        if scenario == "slash-commands":
            advertise_commands("fake-session", " /Review.Topic ")
            advertise_commands("other-session", "other-command")
    elif method == "session/set_config_option":
        option, value = request["params"]["configId"], request["params"]["value"]
        if scenario == "variant-catalog":
            record("config", option=option, value=value)
        if option == "model":
            if scenario != "variant-catalog" or value in variant_models:
                model = value
        else:
            effort = value
        if scenario == "slash-commands":
            advertise_commands("fake-session", "/custom:refresh")
            advertise_commands("other-session", "other-command")
        result = config()
    elif method == "session/prompt":
        prompt_seq += 1
        blocks = request.get("params", {}).get("prompt", [])
        record(
            "prompt",
            seq=prompt_seq,
            texts=[b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"],
            block_types=[b.get("type") for b in blocks if isinstance(b, dict)],
        )
        cur = active_scenario()
        if cur == "admin-native":
            call = {"toolCallId": f"native-{prompt_seq}", "name": "invoke_subagent",
                    "status": "pending", "rawInput": {"task": "synthetic"}}
            send({"method": "session/update", "params": {"sessionId": "fake-session",
                  "update": {**call, "sessionUpdate": "tool_call"}}})
            send({"id": 712, "method": "session/request_permission", "params": {
                "sessionId": "fake-session", "toolCall": call,
                "options": [{"kind": "allow_always", "optionId": "always"},
                            {"kind": "allow_once", "optionId": "once"}]}})
            decision = json.loads(next(sys.stdin))["result"]["outcome"]
            if decision != {"outcome": "selected", "optionId": "once"}:
                raise SystemExit(24)
            send({"method": "session/update", "params": {"sessionId": "fake-session",
                  "update": {"sessionUpdate": "tool_call_update", "toolCallId": call["toolCallId"],
                             "status": "completed"}}})
        if cur in {"builtin-search", "builtin-search-over-budget"}:
            for index in range(2 if cur == "builtin-search-over-budget" else 1):
                call = {"toolCallId": f"search-{prompt_seq}-{index}", "name": "search_web", "kind": "search"}
                args = {"query": "synthetic query"}
                send({"method": "session/update", "params": {"sessionId": "fake-session", "update": {
                    **call, "sessionUpdate": "tool_call", "status": "in_progress", "rawInput": args, "args": args}}})
                send({"method": "session/update", "params": {"sessionId": "fake-session", "update": {
                    **call, "sessionUpdate": "tool_call_update", "status": "completed"}}})
            if cur == "builtin-search-over-budget":
                continue  # Await cancellation after the second notification.
        if cur in {"builtin-denied", "partial-builtin-denied"}:
            if cur == "partial-builtin-denied":
                send({"method": "session/update", "params": {"sessionId": "fake-session", "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "prefix"}}}})
                time.sleep(0.05)
            send({"method": "session/update", "params": {"sessionId": "fake-session", "update": {
                "sessionUpdate": "tool_call", "toolCallId": "search-1", "name": "search_web",
                "status": "in_progress"}}})
            continue
        if cur in {
            "content-429", "content-429-quota", "content-429-retry-info",
            "content-429-after-text", "content-429-multiline",
        }:
            def text_update(text):
                send({"method": "session/update", "params": {
                    "sessionId": "fake-session", "update": {
                        "sessionUpdate": "agent_message_chunk",
                        "content": {"type": "text", "text": text},
                    }}})

            if cur == "content-429-after-text":
                text_update("partial answer\n")
                time.sleep(0.05)
            diagnostic = "RESOURCE_EXHAUSTED: Resource has been exhausted (e.g. check quota)."
            if cur == "content-429-quota":
                diagnostic = "RESOURCE_EXHAUSTED: Daily quota exceeded"
            elif cur == "content-429-retry-info":
                diagnostic += ' RetryInfo {"retryDelay":"30s"}'
            elif cur == "content-429-multiline":
                diagnostic = (
                    "request failed: Post\n"
                    '"https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": '
                    "RESOURCE_EXHAUSTED (code 429): Resource has been exhausted (e.g. check quota)."
                )
            text_update(f"⚠ API error (attempt 1): {diagnostic}\n")
            # Attempt 2 arrives character by character: existing strong-rate
            # fast-fail may fire before this notice's trailing detail arrives.
            for char in f"⚠ API error (attempt 2): {diagnostic}\n":
                text_update(char)
            # No terminal response: failures must abort rather than succeed on
            # a fixture-generated RPC error.
            continue
        if cur in {"context-drop", "context-grow", "strong-quota", "strong-auth", "strong-rate", "partial-fatal"}:
            def update(value):
                send({"method": "session/update", "params": {
                    "sessionId": "fake-session", "update": value}})

            if cur.startswith("context-"):
                for used in (100000, 20000 if cur == "context-drop" else 110000):
                    update({"sessionUpdate": "usage_update", "used": used, "size": 200000})
                update({"sessionUpdate": "agent_message_chunk", "content": {
                    "type": "text", "text": "complete answer"}})
                send({"id": request["id"], "result": {"stopReason": "end_turn"}})
            else:
                update({"sessionUpdate": "usage_update", "usage": {"inputTokens": 150, "outputTokens": 1}})
                if cur == "partial-fatal":
                    update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "partial answer\n"}})
                    time.sleep(0.05)
                error = {"strong-quota": "Daily quota exhausted", "strong-auth": "401 UNAUTHENTICATED",
                         "partial-fatal": "Daily quota exhausted", "strong-rate": "429 RESOURCE_EXHAUSTED"}[cur]
                for attempt in range(1, 3 if cur == "strong-rate" else 2):
                    for char in f"⚠ API error (attempt {attempt}): {error}\n":
                        update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": char}})
                # Deliberately withhold prompt response. The next input must be
                # session/cancel, proving cancellation works after reader failure.
            continue
        if cur == "probe":
            send(
                {
                    "id": request["id"],
                    "error": {
                        "code": -32000,
                        "message": "Probe sent a forbidden prompt",
                    },
                }
            )
            continue
        if cur == "error-with-usage":
            send(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "fake-session",
                        "update": {
                            "sessionUpdate": "usage_update",
                            "usage": {
                                "inputTokens": 650,
                                "cachedReadTokens": 100,
                                "outputTokens": 5,
                            },
                        },
                    },
                }
            )
            send(
                {
                    "id": request["id"],
                    "error": {
                        "code": -32000,
                        "message": "Upstream service unavailable",
                        "data": {
                            "usage": {
                                "inputTokens": 650,
                                "cachedReadTokens": 100,
                                "outputTokens": 5,
                            }
                        },
                    },
                }
            )
            continue
        if scenario in {
            "terminal-policy",
            "terminal-policy-failed",
            "terminal-verification",
            "terminal-region",
            "terminal-region-after-text",
            "retry-quota-only",
            "retry-eof-only",
            "retry-then-answer",
            "retry-multiline-eof-only",
            "retry-post-eof-only",
            "retry-stream-interrupted-only",
            "retry-multiline-then-answer",
            "retry-eof-terminal",
        }:
            region = "⚠ FAILED_PRECONDITION (code 400): User location is not supported for the API use."
            chunks = {
                "terminal-policy-failed": ("⚠ Account disabled",),
                "terminal-policy": ("\r\n⚠", "\ufe0f Your account has been ", "disabled."),
                "terminal-verification": ("⚠ Verifi", "cation Required"),
                "terminal-region": ("\n" + region,),
                "terminal-region-after-text": ("partial answer\n", region),
                "retry-quota-only": (
                    "⚠ API error (attempt 1): UNAVAILABLE ",
                    "(code 503): No capacity available for model gemini-2.5-pro on the server\n",
                    "⚠️ API error (attempt 2): UNAVAILABLE (code 503): No capacity available for model gemini-2.5-pro on the server",
                ),
                "retry-eof-only": (
                    "⚠ API error (attempt 1):",
                    " stream error: unexpected EOF\n",
                ),
                "retry-then-answer": (
                    "⚠️ API error (attempt 1): unexpected EOF\n",
                    "真实回复内容",
                ),
                "retry-multiline-eof-only": (
                    "⚠ API error (attempt 1): request failed: Post\n",
                    '"https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": unexpected EOF\n',
                ),
                "retry-post-eof-only": (
                    '\n⚠ API error (attempt 1): request failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": EOF\n',
                ),
                "retry-stream-interrupted-only": (
                    "\n⚠ The stream was interrupted. Please continue the task you were working on.\n",
                ),
                "retry-multiline-then-answer": (
                    "⚠ API error (attempt 1): request failed: Post\n",
                    '"https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": unexpected EOF\n',
                    "真实回复内容",
                ),
                "retry-eof-terminal": (
                    '\n⚠ API error (attempt 1): request failed: Post "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": EOF\n',
                    "⚠ Agent execution terminated due to error.\n",
                ),
            }[scenario]
            for text in chunks:
                send(
                    {
                        "method": "session/update",
                        "params": {
                            "sessionId": "fake-session",
                            "update": {
                                "sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": text},
                            },
                        },
                    }
                )
            stop = "failed" if scenario == "terminal-policy-failed" else "end_turn"
            send({"id": request["id"], "result": {"stopReason": stop}})
            continue
        if cur == "quota-error":
            send(
                {
                    "id": request["id"],
                    "error": {
                        "code": -32000,
                        "message": "Resource has been exhausted (quota). Retry after 12s.",
                        "data": {
                            "retryAfter": 12,
                            "usage": {"inputTokens": 200, "outputTokens": 0},
                        },
                    },
                }
            )
            continue
        if cur == "empty":
            send(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "fake-session",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "   \n  "},
                        },
                    },
                }
            )
            result = {
                "stopReason": "end_turn",
                "usage": {"inputTokens": 500, "outputTokens": 0},
            }
        elif cur == "usage":
            send(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "fake-session",
                        "update": {
                            "sessionUpdate": "usage_update",
                            "usage": {
                                "inputTokens": 1000,
                                "cachedReadTokens": 400,
                                "outputTokens": 20,
                            },
                        },
                    },
                }
            )
            for kind, text in (
                ("agent_thought_chunk", "fake reasoning"),
                ("agent_message_chunk", "fake answer"),
            ):
                send(
                    {
                        "method": "session/update",
                        "params": {
                            "sessionId": "fake-session",
                            "update": {
                                "sessionUpdate": kind,
                                "content": {"type": "text", "text": text},
                            },
                        },
                    }
                )
            result = {
                "stopReason": "end_turn",
                "usage": {
                    "inputTokens": 1200,
                    "cachedReadTokens": 800,
                    "outputTokens": 42,
                },
            }
        elif cur == "no-cache-usage":
            send(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "fake-session",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "fake answer"},
                        },
                    },
                }
            )
            result = {
                "stopReason": "end_turn",
                "usage": {"inputTokens": 300, "outputTokens": 15},
            }
        else:
            echo = cur in {"echo", "no-image", "slash-commands", "slash-commands-late", "variant-catalog"}
            answer = f"reply:{prompt_seq}" if echo else "fake answer"
            for kind, text in (
                ("agent_thought_chunk", "fake reasoning"),
                ("agent_message_chunk", answer),
            ):
                send(
                    {
                        "method": "session/update",
                        "params": {
                            "sessionId": "fake-session",
                            "update": {
                                "sessionUpdate": kind,
                                "content": {"type": "text", "text": text},
                            },
                        },
                    }
                )
            result = {"stopReason": "end_turn"}
    else:
        send(
            {
                "id": request["id"],
                "error": {"code": -32601, "message": "method not found"},
            }
        )
        continue
    send({"id": request["id"], "result": result})
    if method == "session/new" and scenario == "slash-commands-late":
        time.sleep(0.05)
        advertise_commands("fake-session", " /Review.Topic ")
