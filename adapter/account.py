"""astryx-whatsapp · account: the linked phone. The one owner of wacli's session, so its two writers never meet.

    run()                 for the container's life: `wacli sync` while a phone is linked, `wacli auth` when one is asked for
    sign_in(start)        core's fixed call: {"state": "unlinked" | "waiting" | "linked", "code", "account"}

Whether a phone is linked is always asked of wacli's store, never remembered: the owner can unlink from the phone."""
from __future__ import annotations

import asyncio
import json

RETRY = 5                                             # seconds before a sync that ended by itself starts again
ANSWER = 180                                          # seconds a code waits for a phone; wacli would renew it forever


async def events(*argv: str, on, stop: asyncio.Event | None = None) -> None:
    """Run wacli and hand each of its lifecycle events to `on(name, data)`, until it ends or `stop` is set."""
    p = await asyncio.create_subprocess_exec("wacli", "--events", *argv, stdout=asyncio.subprocess.DEVNULL,
                                             stderr=asyncio.subprocess.PIPE, limit=1 << 20)

    async def read() -> None:
        async for line in p.stderr:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                on(e.get("event"), e.get("data") or {})

    tasks = {asyncio.create_task(read())} | ({asyncio.create_task(stop.wait())} if stop else set())
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        if p.returncode is None:
            p.terminate()                             # it closes its store before it goes
        await p.wait()


class Account:
    def __init__(self, sync: list[str], on_linked, answer: float = ANSWER):
        """`sync`: wacli's sync arguments. `on_linked(jid)` is told whose account it is before each sync."""
        self._sync, self._on_linked, self._answer = sync, on_linked, answer
        self._asked, self._linking, self._code = asyncio.Event(), False, None

    async def jid(self) -> str | None:
        """The linked account, None when no phone is linked."""
        p = await asyncio.create_subprocess_exec("wacli", "--json", "--read-only", "auth", "status",
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await p.communicate()
        d = json.loads(out)["data"]
        return (d.get("linked_jid") or "") if d["authenticated"] else None

    async def sign_in(self, start: bool) -> dict:
        jid = await self.jid()
        if jid is not None:
            number = jid.split("@")[0].split(":")[0]
            return {"state": "linked", "code": None, "account": f"…{number[-4:]}" if number else None}
        if start and not self._linking:
            self._asked.set()
        return {"state": "waiting" if self._linking or self._asked.is_set() else "unlinked", "code": self._code, "account": None}

    async def run(self) -> None:
        while True:
            if (jid := await self.jid()) is not None:
                self._on_linked(jid)
                await events("sync", *self._sync, on=lambda *_: None, stop=self._asked)
                if not self._asked.is_set():
                    await asyncio.sleep(RETRY)
            else:
                await self._asked.wait()
                await self._link()

    async def _link(self) -> None:
        unanswered = asyncio.Event()
        limit = asyncio.get_running_loop().call_later(self._answer, unanswered.set)

        def on(name: str, data: dict) -> None:
            if name == "qr_code":
                self._code = str(data.get("code") or "") or None
            elif name == "connected":
                self._code = None
                limit.cancel()                        # a phone answered: its first sync takes the time it takes

        self._linking = True
        self._asked.clear()
        try:
            await events("auth", on=on, stop=unanswered)      # linked, it ends once its first sync goes quiet
        finally:
            limit.cancel()
            self._linking, self._code = False, None
