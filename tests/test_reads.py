#!/usr/bin/env python3
"""Core's reads (adapter/server.py) with wacli stood in for: what each asks of it, and what it never asks."""
import asyncio
import json
import os
import sys
from pathlib import Path

os.environ.update(ASTRYX_PLUGIN_TOKEN="t", ASTRYX_PLUGIN_INBOUND="/nowhere")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
import server as S  # noqa: E402

FAILS, ASKED = [], []
ROWS = [{"MsgID": str(n), "FromMe": False, "SenderJID": "1@s.whatsapp.net"} for n in range(5)]


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok else ""))
    if not ok:
        FAILS.append(name)


async def wjson(*args, retry=True):
    ASKED.append(args)
    if "check" in args:
        return {"data": [{"responded": True, "registered": True, "jid": "15550001234@s.whatsapp.net"}]}
    if "messages" in args:
        at = int(args[args.index("--cursor") + 1]) if "--cursor" in args else 0
        n = int(args[args.index("--limit") + 1])
        more = at + n < len(ROWS)
        return {"data": {"messages": ROWS[at:at + n], "page": {"has_more": more, "next_cursor": str(at + n) if more else ""}}}
    return {"data": []}


async def main():
    S.wjson = wjson
    man = json.loads((Path(__file__).resolve().parents[1] / "astryx-plugin.json").read_text())
    arm("the manifest says it answers them (core asks no plugin that doesn't)", "contacts" in man["channel"]["capabilities"])
    checked = lambda: any("check" in a for a in ASKED)  # noqa: E731
    r = await S.contacts("+1 555 000 1234")
    arm("a number nobody has written to: not found, and WhatsApp is never asked about it", r == {"contacts": []} and not checked(), ASKED)
    r = await S.contacts("+1 555 000 1234", lookup=True)
    arm("typed by a person: WhatsApp is asked once", r["contacts"][0]["registered"] is True and checked(), r)
    ASKED.clear()
    await S.contacts("Ann", lookup=True)
    arm("a name is never looked up, and every other read is read-only", not checked() and all(a[0] == "--read-only" for a in ASKED), ASKED)
    got, cursor = [], ""
    while cursor is not None:
        page = await S.history("100000001@g.us", limit=2, cursor=cursor)
        got, cursor = got + [m["id"] for m in page["messages"]], page["cursor"]
    arm("the pages together are the chat: nothing skipped or repeated, and it ends", got == ["0", "1", "2", "3", "4"], got)


asyncio.run(main())
print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
