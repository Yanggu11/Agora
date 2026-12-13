"""Codex app-server stdio, experimental protocol. No access to auth files."""
import json
from backend.core.runtime import ProbeError, classify, read_event, write_event, process


class RPC:
    def __init__(self, p, err):
        self.p, self.err = p, err
        self.seq = 0
        self.pending = []

    async def receive(self):
        obj = await read_event(self.p, self.err)
        if "id" in obj and "method" in obj:
            await write_event(self.p, {"id": obj["id"], "error": {"code": -32601, "message": "Disabled"}})
            raise ProbeError("UNEXPECTED_TOOL_REQUEST")
        return obj

    async def call(self, method, **params):
        self.seq += 1
        await write_event(self.p, dict(id=self.seq, method=method, params=params))
        while True:
            obj = await self.receive()
            if obj.get("id") == self.seq:
                if "error" in obj:
                    raise ProbeError(classify(obj["error"]))
                return obj["result"]
            if obj.get("method") and method == "turn/start":
                if len(self.pending) >= 128:
                    raise ProbeError("OUTPUT_LIMIT")
                self.pending.append(obj)

    async def init(self):
        await self.call("initialize", clientInfo={"name": "agora", "title": "Agora", "version": "0.1.0"},
                        capabilities={"experimentalApi": True})
        await write_event(self.p, {"method": "initialized", "params": {}})


def args(binary, cwd):
    cmd = [binary, "app-server", "--stdio", "-c", 'web_search="disabled"',
           "-c", "sqlite_home=" + json.dumps(str(cwd)), "-c", 'model_provider="openai"']
    for feature in ("shell_tool", "apps", "plugins", "multi_agent", "hooks", "memories", "shell_snapshot",
                    "daemon_auto_start", "daemon_updates", "mcp_connection_sharing", "unbounded_connection_retries"):
        cmd += ["--disable", feature]
    return cmd


async def inspect(binary, cwd, isolated):
    async with process(args(binary, cwd), cwd, isolate_codex=isolated) as (p, err):
        rpc = RPC(p, err)
        await rpc.init()
        account = (await rpc.call("account/read", refreshToken=False)).get("account") or {}
        models = (await rpc.call("model/list", limit=50))["data"]
        return {"auth": account.get("type"), "models": [m["model"] for m in models if not m.get("hidden")],
                "default": next((m["model"] for m in models if m.get("isDefault")), None)}


def decode(obj, thread, turn):
    method, data = obj.get("method"), obj.get("params", {})
    if data.get("threadId") != thread or data.get("turnId", turn) != turn:
        return
    if method == "item/agentMessage/delta":
        return "text_delta", data["delta"]
    if method == "thread/tokenUsage/updated":
        last = data["tokenUsage"]["last"]
        return "usage_report", {"input": last.get("inputTokens"), "output": last.get("outputTokens"),
                                "cached": last.get("cachedInputTokens")}
    if method == "item/started" and data["item"]["type"] not in (
        "userMessage", "agentMessage", "reasoning", "plan", "contextCompaction"
    ):
        raise ProbeError("UNEXPECTED_TOOL_REQUEST")
    if method == "error" and not data.get("willRetry"):
        raise ProbeError(classify(data.get("error")))
    if method == "turn/completed" and data["turn"]["id"] == turn:
        if data["turn"]["status"] != "completed":
            raise ProbeError(classify(data["turn"].get("error")))
        return "turn_completed", None


def check_quota(snapshot):
    # This field is authoritative. Never infer permission to spend from a percentage.
    allowed = snapshot.get("ordinaryUsageAllowed")
    if allowed is False:
        raise ProbeError("QUOTA_EXHAUSTED")
    if allowed is not True:
        raise ProbeError("QUOTA_UNKNOWN")
    limits = snapshot.get("rateLimits") or {}
    return {k: limits[k].get("usedPercent") for k in ("primary", "secondary")
            if isinstance(limits.get(k), dict)}


