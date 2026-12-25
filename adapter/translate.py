"""astryx-whatsapp · translate: one wacli webhook event -> what the adapter does. Pure (tests/test_translate.py).

WhatsApp's quirks live here, so core sees one plain event shape (astryx.plugins.channel.parse):

  - our own sends echo back as FromMe: dropped. A FromMe REACTION or poll VOTE is the linked account's holder acting
    from the phone: it is passed on as our own account (core decides who that is; this never says "owner")
  - a message WhatsApp couldn't decrypt arrives EMPTY first and its decrypted twin later with the SAME id: an id is
    marked seen only once it carries something, and an empty one asks the store for its text
  - a captioned document's webhook can omit its media: the store is asked for its type
  - `addressed`: the message tags our number or LID, or replies to our message (a mention-only route's test)
  - a poll a person posts becomes readable text; a vote asks the store for the voter's current choices
"""
from __future__ import annotations

import re

SEEN_TTL = 3600
MSGID_OK = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{0,127}")   # a store path and an argv element: nothing else is fetched


def jid(v) -> str:
    if isinstance(v, dict):
        return f"{v.get('User', '')}@{v.get('Server', '')}" if v.get("User") else ""
    return str(v or "")


def digits(j: str) -> str:
    return j.split("@")[0].split(":")[0]


def addressed(text: str, m: dict, self_ids: set[str]) -> bool:
    """It tags one of our ids (@<digits>) or replies to a message we sent. With no ids known nothing can be told apart:
    False (a mention-only route then takes nothing, never everything)."""
    if not self_ids:
        return False
    if any(re.search(rf"@{i}(?!\d)", text or "") for i in self_ids):
        return True
    return digits(jid(m.get("ReplyToSenderJID"))) in self_ids


def forget(seen: dict, now: float) -> None:
    for k in [k for k, t in seen.items() if now - t > SEEN_TTL]:
        del seen[k]


def classify(m: dict, seen: dict, self_jid: str) -> tuple[str, dict]:
    """The first look at an event: ("drop", {why}) | ("vote", {chat, poll_id, voter}) | ("event", core event) |
    ("message", {chat, id, sender, name, text, media_type, need_text, need_media, …}): a message still to complete
    (its stored text or media), then `message_event`."""
    chat, msgid = jid(m.get("Chat")), str(m.get("ID") or "")
    if not chat:
        return "drop", {"why": "no chat"}
    if msgid and msgid in seen:
        return "drop", {"why": "seen"}
    sender = self_jid if m.get("FromMe") else jid(m.get("SenderJID"))
    pv = m.get("PollVote") or {}
    if pv.get("PollMessageID"):
        return "vote", {"chat": chat, "poll_id": str(pv["PollMessageID"]), "voter": sender}
    pc = m.get("Poll") or {}
    if pc.get("Question"):
        if m.get("FromMe"):
            return "drop", {"why": "our own poll"}
        text = f'posted a poll: "{pc["Question"]}" — ' + " | ".join(map(str, pc.get("Options") or []))
        return "event", {"event": "message", "chat": chat, "message_id": msgid, "text": text,
                         "sender": {"id": sender, "name": str(m.get("PushName") or "")}}
    if m.get("ReactionToID"):
        emoji = str(m.get("ReactionEmoji") or "").strip()
        if not emoji:
            return "drop", {"why": "a reaction removed"}
        return "event", {"event": "reaction", "chat": chat, "message_id": str(m["ReactionToID"]), "emoji": emoji,
                         "sender": {"id": sender}}
    if m.get("FromMe"):
        return "drop", {"why": "our own send"}
    if m.get("Revoked"):
        return "drop", {"why": "revoked"}
    media = str((m.get("Media") or {}).get("Type") or m.get("MediaType") or "").strip()
    text = str(m.get("Text") or "").strip()
    ok_id = bool(MSGID_OK.fullmatch(msgid))
    return "message", {"chat": chat, "id": msgid, "sender": sender, "name": str(m.get("PushName") or ""),
                       "text": text, "media_type": media, "need_media": ok_id and not media,
                       "need_text": ok_id and not text, "m": m}


def message_event(p: dict, self_ids: set[str], files: list[dict]) -> dict | None:
    """A completed message -> core's event, or None when there is nothing to say. `files`: [{name, kind, data}]."""
    if not p["text"] and not files:
        return None
    m = p["m"]
    ev = {"event": "message", "chat": p["chat"], "message_id": p["id"], "text": p["text"],
          "sender": {"id": p["sender"], "name": p["name"]}, "addressed": addressed(p["text"], m, self_ids)}
    if files:
        ev["media"] = files
    if m.get("ReplyToID"):
        ev["reply_to"] = {"id": str(m["ReplyToID"]), "text": str(m.get("ReplyToDisplay") or "").strip()}
    return ev


def vote_event(poll: dict | None, chat: str, poll_id: str, voter: str) -> dict | None:
    """The store's poll (`wacli poll show`) -> the voter's CURRENT choices as core's event."""
    if not poll:
        return None
    me = next((v for v in poll.get("voters") or [] if digits(str(v.get("jid") or "")) == digits(voter)), None)
    return {"event": "poll_vote", "chat": chat, "poll_id": poll_id, "sender": {"id": voter, "name": (me or {}).get("name", "")},
            "selected": list((me or {}).get("selected") or [])}


# ------------------------------------------------------------------------------------- core's reads: contacts, chats, history
def number_of(query: str) -> str | None:
    """The digits of a phone number typed into a search, in international form (+92…, 0092… or 92…), or None. A national
    0… form names no country, so it is not guessed."""
    t = re.sub(r"[\s().-]", "", query or "")
    t = t[2:] if t.startswith("00") else t[1:] if t.startswith("+") else "" if t.startswith("0") else t
    return t if re.fullmatch(r"\d{8,15}", t) else None


def person(c: dict) -> dict:
    return {"id": c.get("jid") or "", "kind": "person", "number": c.get("phone") or None,
            "name": c.get("name") or c.get("alias") or c.get("system_name") or c.get("phone") or c.get("jid") or ""}


def groups_named(groups: list[dict], query: str) -> list[dict]:
    """The groups we are still in whose name holds `query`."""
    q = (query or "").strip().lower()
    return [{"id": g["JID"], "kind": "group", "number": None, "name": g.get("Name") or ""} for g in groups
            if q and g.get("JID") and q in (g.get("Name") or "").lower() and str(g.get("LeftAt") or "0001-").startswith("0001-")]


def chat(c: dict) -> dict:
    kind = {"g.us": "group", "s.whatsapp.net": "person", "lid": "person"}.get(str(c.get("jid")).split("@")[-1], "other")
    return {"id": c["jid"], "kind": kind, "name": c.get("name") or "", "last": c.get("last_message_ts") or None}


def message(m: dict) -> dict:
    """One stored message for core. `from_me` says it is the linked account's; only when it isn't does `sender` name an
    author (wacli keeps the chat's own id there on our messages from before the link), so it is null on ours."""
    mine = bool(m.get("FromMe"))
    return {"id": m["MsgID"], "at": m.get("Timestamp"), "from_me": mine, "sender": None if mine else m.get("SenderJID") or None,
            "sender_name": None if mine else m.get("SenderName") or None, "text": m.get("Text") or "", "media": m.get("MediaType") or None}
