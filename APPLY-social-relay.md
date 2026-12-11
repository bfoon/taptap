# EHS Social relay on TapTap

Lets EasyHotSpot boxes on an EHS Social network (the LBE ledger) reach each other through TapTap. Most boxes sit
behind carrier NAT and cannot call each other; all of them can call TapTap. Boxes use their TapTap token, so
nothing is set up on the box (EHS Social › Network & ledger › *Through TapTap*, on by default).

Every few seconds each box checks in:
* it proves it holds its ledger key (Ed25519 signature);
* it hands in the blocks TapTap does not have yet (found with a block locator) and newly signed transactions;
* it gets the other boxes of its network and their transactions;
* it downloads the blocks of a heavier chain from TapTap.

TapTap checks every block's and transaction's hash and signature (it cannot alter or forge anything). Whether a
block is valid (validator turn, balances, nonces) is decided by every box, as when boxes talk directly. It is plain
HTTPS on the web container — no extra ports, no extra container.

## Apply

1. `python manage.py migrate` (adds `core_socialrelaynode`, `core_socialrelayblock`, `core_socialrelaytx`).
2. Restart the web container. That's all.

Optional in `.env`: `TAPTAP_SOCIAL_RELAY=0` switches it off.

## API (box → TapTap, `Authorization: Bearer ttl_…`)

- `POST /api/appliance/v1/social-relay/hello` — the box's whole round trip (check in, hand in, take in)
- `POST /api/appliance/v1/social-relay/blocks` `{chain, head?, from, limit}` — blocks of the chain ending at `head`
- `POST /api/appliance/v1/social-relay/networks` — networks whose boxes checked in during the last day

Load: one small request per box every ~10 s. Transactions are kept a day; blocks are kept (they are the ledger).

Tests: `core/tests/test_social_relay.py`. The hashing in `core/social_relay.py` must stay the same as
`apps/social/crypto.py` + `apps/social/ledger.py` in EasyHotSpot.

Note: `makemigrations` also shows three unrelated field changes (memberpaymentintent / memberportalevent) that were
already pending before this change; they are left out of `0153_social_relay`.
