import asyncio
import http.client
import json
from pathlib import Path
import re
import socket
import tempfile
import unittest

import uvicorn
from websockets.asyncio.client import connect

from backend.core.chat import Chat, MODELS, configured_models, matches_model
from unittest.mock import patch
from backend.core.runtime import ProbeError
from backend.server import make_app


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.calls = []
        self.ready = asyncio.Event()
        self.chat = Chat(self.path, self.provider)

    async def asyncTearDown(self):
        await self.chat.close()

    async def provider(self, agent, directory, prompt, session):
        self.calls.append((agent, session))
        yield "session", session or f"{agent}-1"
        yield "model", "gpt-test" if MODELS[agent] == "auto" else MODELS[agent]
        yield "text_delta", "partial"
        if prompt == "pause":
            raise ProbeError("RATE_LIMITED")
        if prompt == "slow":
            self.ready.set()
            await asyncio.sleep(30)
        yield "usage_report", {"input":7}
        yield "turn_completed", None

    async def settle(self):
        await asyncio.gather(*(t for _,t in self.chat.jobs.values()))
        await asyncio.sleep(0)

    async def test_parallel_stop(self):
        a = self.chat.send("gpt", None, "slow")
        b = self.chat.send("opus", None, "slow")
        await self.ready.wait()
        with self.assertRaisesRegex(ProbeError, "BUSY"):
            self.chat.send("opus", None, "duplicate")
        await self.chat.stop(a)
        self.assertIn("opus", self.chat.jobs)
        await self.chat.stop()
        self.assertFalse(self.chat.jobs)
        for room in (a,b):
            turn = self.chat.history(room)["items"][0]
            self.assertEqual(turn["status"],"cancelled")
            self.assertEqual(turn["answer"],"partial")

    async def test_immediate_stop(self):
        a = self.chat.send("gpt", None, "slow")
        await self.chat.stop()
        self.assertEqual(self.chat.history(a)["items"][0]["status"],"cancelled")

    async def test_sessions_after_restart(self):
        room = self.chat.send("opus", None, "first")
        await self.settle()
        await self.chat.close()
        self.chat = Chat(self.path, self.provider)
        self.chat.send("opus", room, "again")
        await self.settle()
        self.assertEqual(self.calls,[("opus",None),("opus","opus-1")])
        self.assertEqual(len(self.chat.history(room)["items"]),2)
        with self.assertRaisesRegex(ProbeError,"ROOM_MISMATCH"):
            self.chat.send("gpt",room,"wrong")

    async def test_quota_no_retry(self):
        r = self.chat.send("gpt",None,"pause")
        await self.settle()
        self.assertEqual(self.chat.history(r)["items"][0]["error"],"RATE_LIMITED")
        with self.assertRaisesRegex(ProbeError,"PAUSED"):
            self.chat.send("gpt",r,"retry")
        self.chat.send("opus",None,"other")
        await self.settle()
        self.assertEqual(len(self.calls),2)

    async def test_search_paging(self):
        r = None
        for n in range(26):
            r=self.chat.send("gpt",r,"实验"+str(n))
            await self.settle()
        page=self.chat.history(r)
        self.assertTrue(page["older"])
        self.assertEqual(len(page["items"]),25)
        self.assertEqual(self.chat.history(r,page["items"][0]["id"])["items"][0]["prompt"],"实验0")
        self.assertEqual(self.chat.rooms("实验25")[0]["id"],r)
        self.assertFalse(self.chat.rooms("%"))

    async def test_invalid_requests(self):
        for agent,prompt in (("neon","test"),("gpt"," "),("gpt","汉"*22000)):
            with self.assertRaisesRegex(ProbeError,"BAD_INPUT"):
                self.chat.send(agent,None,prompt)
        self.assertFalse(self.chat.rooms())

    async def test_no_second_instance(self):
        with self.assertRaises(RuntimeError):
            Chat(self.path,self.provider)


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_loopback_auth_and_socket(self):
        with tempfile.TemporaryDirectory() as td, socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
            origin=f"http://127.0.0.1:{port}"
            config=uvicorn.Config(make_app(Path(td),port),ws="websockets-sansio",log_level="error")
            server=uvicorn.Server(config)
            task=asyncio.create_task(server.serve(sockets=[sock]))

            def request(path, headers=None, value=None):
                c=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
                try:
                    c.request("POST" if value else "GET",path,json.dumps(value) if value else None,headers or {})
                    r=c.getresponse()
                    return r.status,r.read().decode()
                finally:
                    c.close()
            try:
                async with asyncio.timeout(6):
                    while not server.started:
                        await asyncio.sleep(.01)
                    status,html=await asyncio.to_thread(request,"/")
                    self.assertEqual(status,200)
                    key=re.search('name="agora" content="(.*?)"',html)[1]
                    self.assertEqual((await asyncio.to_thread(request,"/api/state"))[0],403)
                    headers={"Origin":"https://other.invalid","X-Agora":key,"Content-Type":"application/json"}
                    data={"agent":"gpt","prompt":"demo"}
                    self.assertEqual((await asyncio.to_thread(request,"/api/send",headers,data))[0],403)
                    headers["Origin"]=origin
                    async with connect(f"ws://127.0.0.1:{port}/events",origin=origin,proxy=None) as ws:
                        await ws.send(key)
                        self.assertEqual(await ws.recv(),"refresh")
                        status,body=await asyncio.to_thread(request,"/api/send",headers,data)
                        self.assertEqual(status,200)
                        self.assertEqual(await ws.recv(),"refresh")
                        room=json.loads(body)["room"]
                        await asyncio.to_thread(request,"/api/stop",headers,{"stop":True})
                        status,body=await asyncio.to_thread(request,f"/api/history/{room}",headers)
                        self.assertEqual(json.loads(body)["items"][0]["status"],"cancelled")
            finally:
                server.should_exit=True
                await task

class ModelConfigTests(unittest.TestCase):
    def test_select_models(self):
        with patch.dict("os.environ", {"AGORA_GPT_MODEL":"gpt-test", "AGORA_OPUS_MODEL":"claude-opus-test"}):
            self.assertEqual(configured_models(), {"gpt":"gpt-test","opus":"claude-opus-test"})
        with patch.dict(MODELS, {"gpt":"auto","opus":"opus"}):
            self.assertTrue(matches_model("gpt","gpt-test"))
            self.assertTrue(matches_model("opus","claude-opus-test"))
            self.assertFalse(matches_model("opus","claude-sonnet-test"))
        with patch.dict(MODELS, {"gpt":"gpt-test"}):
            self.assertFalse(matches_model("gpt","gpt-other"))

    def test_reject_endpoint_or_secret_as_model(self):
        for value in ("https://example.invalid", "sk-fake", "--test", "gpt-with space"):
            with patch.dict("os.environ", {"AGORA_GPT_MODEL":value}), self.assertRaises(ValueError):
                configured_models()
