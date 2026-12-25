#!/bin/sh
# astryx-whatsapp: `wacli sync` and the adapter, side by side. A fresh webhook secret every start, in memory only: the
# hook listens on this container's own loopback, so nothing outside can reach it either way.
set -eu
mkdir -p /data/home /data/store /data/state /data/config /data/cache
if [ "${1:-}" = "auth" ]; then exec wacli auth; fi            # the QR, once: docker run -it … auth
# our own account, read BEFORE sync holds the store (a lock would otherwise lose it for the container's life). `auth status`
# exits 0 whether or not a phone is linked: its answer says which
if ! WA_SELF_JID="$(wacli --json auth status 2>/dev/null | /app/venv/bin/python -c '
import json, sys
d = json.load(sys.stdin)["data"]
print(d.get("linked_jid") or "")
sys.exit(not d["authenticated"])' 2>/dev/null)"; then
  # not linked yet: serve the MCP adapter alone, so the owner can review the tools before scanning the QR
  echo "whatsapp: not linked yet (scan the QR: the plugin's login: qr); serving the tools only" >&2
  export HOOK_SECRET="unlinked" WA_SELF_JID=""
  cd /app/adapter && exec /app/venv/bin/python server.py
fi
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
