#!/usr/bin/env python3
"""A message's way in (adapter/server.py `handle`, `to_core`), as astryx's own bridge has it (its tests/test_wa_hook_dedup,
test_wa_media, test_wa_reactions, test_wa_tagged). wacli's store and core are stood in for; the waits are scaled down.

  H  an EMPTY event (WhatsApp couldn't decrypt it yet) and its real twin of the same id: one message, whichever way they race
  M  the file: named by the webhook or only by the store; one still arriving is waited past; one that never lands, is too
     large, or whose id is no id is SAID; nothing outside the message's own folder is ever read
  O  the rest: a reaction and a removed one, our own echo, whether we were addressed
  C  core restarting loses nothing; a core that may have taken it is never sent it twice; no core at all is no error"""
import asyncio
import base64
import os
import sys
import tempfile
from pathlib import Path

import httpx

TMP = Path(tempfile.mkdtemp(prefix="wain-"))
os.environ.update(ASTRYX_PLUGIN_TOKEN="t", ASTRYX_PLUGIN_INBOUND=str(TMP / "in.sock"), ASTRYX_PLUGIN_DATA=str(TMP))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
import server as S  # noqa: E402

FAILS, GOT = [], []
GROUP, ANN, US = "100000001@g.us", "15550001@" + "s.whatsapp.net", "15559999"
STORE: dict[str, dict] = {}                          # wacli's own copy, by message id


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok else ""))
    if not ok:
        FAILS.append(name)


async def wjson(*args, retry=True):
    return {"data": STORE.get(args[args.index("--id") + 1], {})}


async def core(ev):
    GOT.append(ev)


real_sleep, real_core = asyncio.sleep, S.to_core


async def quick(s):
    await real_sleep(s / 100)


def event(i, text="", **k):
    return {"Chat": GROUP, "ID": i, "SenderJID": ANN, "PushName": "Ann", "Text": text, **k}


def put(i, name, data, chat=GROUP):
    d = TMP / "store" / "media" / chat.replace("@", "_") / i / "document"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_bytes(data)


async def came(*events):
    """What reached core for these events, handled as wacli posts them: each starts before the last has finished."""
    GOT.clear()
    tasks = []
    for e in events:
        tasks.append(asyncio.create_task(S.handle(e)))
        await real_sleep(0.03)
    await asyncio.gather(*tasks)
    return list(GOT)


def texts(evs):
    return [e.get("text") for e in evs]


async def main():
    S.wjson, S.to_core, S.asyncio.sleep = wjson, core, quick
    S.SELF.update(jid=f"{US}@s.whatsapp.net", ids={US})

    arm("H an empty event the store can't fill is nothing; its twin, later, is the message",
        texts(await came(event("A1")) + await came(event("A1", "hello"))) == ["hello"])
    STORE["A2"] = {"Text": "from the store"}
    arm("H an empty event the store can fill is that message", texts(await came(event("A2"))) == ["from the store"])
    got = await came(event("A3"), event("A3", "hello"))
    arm("H the twin lands while the empty one still waits: one message", texts(got) == ["hello"], got)
    arm("H the same event posted twice is one message", texts(await came(event("A4", "once"), event("A4", "once"))) == ["once"])

    STORE["B1"] = {"MediaType": "document"}
    put("B1", "resume.pdf", b"pdf")
    [ev] = await came(event("B1", "my CV"))
    arm("M a captioned file the webhook doesn't name is found, under its own name", ev["text"] == "my CV"
        and ev["media"] == [{"name": "resume.pdf", "kind": "document", "data": base64.b64encode(b"pdf").decode()}], ev)
    put("B2", ".wacli-download-77", b"half")
    late = asyncio.create_task(real_sleep(0.06))
    late.add_done_callback(lambda _: put("B2", "voice.ogg", b"whole"))
    [ev] = await came(event("B2", Media={"Type": "audio"}))
    arm("M a file still arriving is waited past, never taken half", ev["media"][0]["name"] == "voice.ogg", ev)
    [ev] = await came(event("B3", "see this", Media={"Type": "video"}))
    arm("M one that never lands is said, beside its caption", ev["text"].startswith("see this\n<video attached") and "media" not in ev, ev)
    S.MEDIA_MAX, was = 3, S.MEDIA_MAX
    put("B4", "big.mp4", b"12345")
    [ev] = await came(event("B4", Media={"Type": "video"}))
    S.MEDIA_MAX = was
    arm("M one too large to pass on is said", "too large" in ev["text"] and "media" not in ev, ev)
    (TMP / "store" / "session.db").write_bytes(b"the keys")
    [ev] = await came(event("../..", Media={"Type": "document"}))
    arm("M an id that is no id opens no path: refused, and said", "refused" in ev["text"] and "media" not in ev, ev)

    [ev] = await came(event("C1", ReactionToID="m1", ReactionEmoji="👍"))
    arm("O a reaction names the message it is on", (ev["event"], ev["message_id"], ev["emoji"]) == ("reaction", "m1", "👍"), ev)
    arm("O one taken back, and our own echo, are nothing", not await came(event("C2", ReactionToID="m1"), event("C3", "x", FromMe=True)))
    said = await came(event("C4", f"@{US} hi"), event("C5", f"@{US}0 hi"), event("C6", "hi", ReplyToSenderJID=f"{US}@s.whatsapp.net"))
    arm("O addressed: a tag of us, or a reply to us; never a longer number", [e["addressed"] for e in said] == [True, False, True], said)

    S.to_core, tries, answers = real_core, [], []

    class Client:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass

        async def post(self, *_a, **_k):
            tries.append(1)
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return httpx.Response(a)
    S.httpx.AsyncClient = Client
    await S.to_core({"event": "message"})
    arm("C no core takes this channel's messages: not even tried", not tries)
    Path(S.INBOUND).touch()
    answers[:] = [httpx.ConnectError("refused"), httpx.ConnectError("refused"), 200]
    await S.to_core({"event": "message"})
    arm("C core restarting: tried again until it is taken, once", len(tries) == 3 and not answers, tries)
    tries.clear()
    answers[:] = [httpx.ReadTimeout("slow"), 200]
    try:
        await S.to_core({"event": "message"})
    except httpx.ReadTimeout:
        pass
    arm("C a core that may have taken it is never sent it again", len(tries) == 1, tries)


asyncio.run(main())
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
