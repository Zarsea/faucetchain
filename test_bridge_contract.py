"""The partner's bridge reads four fields. This is what keeps them there.

`dist/api/faucetchain.php` in the FaucetHunter tree is PHP on shared hosting
that nobody here deploys and nobody there tests. It calls one endpoint and
reads `user_address` and `campaigns`, and inside each campaign it reads
`campaign_id`, `amount` and `funding`. Rename any of those on this side and the
partner's page silently shows nothing -- no error, no 500, just a faucet that
looks like it pays and does not. So the shape is asserted here, where a rename
fails a check instead of a stranger's screen.

The second thing this pins is the derivation. The bridge sends the user's
*Solana* address, and the whole promise is that the same wallet signing in here
lands in the account the reward went to. Two code paths do that derivation. If
they ever diverge the money is in an account nobody can reach, and nothing else
in this repo would notice.

    python test_bridge_contract.py
"""

import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from assina_registro import assinatura, carteira, registrar  # noqa: E402

# A real Phantom-shaped key, base58, 32 bytes decoded. The bridge sends exactly
# this kind of string -- not an 0x address -- because it is what a faucet has.
SOLANA_WALLET = "EL5HubafFFn3XLmzXatb6vrEcwXnAPZGjpPAvpkmjLzA"


def main() -> int:
    workdir = tempfile.mkdtemp(prefix="fcbridge-")
    os.environ["SETTLEMENT_OPERATOR_TOKEN"] = "operator-test-token"
    os.chdir(workdir)
    sys.path.insert(0, ROOT)

    import api_server
    # Caucao, preco do clique e prova de clique tem teste proprio (tests/test_faucet_escrow_required.py); aqui nao sao o assunto.
    api_server.click_quote = lambda *a: 100.0
    api_server.MICROCLAIM_REQUIRE_PROOF = False
    from fastapi.testclient import TestClient

    api_server.init_users_table()
    api_server.init_settlement_tables()
    api_server.init_faucet_registry_table()
    api_server.init_faucet_api_keys_table()
    api_server.init_microclaims_tables()
    client = TestClient(api_server.app)
    operator = {"X-Operator-Token": "operator-test-token"}

    # --- the partner registers, exactly as the integration guide says -------
    faucet = carteira("bridge-contract")
    r = registrar(client, "FaucetHunter", faucet)
    assert r.status_code == 200, r.text
    api_key = r.json().get("api_key")
    assert api_key, f"registration returned no key: {r.text}"

    # --- a funded campaign, enrolled in that faucet -------------------------
    campaign_id = 990001
    r = client.post("/api/solana/campaign", json={
        "campaign_id": campaign_id,
        "sponsor": SOLANA_WALLET,
        "mint": "So11111111111111111111111111111111111111112",
    }, headers=operator)
    assert r.status_code == 200, r.text

    # O orcamento precisa ser grande, e o motivo nao e cosmetico: a taxa por
    # clique e `month_left / dias_restantes / (100 * 288 * 0.10)` truncada para
    # inteiro, e o usuario recebe 80% dela, tambem truncado. Com 100.000 por mes
    # isso da 1 unidade bruta no dia 1 de um mes de 31 dias, e 80% de 1 e zero --
    # o teste passava em setembro e falhava em outubro, pela data e nada mais.
    #
    # Os valores abaixo sao a ordem de grandeza das campanhas de verdade, onde
    # um token tem 6 casas decimais.
    r = client.post(f"/api/solana/campaign/{campaign_id}/budget", json={
        "total_budget": 100_000_000,
        "monthly_cap": 10_000_000,
        "funding": "vault",
    }, headers=operator)
    assert r.status_code == 200, r.text

    r = client.post(f"/api/solana/campaign/{campaign_id}/faucets",
                    json={"faucets": [faucet]}, headers=operator)
    assert r.status_code == 200, r.text

    # --- the call the bridge makes, byte for byte ---------------------------
    # Same header name, same two fields, same order of events: the partner has
    # already paid its own user by the time this runs.
    r = client.post("/api/faucethub/microclaim",
                    json={"user_wallet": SOLANA_WALLET, "amount": 1.0},
                    headers={"X-Api-Key": api_key})
    assert r.status_code == 200, r.text
    body = r.json()

    # The two keys the PHP reads off the top level.
    assert "user_address" in body, f"the bridge reads user_address; got {sorted(body)}"
    assert "campaigns" in body, f"the bridge reads campaigns; got {sorted(body)}"
    assert isinstance(body["campaigns"], list), "campaigns must be a list to loop over"
    assert body["campaigns"], "a funded, enrolled campaign paid nothing"

    # The three the PHP reads off each campaign, to show on the partner's page.
    paid = body["campaigns"][0]
    for field in ("campaign_id", "amount", "funding"):
        assert field in paid, f"the bridge reads {field}; got {sorted(paid)}"
    assert paid["amount"] > 0, "credited a campaign entry worth nothing"
    # 'deferred' means the user holds a record of work, not money. A partner
    # that cannot tell the two apart will show the wrong thing to its users.
    assert paid["funding"] in ("vault", "deferred"), paid["funding"]

    # --- the derivation, which is the actual promise ------------------------
    derived = api_server.address_from_solana_wallet(SOLANA_WALLET)
    assert body["user_address"] == derived, (
        f"the reward went to {body['user_address']} but that wallet signs in "
        f"as {derived} -- the user cannot reach their own money"
    )

    # And the reward row really carries that address.
    import sqlite3
    conn = sqlite3.connect(os.path.join(workdir, "blockchain.db"))
    rows = conn.execute(
        "SELECT user_address, amount FROM settlement_rewards WHERE campaign_id = ?",
        (campaign_id,),
    ).fetchall()
    conn.close()
    assert rows == [(derived, paid["amount"])], rows

    # --- 429 is the cooldown, not a failure --------------------------------
    # The bridge returns null on 429 without logging an error, because the
    # five-minute cooldown here is the same trava the partner already has. If
    # this ever became a 400 the partner's log would fill with false alarms.
    r = client.post("/api/faucethub/microclaim",
                    json={"user_wallet": SOLANA_WALLET, "amount": 1.0},
                    headers={"X-Api-Key": api_key})
    assert r.status_code == 429, f"a second immediate claim answered {r.status_code}"

    # --- and a key that is not a key reaches nothing ------------------------
    def reward_count():
        conn = sqlite3.connect(os.path.join(workdir, "blockchain.db"))
        n = conn.execute("SELECT COUNT(*) FROM settlement_rewards").fetchone()[0]
        conn.close()
        return n

    before = reward_count()
    for label, headers in (
        ("no key", {}),
        ("a made-up key", {"X-Api-Key": "fc_live_nothing"}),
    ):
        r = client.post("/api/faucethub/microclaim",
                        json={"user_wallet": SOLANA_WALLET, "amount": 1.0},
                        headers=headers)
        assert r.status_code == 401, f"{label}: got {r.status_code}"
        assert reward_count() == before, f"{label}: refused, but credited a reward"

    # --- a linked wallet must reach the SAME account from both sides -------
    # The case that was missing, and it happened in production: the sign-in
    # honoured solana_links while the micro-claim derived and ignored them, so
    # the partner's screen promised one account and the reward landed in
    # another -- one the wallet cannot reach, because it signs in to the linked
    # one. Ledger row 72.
    other_account = "0x" + "aa" * 20
    conn = sqlite3.connect(os.path.join(workdir, "blockchain.db"))
    conn.execute(
        "INSERT INTO solana_links (user_address, solana_address, linked_at) VALUES (?, ?, ?)",
        (other_account, SOLANA_WALLET, int(time.time())),
    )
    conn.commit()
    conn.close()

    r = client.get(f"/api/auth/solana/{SOLANA_WALLET}")
    assert r.status_code == 200, r.text
    shown = r.json()
    assert shown["account"] == other_account, shown
    assert shown["derived"] == derived, shown
    assert shown["links"] == 1, shown

    assert api_server.faucet_user_address(SOLANA_WALLET) == shown["account"], (
        "the micro-claim credits a different account from the one the partner "
        "shows the user; that is how ledger row 72 landed out of reach"
    )

    client.close()
    os.chdir(ROOT)
    shutil.rmtree(workdir, ignore_errors=True)
    print("test_bridge_contract.py OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
