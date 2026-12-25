"""astryx-whatsapp · server: WhatsApp as an astryx channel plugin. It runs wacli (account.py) and speaks for it.

  MCP (on $ASTRYX_PLUGIN_SOCKET)   core's fixed channel calls: send, edit, unsend, typing, react, poll -> wacli;
                                    and core's own questions, astryx_*: its sign-in, contacts, chats and history
  /hook (127.0.0.1:$HOOK_PORT)      wacli's webhook (HMAC with a secret made at start) -> translate -> core's inbound
                                    socket ($ASTRYX_PLUGIN_INBOUND) with the install's token

Nothing here holds the org's database or its .env: the container sees only /data (wacli's store, its own) and core's
read-only folder with the inbound socket."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from contextlib import suppress
from pathlib import Path

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

import translate as T
from account import Account

DATA = Path(os.environ.get("ASTRYX_PLUGIN_DATA", "/data"))
TOKEN = os.environ["ASTRYX_PLUGIN_TOKEN"]
INBOUND = os.environ["ASTRYX_PLUGIN_INBOUND"]
HOOK_PORT = 8477                                      # this container's own loopback
SECRET = secrets.token_hex(32)                        # signs wacli's posts to /hook; new every start, in memory only
MEDIA_MAX = 24 * 1024 * 1024
TRANSIENT = re.compile(r"store is locked|status 429|rate-overlimit", re.I)
WAITS = (2, 5, 15, 30)
CORE_WAITS = (1, 2, 5, 10, 30, 60, 60, 120, 300)
SELF = {"jid": "", "ids": {x for x in os.environ.get("WA_SELF_IDS", "").split(",") if x.strip().isdigit()}}
SEEN: dict[str, float] = {}
TASKS: set = set()                                    # a running hook's task, held so it is never collected mid-flight


# ------------------------------------------------------------------------------------------------------------ wacli
async def wacli(*args: str, retry: bool = True) -> str:
    """One wacli call; a transient failure (the store's lock, WhatsApp's 429) is retried, judged on the LAST stderr
    line only (an earlier 429 warning before a send that then timed out must never be retried: a double send)."""
    for attempt, wait in enumerate((*(WAITS if retry else ()), None)):
        p = await asyncio.create_subprocess_exec("wacli", *args, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(p.communicate(), timeout=60)
        except asyncio.TimeoutError:
            p.kill()                                # never left holding the store's lock
            await p.wait()
            raise RuntimeError(f"wacli {' '.join(args[1:3])}: timed out")
        if p.returncode == 0:
            return out.decode(errors="replace")
        last = (err.decode(errors="replace").strip().splitlines() or [""])[-1][:200]
        if wait is None or not TRANSIENT.search(last):
            raise RuntimeError(f"wacli {' '.join(args[1:3])}: {last}")
        await asyncio.sleep(wait)


async def wjson(*args: str, retry: bool = True):
    return json.loads(await wacli("--json", *args, retry=retry))


def find_id(obj) -> str | None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == "id" and isinstance(v, str) and v:
                return v
            if (got := find_id(v)):
                return got
    elif isinstance(obj, list):
        for v in obj:
            if (got := find_id(v)):
                return got
    return None


JID = re.compile(r"[0-9A-Za-z.-]{3,40}@(s\.whatsapp\.net|g\.us|lid)")


def addressable(chat: str) -> str:
    """A JID only: wacli's --to also takes a contact NAME and matches it fuzzily (2026-07-25: a brief reached a
    stranger). Core refuses such ids too; this is the second wall, at the platform."""
    if not JID.fullmatch(chat or ""):
        raise ValueError(f"{chat!r} is not a WhatsApp chat id")
    return chat


# -------------------------------------------------------------------------------------------------------------- MCP
mcp = FastMCP("whatsapp", stateless_http=True, log_level="WARNING")


@mcp.tool()
async def send(chat: str, text: str = "", file: dict | None = None) -> dict:
    """Send text, or one file ({name, data: base64}), to a chat."""
    chat = addressable(chat)
    if file:
        name = Path(str(file.get("name") or "file")).name[:120] or "file"
        out = DATA / "astryx-outbox"
        out.mkdir(exist_ok=True)
        dst = out / f"{int(time.time() * 1000)}-{name}"
        dst.write_bytes(base64.b64decode(file.get("data") or "", validate=True))
        try:
            return {"message_id": find_id(await wjson("send", "file", "--to", chat, "--file", str(dst)))}
        finally:
            dst.unlink(missing_ok=True)
    return {"message_id": find_id(await wjson("send", "text", "--to", chat, "--message", text))}


@mcp.tool()
async def edit(chat: str, message_id: str, text: str) -> dict:
    """Replace a message's text (WhatsApp: within 15 minutes of sending)."""
    await wacli("messages", "edit", "--chat", addressable(chat), "--id", message_id, "--message", text)
    return {"message_id": message_id}


