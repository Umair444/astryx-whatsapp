# astryx-whatsapp

WhatsApp as an [astryx](https://github.com/Umair444/astryx) channel plugin. WhatsApp has no webhook: it needs a live
connection per account, so this runs [wacli](https://github.com/Umair444/wacli) as a linked device and a small MCP
adapter beside it, in one container per org.

- `adapter/server.py`: core's fixed channel calls over MCP (`send`, `edit`, `unsend`, `typing`, `react`, `poll`), and
  wacli's webhook turned into core's inbound events, posted to core's socket with the install's token.
- `adapter/account.py`: the linked phone. It runs `wacli sync` or `wacli auth`, never both, and answers core's `sign_in`.
- `adapter/translate.py`: WhatsApp's quirks (its own echoes, undecryptable twins, captioned documents, poll votes,
  mentions), pure and tested.
- `Dockerfile`: wacli built from a pinned commit (`WACLI_COMMIT`, tag `astryx-pin-*` on the fork) on bases pinned by
  digest. The container gets only `/data` (wacli's store) and core's folder, read-only.

astryx clones this repository at a pinned commit and builds it; nothing here holds the org's database or secrets.
The owner links a phone from astryx's Plugins page. Tests: `python3 -m pytest tests` or
`python3 tests/test_translate.py`.
