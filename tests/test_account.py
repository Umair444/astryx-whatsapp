#!/usr/bin/env python3
"""The phone link (adapter/account.py) against a stand-in wacli: a script whose store is a folder this test writes in."""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
import account  # noqa: E402
from account import Account  # noqa: E402

FAILS = []
T = Path(tempfile.mkdtemp(prefix="account-"))
(T / "wacli").write_text(f"""#!{sys.executable}
import json, pathlib, signal, sys, time
T = pathlib.Path({str(T)!r})
linked = T / "linked"
if "status" in sys.argv:
    if (T / "garbled").exists():
        print((T / "garbled").read_text())
        sys.exit("store is locked")
    blink = T / "blink"                               # one status read that is wrong
    wrong = blink.exists()
    blink.unlink(missing_ok=True)
    print(json.dumps({{"data": {{"authenticated": linked.exists() and not wrong, "linked_jid": "15550001234:7@s.whatsapp.net"}}}}))
    sys.exit()
kind = "auth" if "auth" in sys.argv else "sync"
signal.signal(signal.SIGTERM, lambda *_: sys.exit())
with (T / "log").open("a") as f:
    f.write(kind + ("+BOTH" if (T / "running").exists() else "") + "\\n")
(T / "running").touch()
emit = lambda e, **d: print(json.dumps({{"event": e, "data": d}}), file=sys.stderr, flush=True)
try:
    print("a line that is not an event", file=sys.stderr, flush=True)
    seen = 0
    while kind == "sync" or not (T / "answer").exists():
        if kind == "auth" and (n := int((T / "code").read_text())) != seen:
            seen = n
            emit("qr_code", code=f"code-{{n}}")
        time.sleep(.02)
    if (T / "answer").read_text() == "yes":
        linked.touch()
        emit("connected")
        while (T / "syncing").exists():
            time.sleep(.02)
finally:
    (T / "running").unlink()
""")
(T / "wacli").chmod(0o755)
os.environ["PATH"] = f"{T}:{os.environ['PATH']}"


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok else ""))
    if not ok:
        FAILS.append(name)


def ran() -> list[str]:
    return (T / "log").read_text().split() if (T / "log").exists() else []


async def main():
    told = []
    account.RETRY = .2
    a = Account(["--follow"], told.append, answer=2)

    async def until(what, cond):
        for _ in range(500):
            if (got := cond(await a.sign_in(False))):
                return got
            await asyncio.sleep(.02)
        arm(f"waited 10 s for: {what}", False, (await a.sign_in(False), ran()))

    (T / "code").write_text("1")
    life = asyncio.create_task(a.run())
    for said in ("", '{"success": false, "data": null}'):
        (T / "garbled").write_text(said)
        await asyncio.sleep(.5)
    try:
        s = await a.sign_in(False)
    except TypeError:
        s = "no answer"
    (T / "garbled").unlink()
    arm("wacli gives no answer: nothing is claimed, and the link goes on once it does", s == "no answer" and not life.done(), s)
    s = await a.sign_in(False)
    arm("no phone: unlinked, and nothing runs until the owner asks", s == {"state": "unlinked", "code": None, "account": None} and not ran(), (s, ran()))
    s = await a.sign_in(True)
    arm("asked: waiting at once, before there is a code", s["state"] == "waiting", s)
    await until("the first code", lambda s: s["code"] == "code-1")
    (T / "code").write_text("2")
    arm("the code is always the newest", await until("the next code", lambda s: s["code"] == "code-2"))
    arm("nobody scans: the sign-in ends, with no code left, though wacli would go on forever",
        await until("the end", lambda s: s["state"] == "unlinked" and s["code"] is None) and not (T / "running").exists())
    arm("... and sync never ran", ran() == ["auth"], ran())

    (T / "syncing").touch()
    await a.sign_in(True)
    await until("a code", lambda s: s["code"])
    await a.sign_in(True)                             # the window opened again: the same sign-in, not a second one
    (T / "answer").write_text("yes")
    arm("scanned: linked while its first sync still runs, the account by its last digits",
        await until("linked", lambda s: s == {"state": "linked", "code": None, "account": "…1234"}) and ran()[-1] == "auth", ran())
    await asyncio.sleep(2.5)
    arm("a first sync longer than the limit is not cut", (T / "running").exists() and ran()[-1] == "auth", ran())
    (T / "syncing").unlink()
    await until("sync", lambda _: ran()[-1] == "sync" and (T / "running").exists())
    arm("then sync runs, told whose account it is", told == ["15550001234:7@s.whatsapp.net"], told)
    s = await a.sign_in(True)
    await asyncio.sleep(.5)
    arm("asking again, before or after the link, starts nothing new: one sync, still running", s["state"] == "linked"
        and ran() == ["auth", "auth", "sync"] and (T / "running").exists(), ran())

    (T / "blink").touch()
    n = len(told)                                     # one word for each start of sync, however soon it is stopped
    await a.sign_in(True)                             # the page asked in the one moment the status was wrong
    await asyncio.sleep(1)
    arm("one wrong status while linked: sync starts again once, never in a loop", len(told) - n <= 1
        and (await a.sign_in(False))["state"] == "linked", f"{len(told) - n} starts in a second")

    (T / "linked").unlink()
    (T / "answer").unlink()
    arm("unlinked on the phone: it says so at once, though sync still runs", (await a.sign_in(False))["state"] == "unlinked" and (T / "running").exists())
    await a.sign_in(True)
    await until("a code after an unlink", lambda s: s["code"])
    arm("asked again: sync ends first, then a new code", ran()[-2:] == ["sync", "auth"], ran())
    arm("wacli's two writers never ran together", not any("BOTH" in x for x in ran()), ran())
    life.cancel()
    await asyncio.gather(life, return_exceptions=True)
    arm("the plugin stops: wacli stops with it", not (T / "running").exists())


asyncio.run(main())
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
