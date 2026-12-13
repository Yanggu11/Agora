"""Line-delimited headless CLIs. Only text and counts leave these parsers."""
from backend.core.runtime import process, read_event, ProbeError, classify


def usage(raw):
    return {"input": raw.get("input_tokens"), "output": raw.get("output_tokens"),
            "cached": raw.get("cache_read_input_tokens", raw.get("cache_read_tokens"))}


async def stream(args, cwd, payload, decode, session):
    async with process(args, cwd) as (p, err):
        p.stdin.write(payload)
        await p.stdin.drain()
        p.stdin.close()
        saw_delta = False
        current = None
        while True:
            obj = await read_event(p, err)
            for name, value in decode(obj):
                if name == "session":
                    if not value or (session and value != session) or (current and value != current):
                        raise ProbeError("SESSION_MISMATCH")
                    current = value
                if name == "fallback":
                    if saw_delta or not value:
                        continue
                    name = "text_delta"
                if name == "text_delta":
                    saw_delta = True
                if name == "turn_completed":
                    if not current:
                        raise ProbeError("NO_SESSION")
                    if await p.wait() != 0:
                        raise ProbeError(classify(await err))
                    yield name, value
                    return
                yield name, value