async def open_thread(rpc, cwd, model=None, session=None):
    """Use the same profile checks for the real and anonymous round trips."""
    params = dict(modelProvider="openai", cwd=str(cwd), sandbox="read-only",
                  approvalPolicy="never", useSearchMcp=False,
                  baseInstructions="Answer the question briefly. Do not use any tools.")
    if model is not None:
        params["model"] = model
    if session is None:
        result = await rpc.call("thread/start", environments=[], allowProviderModelFallback=False, **params)
    else:
        result = await rpc.call("thread/resume", threadId=session, excludeTurns=True, **params)
    thread = result["thread"]
    if not thread.get("id") or (session is not None and thread["id"] != session):
        raise ProbeError("SESSION_MISMATCH")
    if result["modelProvider"] != "openai" or (model is not None and result["model"] != model):
        raise ProbeError("MODEL_MISMATCH")
    if (result.get("sandbox") or {}).get("type") != "readOnly" or result.get("approvalPolicy") != "never":
        raise ProbeError("PROFILE_UNVERIFIED")
    if session is not None:
        # 0.177.3 restores the default local environment even after a start with [].
        # Resume has no environments parameter. Clear it before sending any input.
        await rpc.call("thread/settings/update", threadId=session, environments=[])
        thread = (await rpc.call("thread/read", threadId=session, includeTurns=False))["thread"]
        if thread.get("id") != session:
            raise ProbeError("SESSION_MISMATCH")
    if thread.get("environments") != []:
        raise ProbeError("PROFILE_UNVERIFIED")
    return {**result, "thread": thread}


async def generate(binary, cwd, model, prompt, session=None):
    async with process(args(binary, cwd), cwd) as (p, err):
        rpc = RPC(p, err)
        await rpc.init()
        account = (await rpc.call("account/read", refreshToken=False)).get("account") or {}
        if account.get("type") != "chatgpt":
            raise ProbeError("SUBSCRIPTION_UNVERIFIED")
        windows = check_quota(await rpc.call("account/rateLimits/read"))
        yield "quota", windows
        if model == "auto":
            models = (await rpc.call("model/list", limit=50))["data"]
            model = next((entry["model"] for entry in models
                          if entry.get("isDefault") and not entry.get("hidden")), None)
            if not model or not model.startswith("gpt-"):
                raise ProbeError("MODEL_UNAVAILABLE")
        result = await open_thread(rpc, cwd, model, session)
        thread = result["thread"]["id"]
        yield "model", result["model"]
        yield "session", thread
        started = await rpc.call("turn/start", threadId=thread, environments=[],
                                 input=[{"type": "text", "text": prompt, "text_elements": []}])
        turn = started["turn"]["id"]
        while True:
            obj = rpc.pending.pop(0) if rpc.pending else await rpc.receive()
            if event := decode(obj, thread, turn):
                yield event
                if event[0] == "turn_completed":
                    return


async def offline_roundtrip(binary, cwd):
    """Persist one synthetic history item, then open it in a second anonymous server."""
    marker = "agora-offline-marker"
    async with process(args(binary, cwd), cwd, isolate_codex=True) as (p, err):
        rpc = RPC(p, err)
        await rpc.init()
        opened = await open_thread(rpc, cwd)
        thread = opened["thread"]["id"]
        await rpc.call("thread/inject_items", threadId=thread, items=[
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": marker}]}
        ])
        await rpc.call("thread/name/set", threadId=thread, name=marker)
        await rpc.call("thread/read", threadId=thread, includeTurns=True)
    async with process(args(binary, cwd), cwd, isolate_codex=True) as (p, err):
        rpc = RPC(p, err)
        await rpc.init()
        resumed = await open_thread(rpc, cwd, opened["model"], thread)
        if resumed["thread"]["id"] != thread or resumed["thread"].get("name") != marker:
            raise ProbeError("SESSION_MISMATCH")
        return {"offline_resume": True, "sandbox": resumed["sandbox"]["type"],
                "environments": resumed["thread"]["environments"]}
