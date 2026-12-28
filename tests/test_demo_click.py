"""The demo's click is one the server accepts: with a Proof of Claim, campaign only.

Before 27/12/2026 scripts/demo_settlement.py clicked with no proof and asked for
$CLAIM too, which a brand-new faucet cannot pay without escrow: 400, then 402,
then a KeyError on 'campaigns'. The demo needs a validator to run whole; this is
the part of it that does not.

    .venv/Scripts/python.exe tests/test_demo_click.py
"""
import importlib
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp(prefix="faucetchain-demo-click-"))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("PASSWORD_SALT", "test-salt")
os.environ["SETTLEMENT_OPERATOR_TOKEN"] = "op"

from assina_registro import carteira, registrar  # noqa: E402
import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

importlib.reload(api_server)
assert api_server.MICROCLAIM_REQUIRE_PROOF, "the test is only worth it with the proof required"
api_server.CLAIM_PROOF_DIFFICULTY_BITS = 8  # same rule, faster
api_server.CLAIM_PROOF_MAX_EXTRA_BITS = 0

import demo_settlement  # noqa: E402

CAMPAIGN = 4242
OP = {"x-operator-token": "op"}

with TestClient(api_server.app) as client:
    demo_settlement.requests = client  # the demo's HTTP goes to this app
    api = "http://testserver"

    faucet = carteira("demo-click")
    r = registrar(client, "Demo Partner Faucet", faucet)
    assert r.status_code == 200, r.text
    api_key = r.json()["api_key"]

    # /api/solana/campaign reads the mint from Solana; the row is what it would write.
    conn = api_server.get_db_connection()
    api_server._gravar_campanha(conn, CAMPAIGN, "11111111111111111111111111111111",
                                "So11111111111111111111111111111111111111112", None)
    conn.commit()
    conn.close()
    for path, body in (("budget", {"total_budget": 10**12, "monthly_cap": 10**11, "funding": "deferred"}),
                       ("faucets", {"faucets": [faucet]})):
        r = client.post(f"/api/solana/campaign/{CAMPAIGN}/{path}", json=body, headers=OP)
        assert r.status_code == 200, r.text

    # What the demo used to send is refused: no proof.
    old = client.post("/api/faucethub/microclaim", json={"user_wallet": carteira("alice"), "amount": 1.0},
                      headers={"X-Api-Key": api_key})
    assert old.status_code == 400 and "Proof of Claim" in old.text, (old.status_code, old.text)

    drip = demo_settlement.click(api, api_key, CAMPAIGN, carteira("alice"))
    assert drip["campaign_id"] == CAMPAIGN and drip["amount"] > 0, drip
    assert "treasury" in drip, drip

print("demo click: proof solved, campaign paid, no escrow needed")
