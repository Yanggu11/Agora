"""One event loop owns the database and at most one live generation per provider."""
import asyncio
from contextlib import aclosing
import fcntl
import json
import os
import re
import sqlite3
import time
from uuid import uuid4

from backend.adapters import claude, codex
from backend.core.runtime import locate, ProbeError
from backend.core.storage import guard, StorageLimit, MB

def configured_models():
    models = {"gpt": os.getenv("AGORA_GPT_MODEL", "auto"),
              "opus": os.getenv("AGORA_OPUS_MODEL", "opus")}
    for agent, name in models.items():
        default, prefix = ("auto", "gpt-") if agent == "gpt" else ("opus", "claude-opus-")
        if name != default and not re.fullmatch(prefix + r"[a-z0-9][a-z0-9._-]{0,80}", name):
            raise ValueError(f"Invalid model ID for {agent}. Check the README.")
    return models


def matches_model(agent, actual):
    requested = MODELS[agent]
    if not isinstance(actual, str) or not actual:
        return False
    if requested == "auto":
        return actual.startswith("gpt-")
    if requested == "opus":
        return actual == "opus" or actual.startswith("claude-opus-")
    return actual == requested


MODELS = configured_models()
LIMITED = {"RATE_LIMITED", "QUOTA_EXHAUSTED", "QUOTA_UNKNOWN"}


async def official(agent, directory, prompt, session):
    binary = locate(agent)
    directory.mkdir(mode=0o700, exist_ok=True)
    if agent == "opus":
        account = await claude.inspect(binary, directory)
        if account["plan"] not in ("pro", "max", "ultra"):
            raise ProbeError("SUBSCRIPTION_UNVERIFIED")
        source = claude.generate(binary, directory, MODELS[agent], prompt, session)
    else:
        source = codex.generate(binary, directory, MODELS[agent], prompt, session)
    async with aclosing(source):
        async for event in source:
            yield event


async def demo(agent, directory, prompt, session):
    yield "session", session or uuid4().hex
    yield "model", "gpt-demo" if agent == "gpt" else "claude-opus-demo"
    name = "GPT" if agent == "gpt" else "Opus"
    text = f"这是 {name} 的本地演示回复。没有向模型发送内容。\n\n"
    if "转发内容" in prompt:
        text += "已在独立会话收到你确认的转发文本。切换左侧会话可以查看原回答。"
    else:
        text += "试试下方的「询问其他模型」，可以在发送之前编辑原问题、回答和评审要求。"
    for i in range(0, len(text), 3):
        await asyncio.sleep(.075)
        yield "text_delta", text[i:i+3]
    yield "turn_completed", None


