#!/bin/sh
# astryx-whatsapp: `wacli sync` and the adapter, side by side. A fresh webhook secret every start, in memory only: the
# hook listens on this container's own loopback, so nothing outside can reach it either way.
set -eu
mkdir -p /data/home /data/store /data/state /data/config /data/cache
if [ "${1:-}" = "auth" ]; then exec wacli auth; fi            # the QR, once: docker run -it … auth
tools_only() {  # serve the MCP adapter alone, so the owner can review the tools (no sync, no hook)
  echo "whatsapp: $1; serving the tools only" >&2
  export HOOK_SECRET="unlinked" WA_SELF_JID=""
  cd /app/adapter && exec /app/venv/bin/python server.py
}
# astryx's review runs us with --network none: only loopback exists, so sync could never dial (a restart loop)
[ -n "$(ls /sys/class/net | grep -vx lo)" ] || tools_only "no network (astryx is reviewing the tools)"
# our own account, read BEFORE sync holds the store (a lock would otherwise lose it for the container's life).
# `auth status` exits 0 when NOT linked too ({"authenticated": false}): its answer decides, never its exit code.
WA_AUTH="$(wacli --json auth status 2>/dev/null)" || WA_AUTH=""
WA_SELF_JID="$(printf '%s' "$WA_AUTH" | /app/venv/bin/python -c '
import json, sys
try:
    d = json.load(sys.stdin); d = d.get("data") or d
except ValueError:
    d = {}
if d.get("authenticated") is True or d.get("Authenticated") is True:
    print(d.get("linked_jid") or d.get("LinkedJID") or "-")')"
[ -n "$WA_SELF_JID" ] || tools_only "not linked yet (scan the QR: the plugin's login: qr)"
[ "$WA_SELF_JID" != "-" ] || WA_SELF_JID=""
export WA_SELF_JID
HOOK_PORT="${HOOK_PORT:-8477}"
HOOK_SECRET="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
export HOOK_PORT HOOK_SECRET
wacli sync --follow --download-media --webhook "http://127.0.0.1:$HOOK_PORT/hook" \
  --webhook-secret "$HOOK_SECRET" --webhook-allow-private &
SYNC=$!
cd /app/adapter
/app/venv/bin/python server.py &
ADAPTER=$!
# either one ending ends the container; its restart policy brings both back together
while kill -0 "$SYNC" 2>/dev/null && kill -0 "$ADAPTER" 2>/dev/null; do sleep 5; done
kill "$SYNC" "$ADAPTER" 2>/dev/null || true
exit 1
