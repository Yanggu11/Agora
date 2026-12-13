import json
from backend.core.runtime import ProbeError, classify, command
from .stream import stream, usage


async def inspect(binary, cwd):
    out, _ = await command([binary, "--setting-sources", "", "auth", "status", "--json"], cwd,
                           accept_failure=True)
    data = json.loads(out)
    if not data.get("loggedIn"):
        raise ProbeError("AUTH_REQUIRED")
    if data.get("authMethod") != "claude.ai" or data.get("apiProvider") != "firstParty":
        raise ProbeError("SUBSCRIPTION_UNVERIFIED")
    return {"auth": "claude.ai", "plan": data.get("subscriptionType")}


def decode(obj):
    kind = obj.get("type")
    if kind == "system" and obj.get("subtype") == "init":
        if obj.get("tools") or obj.get("mcp_servers"):
            raise ProbeError("TOOLS_ENABLED")
        yield "session", obj["session_id"]
        yield "model", obj.get("model")
    elif kind == "stream_event":
        event = obj["event"]
        if event.get("content_block", {}).get("type") == "tool_use":
            raise ProbeError("UNEXPECTED_TOOL_REQUEST")
        delta = event.get("delta", {})
        if delta.get("type") == "text_delta":
            yield "text_delta", delta["text"]
    elif kind == "rate_limit_event" and obj.get("rate_limit_info", {}).get("status") == "rejected":
        raise ProbeError("RATE_LIMITED")
    elif kind == "result":
        if obj.get("is_error") or obj.get("subtype") != "success":
            raise ProbeError(classify(obj))
        yield "fallback", obj.get("result")
        yield "usage_report", usage(obj.get("usage") or {})
        yield "turn_completed", None
    elif kind == "error":
        raise ProbeError(classify(obj))


def generate(binary, cwd, model, prompt, session=None):
    args = [binary, "-p", "--model", model, "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--tools", "", "--no-chrome", "--strict-mcp-config",
            "--setting-sources", "", "--settings", '{"disableAllHooks":true,"forceLoginMethod":"claudeai"}',
            "--permission-mode", "dontAsk", "--disable-slash-commands",
            "--system-prompt", "Answer briefly without tools."]
    if session:
        args += ["--resume", session]
    return stream(args, cwd, prompt.encode(), decode, session)
