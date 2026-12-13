"""Run one channel at a time. No user prompts, saved credentials or raw CLI logs."""
import argparse
import asyncio
from contextlib import aclosing
import json
from pathlib import Path
import re
import resource
import secrets
import sys
import tempfile
import time

from backend.adapters import codex, claude, gemini
from backend.core.runtime import ProbeError, CLI, locate, command
from backend.core.storage import ROOT, guard, tree_bytes, StorageLimit, MB

PROVIDERS = {"gpt": codex, "opus": claude, "neon": gemini}
CACHE = {"gpt": ".codex", "opus": ".claude", "neon": ".gemini"}


def emit(**info):
    print(json.dumps(info, ensure_ascii=False), flush=True)


def ms(start):
    return round((time.perf_counter() - start) * 1000)


def peak_mb():
    # RUSAGE_CHILDREN reports the maximum of exited children in this probe process.
    rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(rss * (1 if sys.platform == "darwin" else 1024) / MB, 2)


def cache_bytes(agent):
    try:
        return tree_bytes(Path.home() / CACHE[agent], allocated=True)
    except OSError:
        return None


async def run_turn(adapter, binary, cwd, model, prompt, expected, session=None, cancel=False):
    started = time.perf_counter()
    parts, stats = [], {"turn": "resume" if session else "cold", "usage": None}
    complete = False
    async with asyncio.timeout(90), aclosing(adapter.generate(binary, cwd, model, prompt, session)) as events:
        async for kind, value in events:
            if kind == "session":
                if session and session != value:
                    raise ProbeError("SESSION_MISMATCH")
                session = value
            elif kind == "model":
                if value and not re.fullmatch(r"[a-zA-Z0-9._-]+", value):
                    raise ProbeError("BAD_MODEL")
                stats["actual_model"] = value
                if (model == "opus" and "opus" not in (value or "").lower()) or (model != "opus" and value != model):
                    raise ProbeError("MODEL_MISMATCH")
            elif kind in ("quota", "tool_count"):
                stats[kind] = value
            elif kind == "text_delta":
                stats.setdefault("first_text_ms", ms(started))
                parts.append(value)
                if len(parts) > 1024 or sum(map(len, parts)) > 4096:
                    raise ProbeError("OUTPUT_LIMIT")
                emit(event="text_delta", characters=len(value), elapsed_ms=ms(started))
                if cancel:
                    stopping = time.perf_counter()
                    break
            elif kind == "usage_report":
                stats["usage"] = value
            elif kind == "turn_completed":
                complete = True
                break
    stats.update(total_ms=ms(started), chunks=len(parts))
    if cancel and parts:
        emit(**stats, stop_ms=ms(stopping), status="CANCELLED")
        return
    if not session or not complete or "".join(parts).strip() != expected:
        raise ProbeError("ANSWER_UNVERIFIED")
    emit(**stats, status="ANSWER_VERIFIED")
    return session


async def live(agent, binary, cwd, model, cancel):
    # A fresh marker prevents successful hard-coded echo replies on a new thread.
    marker = secrets.token_hex(4)
    first = f"Remember this string and reply with exactly the string: {marker}"
    if cancel:
        first = "Print the numbers 1 to 100 one per line. Do not call tools."
    adapter = PROVIDERS[agent]
    session = await run_turn(adapter, binary, cwd, model, first, marker, cancel=cancel)
    if not cancel:
        await run_turn(adapter, binary, cwd, model, "Repeat the previous string exactly, with no extra text.",
                       marker, session)


async def probe(agent, opts, cwd):
    binary = locate(agent)
    start = time.perf_counter()
    version, _ = await command([binary, "--version"], cwd)
    number = re.search(r"\d+\.\d+\.\d+", version)
    emit(agent=agent, version=number[0] if number else "unknown", version_ms=ms(start))
    model = opts.model
    if agent == "gpt":
        out, err = await command([binary, "login", "status"], cwd, accept_failure=True)
        logged_in = "logged in using chatgpt" in (out + err).lower()
        emit(chatgpt_login=logged_in)
        with tempfile.TemporaryDirectory() as isolated:
            start = time.perf_counter()
            async with asyncio.timeout(15):
                snapshot = await codex.inspect(binary, isolated, True)
                emit(anonymous_default=snapshot["default"], handshake_and_list_ms=ms(start),
                     models=len(snapshot["models"]), peak_child_mb=peak_mb())
                start = time.perf_counter()
                result = await codex.offline_roundtrip(binary, isolated)
                emit(**result, two_process_ms=ms(start), peak_child_mb=peak_mb())
        if not logged_in:
            raise ProbeError("AUTH_REQUIRED")
        async with asyncio.timeout(18):
            snapshot = await codex.inspect(binary, cwd, False)
        if snapshot["auth"] != "chatgpt":
            raise ProbeError("SUBSCRIPTION_UNVERIFIED")
        model = model or snapshot["default"]
        if not model or model not in snapshot["models"]:
            raise ProbeError("MODEL_UNAVAILABLE")
        emit(selected_model=model, auth="chatgpt")
    elif agent == "opus":
        start = time.perf_counter()
        try:
            auth = await claude.inspect(binary, cwd)
        finally:
            emit(auth_ms=ms(start))
        emit(**auth)
        if auth["plan"] not in ("pro", "max", "ultra"):
            raise ProbeError("SUBSCRIPTION_UNVERIFIED")
        model = model or "opus"
        if model != "opus" and not model.startswith("claude-opus-"):
            raise ProbeError("MODEL_UNAVAILABLE")
    else:
        if not opts.live and not model:
            emit(status="CLI_ONLY", next_check="指定 --model 并通过 agy usage 核验")
            return
        emit(**await gemini.inspect(binary, cwd, model))
    if opts.live:
        await live(agent, binary, cwd, model, opts.cancel)
    else:
        emit(status="PREFLIGHT_ONLY")


def main(agent):
    parser = argparse.ArgumentParser(description="Agora V0 诊断。默认不发生成请求。")
    parser.add_argument("--model", help="官方模型 ID，Neon 需先通过 agy models 确认")
    parser.add_argument("--live", action="store_true", help="已确认个人订阅、额外付费关闭后，发送两轮随机短串测试")
    parser.add_argument("--cancel", action="store_true", help="配合 --live，仅测首段文本到达后终止进程组")
    opts = parser.parse_args()
    if opts.cancel and not opts.live:
        parser.error("--cancel requires --live")
    if opts.model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", opts.model):
        parser.error("invalid model id")
    before = cache_bytes(agent)
    started = time.perf_counter()
    try:
        guard(ROOT / "data")
        with tempfile.TemporaryDirectory(prefix="agora-v0-") as cwd:
            asyncio.run(probe(agent, opts, cwd))
        return 0
    except (ProbeError, StorageLimit) as e:
        code = str(e)
    except TimeoutError:
        code = "TIMEOUT"
    except KeyboardInterrupt:
        code = "CANCELLED"
    except (KeyError, ValueError, TypeError, AttributeError):
        code = "PROTOCOL_ERROR"
    except OSError as e:
        code = "OS_ERROR_" + str(e.errno)
    finally:
        elapsed, peak = ms(started), peak_mb()
        after = cache_bytes(agent)
        delta = after - before if after is not None and before is not None else None
        emit(cli=CLI[agent], elapsed_ms=elapsed, peak_child_mb=peak or None,
             cache_before_bytes=before, cache_delta_bytes=delta)
    emit(event="error", code=code)
    return 2