@mcp.tool()
async def unsend(chat: str, message_id: str) -> dict:
    """Revoke a message (it leaves a "this message was deleted" trace)."""
    await wacli("messages", "revoke", "--chat", addressable(chat), "--id", message_id)
    return {"message_id": message_id}


@mcp.tool()
async def typing(chat: str) -> dict:
    """Show that we are typing."""
    await wacli("presence", "typing", "--to", addressable(chat), retry=False)
    return {}


@mcp.tool()
async def react(chat: str, message_id: str, emoji: str) -> dict:
    """React to a message."""
    await wacli("send", "react", "--to", addressable(chat), "--id", message_id, "--reaction", emoji)
    return {"message_id": message_id}


@mcp.tool()
async def poll(chat: str, question: str, options: list[str], multi: int = 1) -> dict:
    """Post a native poll; its id is the poll's message id."""
    args = ["send", "poll", "--to", addressable(chat), "--question", question]
    for o in options:
        args += ["--option", o]
    if multi != 1:
        args += ["--multi", str(multi)]
    pid = find_id(await wjson(*args))
    if not pid:
        raise RuntimeError("wacli returned no id for the poll: its votes could never come back")
    return {"message_id": pid, "poll_id": pid}


def whoami(jid: str) -> None:
    """Our own account: a FromMe reaction or vote is its holder's, and a mention-only route tests its number."""
    SELF["jid"] = jid
    if T.digits(jid).isdigit():
        SELF["ids"].add(T.digits(jid))


ACCOUNT = Account(["--follow", "--download-media", "--webhook", f"http://127.0.0.1:{HOOK_PORT}/hook",
                   "--webhook-secret", SECRET, "--webhook-allow-private"], whoami)


@mcp.tool(name="astryx_sign_in")
async def sign_in(start: bool = False) -> dict:
    """Core's: is a phone linked, and the code to scan when one is being linked. `start` asks for a code."""
    return await ACCOUNT.sign_in(start)


# core's reads. They hold people's names, numbers and words, so core asks them and no agent may
@mcp.tool(name="astryx_contacts")
async def contacts(query: str, lookup: bool = False) -> dict:
    """Core's: the people and groups whose name holds `query`. `lookup` also asks WhatsApp itself about a phone number nobody
    has written to: only for one a person typed, never in a sweep (bulk lookups get an account banned)."""
    groups, people = await asyncio.gather(wjson("--read-only", "groups", "list", "--limit", "1000000"),
                                          wjson("--read-only", "contacts", "search", query))
    out = T.groups_named(groups.get("data") or [], query) + [T.person(c) for c in people.get("data") or []]
    n = T.number_of(query) if lookup else None
    if n and not any((c["number"] or "").lstrip("+") == n or c["id"] == f"{n}@s.whatsapp.net" for c in out):
        out.append(await registered(n))
    return {"contacts": out}


async def registered(n: str) -> dict:
    """A number nobody has written to: whether WhatsApp knows it. One try, a person is waiting; None is "couldn't ask"."""
    try:
        rows = (await wjson("contacts", "check", f"+{n}", retry=False)).get("data") or []
        r = next(x for x in rows if x.get("responded"))
    except (RuntimeError, ValueError, StopIteration):
        r = {}
    return {"id": r.get("jid") or f"{n}@s.whatsapp.net", "kind": "person", "number": n, "name": f"+{n}", "registered": r.get("registered")}


@mcp.tool(name="astryx_chats")
async def chats() -> dict:
    """Core's: every chat, the latest first."""
    return {"chats": [T.chat(c) for c in (await wjson("--read-only", "chats", "list", "--limit", "1000000")).get("data") or []]}


@mcp.tool(name="astryx_history")
async def history(chat: str, limit: int = 200, cursor: str = "") -> dict:
    """Core's: a chat's messages, the newest first, and the `cursor` that continues them (null at the end)."""
    d = (await wjson("--read-only", "messages", "list", "--chat", addressable(chat), "--limit", str(min(max(limit, 1), 1000)),
                     *(("--cursor", cursor) if cursor else ())))["data"]
    return {"messages": [T.message(m) for m in d.get("messages") or []], "cursor": (d.get("page") or {}).get("next_cursor") or None}


# ------------------------------------------------------------------------------------------------------------- hook
async def to_core(ev: dict) -> None:
    """The event, to core's inbound socket. Core restarting is no reason to lose a message: while its socket is there and
    doesn't answer, it is tried again (CORE_WAITS, about ten minutes), each message by itself: after a restart two can arrive
    in the other order. No socket: no core takes this channel's messages."""
    for wait in (*CORE_WAITS, None):
        if not Path(INBOUND).exists():
            return
        try:
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=INBOUND), timeout=30) as c:
                r = await c.post("http://core/in", json=ev, headers={"authorization": f"Bearer {TOKEN}"})
        except httpx.ConnectError:                      # not taken: a timeout after that might have been, so it isn't repeated
            if wait is None:
                print("whatsapp: core never came back; a message was not delivered", flush=True)
                return
            await asyncio.sleep(wait)
            continue
        if r.status_code >= 400:
            print(f"whatsapp: core refused an event ({r.status_code}): {r.text[:200]}", flush=True)
        return


