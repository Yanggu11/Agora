import json
import re
from backend.core.runtime import ProbeError, classify, command
from .stream import stream, usage


async def inspect(binary, cwd, model):
    # Official agy usage requires user sign-in and is unavailable for API-key auth.
    out, _ = await command([binary, "usage", "--json"], cwd)
    quota = json.loads(out)
    if not isinstance(quota, (dict, list)) or not quota or (isinstance(quota, dict) and quota.get("error")):
        raise ProbeError("SUBSCRIPTION_UNVERIFIED")
    if not model:
        raise ProbeError("MODEL_REQUIRED")
    models, _ = await command([binary, "models"], cwd)
    if not re.search(r"(?<![\w.-])" + re.escape(model) + r"(?![\w.-])", models):
        raise ProbeError("MODEL_UNAVAILABLE")
    return {"usage_available": True, "model": model}


def decode(obj):
    kind = obj.get("event")
    if kind == "init":
        yield "session", obj["conversation_id"]
        yield "tool_count", len(obj.get("init", {}).get("tools", []))
    elif kind == "step_update":
        step = obj["step_update"]
        if step["step_type"] == "agent_response":
            if step.get("text_delta"):
                yield "text_delta", step["text_delta"]
        elif step["step_type"] not in ("user_input", "thinking", "system_message"):
            raise ProbeError("UNEXPECTED_STEP")
    elif kind == "result":
        result = obj["result"]
        if result.get("status") != "SUCCESS":
            raise ProbeError(classify(result))
        yield "fallback", result.get("response")
        yield "usage_report", usage(result.get("usage") or {})
        yield "turn_completed", None
    elif kind == "error":
        raise ProbeError(classify(obj))


def generate(binary, cwd, model, prompt, session=None):
    # Plan mode can still expose read tools. Only fixed V0 probe text is permitted.
    args = [binary, "--input-format", "stream-json", "--output-format", "stream-json",
            "--mode", "plan", "--sandbox", "--disable-slash-commands", "--model", model]
    if session:
        args += ["--conversation", session]
    payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    return stream(args, cwd, payload.encode(), decode, session)
