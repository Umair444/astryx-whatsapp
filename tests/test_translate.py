#!/usr/bin/env python3
"""The adapter's pure half: every WhatsApp quirk the old bridge handled, as one event shape for core."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapter"))
import translate as T  # noqa: E402

FAILS = []


def arm(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"\n        {detail}" if not ok else ""))
    if not ok:
        FAILS.append(name)


ME = "100000000001@s.whatsapp.net"
G = {"User": "team7", "Server": "g.us"}
P = {"User": "200000000002", "Server": "s.whatsapp.net"}
msg = lambda **kw: {"Chat": G, "ID": "ABC123", "SenderJID": P, "PushName": "Ann", "Text": "hi", **kw}  # noqa: E731

k, p = T.classify(msg(FromMe=True), {}, ME)
arm("our own send echoing back is dropped", (k, p["why"]) == ("drop", "our own send"))
k, p = T.classify(msg(FromMe=True, ReactionToID="M9", ReactionEmoji="👍", Text=""), {}, ME)
arm("a FromMe reaction is our account's holder (never 'owner': core decides)", k == "event" and p["sender"]["id"] == ME
    and p["event"] == "reaction" and p["message_id"] == "M9", p)
arm("a removed reaction says nothing", T.classify(msg(ReactionToID="M9", ReactionEmoji=""), {}, ME)[0] == "drop")
k, p = T.classify(msg(PollVote={"PollMessageID": "P1"}, FromMe=True), {}, ME)
arm("a vote from the phone itself still counts, as our account", (k, p["voter"], p["poll_id"]) == ("vote", ME, "P1"))
k, p = T.classify(msg(Poll={"Question": "Lunch?", "Options": ["yes", "no"]}), {}, ME)
arm("a person's poll becomes readable text", k == "event" and p["text"] == 'posted a poll: "Lunch?" — yes | no', p)
arm("our own poll echo is dropped", T.classify(msg(Poll={"Question": "Q"}, FromMe=True), {}, ME)[0] == "drop")
k, p = T.classify(msg(Text=""), {}, ME)
arm("an empty (undecryptable) first copy asks the store for its text, and isn't marked seen", k == "message"
    and p["need_text"] and p["need_media"])
arm("an id already delivered is dropped (its twin)", T.classify(msg(), {"ABC123": 1.0}, ME)[0] == "drop")
k, p = T.classify(msg(ID="../../etc", Text=""), {}, ME)
arm("an id that isn't a WhatsApp id is never looked up in the store", not p["need_text"] and not p["need_media"])
arm("a revoke is dropped", T.classify(msg(Revoked=True), {}, ME)[0] == "drop")
seen = {"old": 0.0, "new": 4000.0}
T.forget(seen, 4000.0)
arm("seen ids are forgotten after an hour", seen == {"new": 4000.0})

k, p = T.classify(msg(Text="hey @100000000001 lunch?", ReplyToID="R1", ReplyToDisplay="earlier"), {}, ME)
ev = T.message_event(p, {"100000000001"}, [])
arm("a message tagging our number is addressed; its reply is carried", ev["addressed"] and ev["reply_to"] == {"id": "R1", "text": "earlier"}
    and ev["sender"]["id"] == "200000000002@s.whatsapp.net", ev)
arm("@1000000000011 (a longer number) is not us", not T.addressed("@1000000000011", {}, {"100000000001"}))
arm("a reply to our message is addressed", T.addressed("ok", {"ReplyToSenderJID": {"User": "100000000001", "Server": "s.whatsapp.net"}},
                                                       {"100000000001"}))
arm("with no ids of ours known nothing is addressed (a mention-only route takes nothing, never everything)",
    not T.addressed("@100000000001", {}, set()))
k, p = T.classify(msg(Text=""), {}, ME)
arm("nothing to say: no event", T.message_event(p, {"1"}, []) is None)
ev = T.message_event(p, set(), [{"name": "a.jpg", "kind": "image", "data": "AA=="}])
arm("a file alone is a message", ev and ev["media"][0]["name"] == "a.jpg" and ev["text"] == "")

poll = {"voters": [{"jid": "200000000002@s.whatsapp.net", "name": "Ann", "selected": ["no"]}]}
arm("a vote: the voter's current choices", T.vote_event(poll, "team7@g.us", "P1", "200000000002@lid")["selected"] == ["no"])
arm("a voter who retracted: no choices", T.vote_event(poll, "team7@g.us", "P1", "300@s.whatsapp.net")["selected"] == [])
arm("no poll in the store: no event", T.vote_event(None, "c", "P1", "x") is None)
arm("a number: +, 00 and bare international forms; a national one names no country, a name is no number",
    [T.number_of(x) for x in ("+1 555-000-1234", "0015550001234", "15550001234", "0555 0001234", "Ann", "")] == ["15550001234"] * 3 + [None] * 3)
GS = [{"JID": "1@g.us", "Name": "ETL team", "LeftAt": "0001-01-01T00:00:00Z"}, {"JID": "2@g.us", "Name": "Old ETL", "LeftAt": "2026-01-01T00:00:00Z"}]
arm("groups by name, only those we are still in; an empty query names none", [g["id"] for g in T.groups_named(GS, "etl")] == ["1@g.us"]
    and T.groups_named(GS, " ") == [])
arm("a contact goes by its best name, its number last", T.person({"jid": "1@lid", "phone": "", "system_name": "Ann"})["name"] == "Ann"
    and T.person({"jid": "15550001234@s.whatsapp.net", "phone": "15550001234"})["name"] == "15550001234")
mine = T.message({"MsgID": "A", "FromMe": True, "SenderJID": "9@g.us", "SenderName": "x", "Text": "hi"})
theirs = T.message({"MsgID": "B", "FromMe": False, "SenderJID": "9@s.whatsapp.net", "Text": "yo", "MediaType": "image"})
arm("our own message names no sender (wacli keeps the chat's id there); another's names its author",
    mine["from_me"] and mine["sender"] is None and mine["sender_name"] is None and theirs["sender"] == "9@s.whatsapp.net" and theirs["media"] == "image")
arm("chats: group, person, and anything else is other", [T.chat({"jid": j})["kind"] for j in ("1@g.us", "1@lid", "1@newsletter")] == ["group", "person", "other"])

print(f"{'FAIL' if FAILS else 'PASS'}: {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