async def stored(chat: str, msgid: str, key: str, waits=(0,)) -> str:
    for w in waits:
        await asyncio.sleep(w)
        try:
            d = (await wjson("messages", "show", "--chat", chat, "--id", msgid, retry=False)).get("data") or {}
        except Exception:  # noqa: BLE001
            continue
        if (v := str(d.get(key) or "").strip()):
            return v
    return ""


async def file_of(chat: str, msgid: str, kind: str) -> tuple[list[dict], str]:
    """([the file `sync --download-media` saved under store/media/<chat>/<id>/, as base64], "") once it is whole, or ([], why
    there is none, in the message's own place): an attachment that doesn't arrive is said, never dropped."""
    if not (T.MSGID_OK.fullmatch(msgid) and JID.fullmatch(chat)):   # about to be a path, and the id is the sender's own string
        return [], f"<{kind} attached, refused: not a WhatsApp message's id>"
    base = DATA / "store" / "media" / chat.replace("@", "_") / msgid
    for _ in range(20):
        whole = [p for p in base.rglob("*") if p.is_file() and not p.name.startswith(".wacli-download-")]   # still arriving
        if whole:
            size = whole[0].stat().st_size
            if size > MEDIA_MAX:
                return [], f"<{kind} attached, too large to pass on ({size // 2**20} MB)>"
            return [{"name": whole[0].name, "kind": kind, "data": base64.b64encode(whole[0].read_bytes()).decode()}], ""
        await asyncio.sleep(1)
    return [], f"<{kind} attached, but its file never arrived>"


async def handle(m: dict) -> None:
    now = time.time()
    T.forget(SEEN, now)
    kind, p = T.classify(m, SEEN, SELF["jid"])
    if kind == "drop":
        return
    if kind == "vote":
        try:
            poll_ = (await wjson("poll", "show", "--to", p["chat"], "--id", p["poll_id"], retry=False)).get("data")
        except Exception:  # noqa: BLE001
            poll_ = None
        ev = T.vote_event(poll_, p["chat"], p["poll_id"], p["voter"])
    elif kind == "event":
        ev = p
    else:
        if p["need_media"]:
            p["media_type"] = await stored(p["chat"], p["id"], "MediaType")
        files, missing = await file_of(p["chat"], p["id"], p["media_type"]) if p["media_type"] and p["id"] else ([], "")
        p["text"] = "\n".join(filter(None, (p["text"], missing)))
        if not p["text"] and not files and p["need_text"]:
            p["text"] = await stored(p["chat"], p["id"], "Text", waits=(2, 5, 12))
        if p["id"] and p["id"] in SEEN:             # its twin landed while we waited
            return
        ev = T.message_event(p, SELF["ids"], files)
    if ev is None:
        return
    if m.get("ID"):
        SEEN[str(m["ID"])] = now
    await to_core(ev)


async def hook(request: Request) -> Response:
    body = await request.body()
    want = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get("X-Wacli-Signature", ""), want):
        return Response(status_code=403)
    try:
        m = json.loads(body)
    except ValueError:
        return Response(status_code=400)
    t = asyncio.get_running_loop().create_task(handle(m))  # wacli gives a POST 5 s; the store lookups outlive it
    TASKS.add(t)
    t.add_done_callback(TASKS.discard)
    return JSONResponse({"ok": True})


async def main() -> None:
    import socket
    app = Starlette(routes=[Route("/hook", hook, methods=["POST"]), Mount("/", app=mcp.streamable_http_app())],
                    lifespan=lambda app: mcp.session_manager.run())
    sock = Path(os.environ["ASTRYX_PLUGIN_SOCKET"])
    sock.unlink(missing_ok=True)
    u = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    u.bind(str(sock))
    t = socket.create_server(("127.0.0.1", HOOK_PORT))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    account = asyncio.create_task(ACCOUNT.run())
    account.add_done_callback(lambda _: setattr(server, "should_exit", True))   # nothing arrives without it: end whole
    await server.serve(sockets=[u, t])
    account.cancel()
    with suppress(asyncio.CancelledError):
        await account                                      # what ended it, if it ended by itself: docker starts us again


if __name__ == "__main__":
    for d in ("home", "store", "state", "config", "cache"):    # wacli's folders (Dockerfile), under our one writable mount
        (DATA / d).mkdir(parents=True, exist_ok=True)
    asyncio.run(main())
