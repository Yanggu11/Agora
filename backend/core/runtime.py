"""Bounded subprocess I/O and cleanup for local, short-lived CLI probes."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import signal
from contextlib import asynccontextmanager

from backend.core.storage import ROOT, guard

CLI = {"gpt": "codex", "opus": "claude", "neon": "agy"}
LIMIT = 1024 * 1024


class ProbeError(Exception):
    pass


def classify(message):
    s = str(message).lower()
    for code, patterns in (
        ("QUOTA_EXHAUSTED", ("quota_exhausted", "usage limit", "quota exceeded", "out of credits")),
        ("RATE_LIMITED", ("429", "rate_limit", "rate limit", "too many requests")),
        ("AUTH_REQUIRED", ("not logged in", "unauthorized", "401", "login required")),
        ("PERMISSION_DENIED", ("operation not permitted", "permission denied", "unable to open database")),
        ("NETWORK_ERROR", ("network", "dns", "connect error", "error sending request", "failed to connect")),
    ):
        if any(pattern in s for pattern in patterns):
            return code
    return "CLI_ERROR"


def locate(agent):
    name = CLI[agent]
    override = os.getenv("AGORA_" + name.upper())
    if override:
        options = [Path(override).expanduser()]
    else:
        options = [Path(p) / name for p in (Path.home()/".local/bin", "/opt/homebrew/bin", "/usr/local/bin")]
        if found := shutil.which(name):
            options.insert(0, Path(found))
        if agent == "gpt":
            options.append(Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"))
        if agent == "opus":
            base = Path.home() / "Library/Application Support/Claude/claude-code"
            options += sorted(base.glob("*/*/claude.app/Contents/MacOS/claude"),
                              key=lambda p: tuple(map(int, re.findall(r"\d+", p.relative_to(base).parts[0]))),
                              reverse=True)
    for path in options:
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
    raise ProbeError("CLI_MISSING")


def clean_env():
    keys = ("HOME", "PATH", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "TERM")
    return {k: os.environ[k] for k in keys if k in os.environ} | {
        "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "NO_COLOR": "1",
    }


async def drain(reader, cap=8192):
    buf = bytearray()
    while chunk := await reader.read(16384):
        buf.extend(chunk)
        del buf[:-cap]
    return bytes(buf)


async def terminate(p):
    def group(sig):
        try:
            os.killpg(p.pid, sig)
            return True
        except ProcessLookupError:
            return False

    if p.stdin:
        p.stdin.close()
    if group(signal.SIGTERM):
        for _ in range(60):
            if not group(0):
                break
            await asyncio.sleep(.05)
        else:
            group(signal.SIGKILL)
    await p.wait()


@asynccontextmanager
async def process(args, cwd, *, isolate_codex=False):
    guard(ROOT / "data")
    env = clean_env()
    if isolate_codex:
        env["CODEX_HOME"] = str(cwd)
    p = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, env=env, start_new_session=True, limit=LIMIT,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    err = asyncio.create_task(drain(p.stderr))
    try:
        yield p, err
    finally:
        # Keep draining stdout so a full pipe cannot deadlock process.wait().
        out = asyncio.create_task(drain(p.stdout))
        try:
            await terminate(p)
        finally:
            await asyncio.gather(out, err)


async def command(args, cwd, *, accept_failure=False):
    async with asyncio.timeout(12), process(args, cwd) as (p, err):
        p.stdin.close()
        data = bytearray()
        while chunk := await p.stdout.read(16384):
            data.extend(chunk)
            if len(data) > LIMIT:
                raise ProbeError("OUTPUT_LIMIT")
        status = await p.wait()
        if status and not accept_failure:
            raise ProbeError(classify(await err))
        return data.decode(errors="replace").strip(), (await err).decode(errors="replace").strip()


async def read_event(p, err):
    try:
        line = await p.stdout.readline()
    except ValueError:
        raise ProbeError("OUTPUT_LIMIT") from None
    if not line:
        raise ProbeError(classify(await err) if err.done() else "INCOMPLETE_STREAM")
    obj = json.loads(line)
    if not isinstance(obj, dict):
        raise ProbeError("PROTOCOL_ERROR")
    return obj


async def write_event(p, obj):
    p.stdin.write(json.dumps(obj).encode() + b"\n")
    await p.stdin.drain()