class Chat:
    def __init__(self, path, provider):
        self.path, self.provider = path, provider
        self.jobs = {}
        self.listeners = set()
        self.closing = False
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        guard(path, MB)
        self.lock = (path / "agora.lock").open("a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise RuntimeError("此数据目录已由另一个 Agora 实例打开") from None
        self.db = sqlite3.connect(path / "agora.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        PRAGMA wal_autocheckpoint=128;
        PRAGMA journal_size_limit=1048576;
        PRAGMA max_page_count=22000;
        PRAGMA foreign_keys=ON;
        CREATE TABLE IF NOT EXISTS rooms(
            id INTEGER PRIMARY KEY, agent TEXT NOT NULL, title TEXT NOT NULL, session TEXT,
            updated INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS turns(
            id INTEGER PRIMARY KEY, room INTEGER NOT NULL REFERENCES rooms(id), prompt TEXT,
            answer TEXT DEFAULT '', status TEXT DEFAULT 'streaming', error TEXT, model TEXT,
            usage TEXT, quota TEXT, started INTEGER, duration INTEGER);
        CREATE INDEX IF NOT EXISTS history ON turns(room,id);
        CREATE TABLE IF NOT EXISTS paused(agent TEXT PRIMARY KEY, reason TEXT);
        UPDATE turns SET status='error',error='INTERRUPTED' WHERE status='streaming';
        """)

    def notify(self):
        for event in self.listeners:
            event.set()

    def rooms(self, search="", before=0):
        like = "%" + search.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
        return [dict(row) for row in self.db.execute("""
          SELECT id,agent,title,updated FROM rooms
          WHERE (?=0 OR updated<?) AND (?='' OR title LIKE ? ESCAPE '!' OR EXISTS
          (SELECT 1 FROM turns WHERE room=rooms.id AND (prompt LIKE ? ESCAPE '!' OR answer LIKE ? ESCAPE '!')))
          ORDER BY updated DESC LIMIT 51""", (before,before,search,like,like,like))]

    def history(self, room, before=0):
        rows = [dict(row) for row in self.db.execute(
            "SELECT * FROM turns WHERE room=? AND (?=0 OR id<?) ORDER BY id DESC LIMIT 26",
            (room, before, before))]
        return {"older": len(rows)>25, "items": list(reversed(rows[:25]))}

    def paused(self):
        return dict(self.db.execute("SELECT agent,reason FROM paused"))

    def send(self, agent, room, prompt):
        if agent not in MODELS or not prompt.strip() or len(prompt.encode()) > 65536 or "\0" in prompt:
            raise ProbeError("BAD_INPUT")
        if self.closing or agent in self.jobs:
            raise ProbeError("BUSY")
        if agent in self.paused():
            raise ProbeError("PAUSED")
        guard(self.path, (1+len(self.jobs))*2*MB)
        session = None
        with self.db:
            if room is None:
                title = " ".join(prompt.split())[:46]
                room = self.db.execute("INSERT INTO rooms(agent,title,updated) VALUES(?,?,0)",
                                       (agent,title)).lastrowid
            else:
                row = self.db.execute("SELECT session FROM rooms WHERE id=? AND agent=?", (room,agent)).fetchone()
                if not row:
                    raise ProbeError("ROOM_MISMATCH")
                session = row["session"]
            tid = self.db.execute("INSERT INTO turns(room,prompt,started) VALUES(?,?,?)",
                                  (room,prompt,int(time.time()))).lastrowid
            self.db.execute("UPDATE rooms SET updated=? WHERE id=?", (tid,room))
        task = asyncio.create_task(self.run(agent, room, tid, prompt, session))
        self.jobs[agent] = (room,task)
        task.add_done_callback(lambda t: self.finished(agent, tid, t))
        self.notify()
        return room

    def finished(self, agent, tid, task):
        self.jobs.pop(agent, None)
        with self.db:
            if task.cancelled() or task.exception():
                self.db.execute("UPDATE turns SET status=?,error=? WHERE id=? AND status='streaming'",
                                ("cancelled" if task.cancelled() else "error","INTERRUPTED",tid))
        if not self.jobs:
            self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.notify()

    async def run(self, agent, room, tid, prompt, session):
        started = last = time.monotonic()
        text, model, native, usage, quota, error = "", None, None, None, None, None
        status = "error"
        try:
            stream = self.provider(agent, self.path / ("work-" + agent), prompt, session)
            async with asyncio.timeout(240), aclosing(stream):
                async for kind, value in stream:
                    if kind == "session":
                        if not value or (session and value != session):
                            raise ProbeError("SESSION_MISMATCH")
                        native = value
                    elif kind == "model":
                        if self.provider is not demo and not matches_model(agent, value):
                            raise ProbeError("MODEL_MISMATCH")
                        model = value
                    elif kind == "text_delta":
                        if not isinstance(value, str) or len(text)+len(value)>64000:
                            raise ProbeError("OUTPUT_LIMIT")
                        text += value
                        now = time.monotonic()
                        if now-last >= .25:
                            guard(self.path, MB)
                            with self.db:
                                self.db.execute("UPDATE turns SET answer=? WHERE id=?", (text,tid))
                            self.notify()
                            last = now
                    elif kind == "usage_report":
                        usage = json.dumps(value)
                    elif kind == "quota":
                        quota = json.dumps(value)
                    elif kind == "turn_completed":
                        if not (text and native and model):
                            raise ProbeError("INCOMPLETE_STREAM")
                        status = "done"
                        break
                else:
                    raise ProbeError("INCOMPLETE_STREAM")
        except asyncio.CancelledError:
            status = "cancelled"
        except ProbeError as e:
            error = str(e)
        except TimeoutError:
            error = "TIMEOUT"
        except (StorageLimit, sqlite3.Error):
            error = "STORAGE_LIMIT"
        except Exception:
            error = "CLI_ERROR"
        with self.db:
            if status == "done":
                self.db.execute("UPDATE rooms SET session=? WHERE id=?", (native,room))
            if error in LIMITED:
                self.db.execute("INSERT OR REPLACE INTO paused VALUES(?,?)",(agent,error))
            self.db.execute("""UPDATE turns SET answer=?,model=?,usage=?,quota=?,status=?,error=?,duration=?
                               WHERE id=?""", (text,model,usage,quota,status,error,
                                               int((time.monotonic()-started)*1000),tid))

    async def stop(self, room=None):
        jobs = [task for rid,task in self.jobs.values() if room is None or rid == room]
        for task in jobs:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    async def close(self):
        self.closing = True
        await self.stop()
        self.db.close()
        self.lock.close()
