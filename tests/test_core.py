import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

from backend.adapters import claude, codex, gemini
from backend.adapters.stream import stream
from backend.core.runtime import clean_env, process, ProbeError, command, locate, classify
from backend.core.storage import guard, tree_bytes, StorageLimit, RESERVE
from spikes.probe import run_turn


class DiskTests(unittest.TestCase):
    def test_quota_includes_pending_bytes_and_exact_limit(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "sample").write_bytes(b"X" * 80)
            self.assertFalse(guard(td, 4, 100)["warning"])
            self.assertTrue(guard(td, 5, 100)["warning"])
            self.assertTrue(guard(td, 20, 100)["warning"])
            with self.assertRaises(StorageLimit):
                guard(td, 21, 100)
            self.assertEqual(tree_bytes(td), 80)

    def test_low_disk_blocks_even_below_quota(self):
        with patch("backend.core.storage.shutil.disk_usage") as disk:
            disk.return_value.free = RESERVE
            with self.assertRaises(StorageLimit):
                guard(".", 1)

    def test_does_not_follow_external_directory(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "inner").mkdir()
            (Path(td) / "inner/out").symlink_to(td)
            (Path(td) / "notes").write_bytes(b"x" * 2000)
            self.assertLess(tree_bytes(Path(td) / "inner"), 2000)


class ProtocolTests(unittest.TestCase):
    def test_env(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake", "ANTHROPIC_AUTH_TOKEN": "fake",
                                    "GEMINI_API_KEY": "fake", "CLAUDE_CODE_USE_VERTEX": "1"}):
            self.assertFalse(any(k.endswith(("KEY", "TOKEN", "VERTEX")) for k in clean_env()))

    def test_wrong_override_does_not_fall_back(self):
        with patch.dict(os.environ, {"AGORA_CODEX": "/missing/binary"}):
            with self.assertRaisesRegex(ProbeError, "CLI_MISSING"):
                locate("gpt")

    def test_normalize_errors(self):
        self.assertEqual(classify("429"), "RATE_LIMITED")
        self.assertEqual(classify("QUOTA_EXHAUSTED"), "QUOTA_EXHAUSTED")
        self.assertEqual(classify("401"), "AUTH_REQUIRED")

    def test_codex_ordinary_usage_guard(self):
        data = {"rateLimits": {"primary": {"usedPercent": 0}}}
        with self.assertRaisesRegex(ProbeError, "QUOTA_UNKNOWN"):
            codex.check_quota(data)
        with self.assertRaisesRegex(ProbeError, "QUOTA_EXHAUSTED"):
            codex.check_quota({**data, "ordinaryUsageAllowed": False})
        self.assertEqual(codex.check_quota({**data, "ordinaryUsageAllowed": True}), {"primary": 0})

    def test_codex_filters_and_reads_last_usage_only(self):
        def event(method, **params):
            return codex.decode(dict(method=method, params={"threadId": "t", "turnId": "a", **params}), "t", "a")
        self.assertIsNone(event("item/agentMessage/delta", turnId="other", delta="no"))
        self.assertIsNone(event("item/reasoning/textDelta", delta="ignore"))
        self.assertEqual(event("item/agentMessage/delta", delta="yes"), ("text_delta", "yes"))
        usage = event("thread/tokenUsage/updated", tokenUsage={"total": {"inputTokens": 77},
                      "last": {"inputTokens": 9, "outputTokens": 3, "cachedInputTokens": 2}})
        self.assertEqual(usage, ("usage_report", {"input": 9, "output": 3, "cached": 2}))
        with self.assertRaisesRegex(ProbeError, "RATE_LIMITED"):
            event("turn/completed", turn={"status": "failed", "error": "429", "id": "a"})
        with self.assertRaisesRegex(ProbeError, "UNEXPECTED_TOOL_REQUEST"):
            event("item/started", item={"type": "commandExecution"})

    def test_claude_tools_and_private_deltas(self):
        with self.assertRaisesRegex(ProbeError, "TOOLS_ENABLED"):
            list(claude.decode({"type": "system", "subtype": "init", "tools": ["Bash"]}))
        self.assertEqual(list(claude.decode({"type": "stream_event", "event": {
            "delta": {"type": "thinking_delta", "thinking": "ignore"}}})), [])

    def test_agy_failed_result(self):
        with self.assertRaisesRegex(ProbeError, "QUOTA_EXHAUSTED"):
            list(gemini.decode({"event": "result", "result": {"status": "ERROR", "error": "quota_exhausted"}}))


class CliTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.cwd = tmp.name
        self.addCleanup(tmp.cleanup)

    async def replay(self, decoder, rows, session=None):
        code = 'import sys;sys.stdin.read();print(' + repr("\n".join(map(json.dumps, rows))) + ')'
        return [item async for item in stream([sys.executable, "-c", code], self.cwd, b"test", decoder, session)]

    async def test_claude_no_double_render(self):
        events = await self.replay(claude.decode, [
            {"type": "system", "subtype": "init", "session_id": "s", "model": "claude-opus-4"},
            {"type": "stream_event", "event": {"delta": {"type": "text_delta", "text": "ab"}}},
            {"type": "assistant", "message": {"content": [{"text": "ab"}]}},
            {"type": "result", "subtype": "success", "result": "ab", "usage": {"input_tokens": 2}}
        ], session="s")
        self.assertEqual([e for e in events if e[0] == "text_delta"], [("text_delta", "ab")])
        self.assertEqual(events[-1][0], "turn_completed")
        self.assertIsNone(events[-2][1]["output"])

    async def test_agy_delta_and_fallback(self):
        init = {"event": "init", "conversation_id": "s"}
        result = {"event": "result", "result": {"status": "SUCCESS", "response": "AB"}}
        steps = [{"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": c}}
                 for c in "AB"]
        for rows in ([init, *steps, result], [init, result]):
            events = await self.replay(gemini.decode, rows)
            self.assertEqual("".join(v for k, v in events if k == "text_delta"), "AB")
            self.assertEqual(events[-1][0], "turn_completed")

    async def test_session_mismatch(self):
        with self.assertRaisesRegex(ProbeError, "SESSION_MISMATCH"):
            await self.replay(gemini.decode, [{"event": "init", "conversation_id": "wrong"}], session="s")

    async def test_incomplete_stream_is_not_success(self):
        with self.assertRaises(ProbeError):
            await self.replay(gemini.decode, [{"event": "init", "conversation_id": "s"}])

    async def test_api_login_rejected(self):
        with patch.object(claude, "command", new=AsyncMock(return_value=(
                '{"loggedIn":true,"authMethod":"api_key","apiProvider":"firstParty"}', ""))):
            with self.assertRaisesRegex(ProbeError, "SUBSCRIPTION_UNVERIFIED"):
                await claude.inspect("unused", self.cwd)

    async def test_missing_model_rejected(self):
        with patch.object(gemini, "command", new=AsyncMock(side_effect=[
                ('{"limits":[1]}', ""), ("gemini-neon-preview", "")])):
            with self.assertRaisesRegex(ProbeError, "MODEL_UNAVAILABLE"):
                await gemini.inspect("unused", self.cwd, "gemini-neon")

    async def test_wrong_resume_answer_fails(self):
        class Fake:
            async def generate(self, *args):
                yield "session", "same"
                yield "text_delta", "wrong"
                yield "turn_completed", None
        with patch("spikes.probe.emit"), self.assertRaisesRegex(ProbeError, "ANSWER_UNVERIFIED"):
            await run_turn(Fake(), "", "", "", "", "expected", "same")

    async def test_output_bounded(self):
        with self.assertRaisesRegex(ProbeError, "OUTPUT_LIMIT"):
            await command([sys.executable, "-c", 'print("x"*1200000)'], self.cwd)

    async def test_cancel_group_with_descendant(self):
        ready = asyncio.Future()
        async def run():
            code = ("import subprocess,sys,time; "
                    "child=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)']); "
                    "print(child.pid,flush=True);time.sleep(30)")
            async with process([sys.executable, "-c", code], self.cwd) as (p, _):
                ready.set_result((p.pid, int(await p.stdout.readline())))
                await p.wait()
        task = asyncio.create_task(run())
        group, child = await asyncio.wait_for(ready, 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)
        with self.assertRaises(ProcessLookupError):
            os.killpg(group, 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    async def test_timeout(self):
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(.15):
                async with process([sys.executable, "-c", "import time; time.sleep(20)"], self.cwd) as (p, _):
                    await p.wait()
        self.assertIsNotNone(p.returncode)

    async def test_codex_rpc_stream_resume_and_interrupt(self):
        # A local executable exercises the full transport, including notifications
        # arriving before the turn/start response. No network or provider required.
        fake = Path(self.cwd) / "fixture"
        fake.write_text(f"#!{sys.executable}\n" + """
import sys, json
def send(**row):
    print(json.dumps(row),flush=True)
for line in sys.stdin:
    row=json.loads(line)
    m,params=row["method"],row["params"]
    if m=="initialized":
        continue
    data={}
    if m=="account/read":
        data={"account":{"type":"chatgpt"}}
    if m=="account/rateLimits/read":
        data={"ordinaryUsageAllowed":True}
    if m in ("thread/resume","thread/start"):
        if m=="thread/resume":
            assert params["threadId"]=="s"
        else:
            assert params["environments"]==[]
        envs=[{"environmentId":"local"}] if m=="thread/resume" else []
        data={"thread":{"id":"s","environments":envs},"model":"m","modelProvider":"openai",
              "sandbox":{"type":"readOnly"},"approvalPolicy":"never"}
    if m=="thread/settings/update":
        assert params=={"threadId":"s","environments":[]}
        envs=[]
    if m=="thread/read":
        assert params=={"threadId":"s","includeTurns":False}
        data={"thread":{"id":"s","environments":envs}}
    if m=="turn/start":
        assert params["threadId"]=="s" and params["environments"]==[] and envs==[]
        send(method="item/agentMessage/delta",params={"threadId":"s","turnId":"t","delta":"ok"})
        data={"turn":{"id":"t"}}
    send(id=row["id"],result=data)
    if m=="turn/start":
        send(method="turn/completed",params={"threadId":"s","turn":{"id":"t","status":"completed"}})
""")
        fake.chmod(0o700)
        with patch("spikes.probe.emit") as emit:
            common = (codex, str(fake), self.cwd, "m", "text", "ok")
            session = await run_turn(*common)
            self.assertEqual(session, "s")
            self.assertEqual(await run_turn(*common, session=session), session)
            await run_turn(*common, cancel=True)
            self.assertEqual(emit.call_args.kwargs["status"], "CANCELLED")

    async def test_kill_term_resistant_child(self):
        code = ("import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                "print('ready',flush=True);time.sleep(30)")
        async with asyncio.timeout(6):
            async with process([sys.executable, "-c", code], self.cwd) as (p, _):
                self.assertEqual(await p.stdout.readline(), b"ready\n")
        self.assertEqual(p.returncode, -9)

    async def test_resume_rejects_unconfirmed_environment(self):
        for envs in (None, [{"environmentId": "local"}], [{"environmentId": "remote"}]):
            with self.subTest(envs=envs):
                rpc = AsyncMock()
                rpc.call.side_effect = [
                    {"thread": {"id": "s"}, "model": "m", "modelProvider": "openai",
                     "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"},
                    {}, {"thread": {"id": "s", "environments": envs}}]
                with self.assertRaisesRegex(ProbeError, "PROFILE_UNVERIFIED"):
                    await codex.open_thread(rpc, self.cwd, "m", "s")
                self.assertEqual(rpc.call.await_count, 3)

    async def test_resume_rejects_wrong_thread_or_permissions_before_update(self):
        for field, value, code in (
            ("thread", {"id": "other"}, "SESSION_MISMATCH"),
            ("model", "different", "MODEL_MISMATCH"),
            ("sandbox", {"type": "workspaceWrite"}, "PROFILE_UNVERIFIED"),
            ("approvalPolicy", "on-request", "PROFILE_UNVERIFIED"),
        ):
            with self.subTest(field=field):
                rpc = AsyncMock()
                rpc.call.return_value = {"thread": {"id": "s"}, "model": "m", "modelProvider": "openai",
                                         "sandbox": {"type": "readOnly"}, "approvalPolicy": "never", field: value}
                with self.assertRaisesRegex(ProbeError, code):
                    await codex.open_thread(rpc, self.cwd, "m", "s")
                self.assertEqual(rpc.call.await_count, 1)

    async def test_resume_rejects_other_thread_on_readback(self):
        rpc = AsyncMock()
        rpc.call.side_effect = [
            {"thread": {"id": "s"}, "model": "m", "modelProvider": "openai",
             "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"},
            {}, {"thread": {"id": "other", "environments": []}}]
        with self.assertRaisesRegex(ProbeError, "SESSION_MISMATCH"):
            await codex.open_thread(rpc, self.cwd, "m", "s")
