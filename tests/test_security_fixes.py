"""Checks das correções de segurança do api_server.py (Crypto World's Fair, set/2026).

Roda contra um banco temporário, sem tocar no blockchain.db do projeto:

    .venv/Scripts/python.exe tests/test_security_fixes.py
"""
import asyncio
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="faucetchain-test-")
os.chdir(TMP)  # api_server e indexer_service abrem 'blockchain.db' relativo ao cwd
sys.path.insert(0, ROOT)

FAUCET = "0x" + "fa" * 20
os.environ["INTERNAL_FAUCET_WALLET"] = FAUCET
os.environ["INTERNAL_FAUCET_API_KEY"] = "fch_test_" + "0" * 32
os.environ.setdefault("PASSWORD_SALT", "test-salt")

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
# Caucao, preco do clique e prova de clique tem teste proprio (tests/test_faucet_escrow_required.py); aqui nao sao o assunto.
srv.click_quote = lambda *a: 100.0
srv.MICROCLAIM_REQUIRE_PROOF = False
# A CyberDrip esta offline em producao; os testes da torneira interna abaixo
# exercitam as regras dela aberta. test_cyberdrip_offline_refuses confere o fechado.
srv.CYBERDRIP_OPEN = True
import settlement  # noqa: E402

srv.HAS_VECTOR_DB = False  # não carrega ChromaDB/modelo nos testes

from eth_account import Account  # noqa: E402
from eth_account.messages import encode_defunct  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def solve_proof(client, user):
    ch = client.get("/api/poc/challenge").json()
    bits, nonce = ch["difficultyBits"], 0
    while True:
        digest = srv.keccak256(srv.poc_message(ch["epochId"], ch["parentHash"], user, nonce).encode())
        if int.from_bytes(digest, "big") >> (256 - bits) == 0:
            return {"poc_nonce": nonce, "poc_epoch_id": ch["epochId"], "poc_parent_hash": ch["parentHash"]}
        nonce += 1


def db():
    return srv.get_db_connection()


SESSIONS = {}


def custodial_account(client):
    """A real server-side account, which is what "custodial" is allowed to mean.

    These tests used to pass strings like `google_x@faucetchain.io` as the user,
    relying on is_custodial_address waving through anything that was not an 0x
    address. That hole is closed, and it was the same one the old fake Google
    button walked through.

    The session comes back with it. An account of this kind cannot sign, so the
    session is the only thing that says the caller may act as it — the address
    alone stopped being enough, which is the whole point of having one.
    """
    r = client.post("/api/auth/guest")
    assert r.status_code == 200, r.text
    body = r.json()
    SESSIONS[body["wallet_address"]] = body["session_token"]
    return body["wallet_address"]


def session(user):
    """The headers that let a custodial account act."""
    return {"X-Session-Token": SESSIONS[user]}


def test_claim_amount_is_defined_by_server(client):
    for i, fake_amount in enumerate((999999.0, -5000.0)):
        user = custodial_account(client)  # a real custodial account signs nothing
        body = {"user_address": user, "amount": fake_amount, "block_height": 0,
                "tx_hash": f"0xtest{i}", **solve_proof(client, user)}
        r = client.post("/api/claim", json=body, headers=session(user))
        assert r.status_code == 200, r.text
        conn = db()
        stored = conn.execute("SELECT amount FROM pending_claims WHERE tx_hash = ?", (f"0xtest{i}",)).fetchone()[0]
        expected = srv.current_claim_reward(conn.cursor())
        conn.close()
        assert stored == expected == r.json()["amount"], (stored, expected)


def test_a_made_up_identity_cannot_skip_the_signature(client):
    """Not being an address used to mean being trusted.

    is_custodial_address answered True for anything that did not match
    0x[0-9a-f]{40}, so a caller who sent a string instead of an address skipped
    every signature check. The old "Sign in with Google" button minted exactly
    such a string in the browser, which is how the hole stayed invisible.
    """
    invented = "google_x7f2a@faucetchain.io"
    body = {"user_address": invented, "block_height": 0, "tx_hash": "0xmadeup",
            **solve_proof(client, invented)}
    assert client.post("/api/claim", json=body).status_code == 401

    # and a well-formed address nobody registered is still not custodial either
    stranger = "0x" + "ab" * 20
    body = {"user_address": stranger, "block_height": 0, "tx_hash": "0xstranger",
            **solve_proof(client, stranger)}
    assert client.post("/api/claim", json=body).status_code == 401


def test_difficulty_rises_with_quota_usage(client):
    base = srv.CLAIM_PROOF_DIFFICULTY_BITS
    assert client.get("/api/poc/challenge").json()["difficultyBits"] == base

    now = int(time.time())
    conn = db()
    c = conn.cursor()
    epoch_id, _, _ = srv.get_hourly_epoch_state(c, now)
    srv.record_epoch_mint(c, epoch_id, srv.TOKENS_PER_HOUR * 0.6)  # 60% da hora consumida
    conn.commit()
    conn.close()
    assert client.get("/api/poc/challenge").json()["difficultyBits"] == base + 2

    conn = db()
    conn.execute("DELETE FROM hourly_epochs WHERE epoch_id = ?", (epoch_id,))
    conn.commit()
    conn.close()
    assert client.get("/api/poc/challenge").json()["difficultyBits"] == base


def test_ip_cap_blocks_wallet_farm(client):
    srv.claim_ip_wallets.clear()
    original_cap = srv.CLAIM_IP_HOURLY_WALLETS
    srv.CLAIM_IP_HOURLY_WALLETS = 3
    try:
        codes = []
        for i in range(4):
            user = custodial_account(client)
            body = {"user_address": user, "block_height": 0,
                    "tx_hash": f"0xfarm{i}", **solve_proof(client, user)}
            codes.append(client.post("/api/claim", json=body, headers=session(user)).status_code)
        assert codes == [200, 200, 200, 429], codes
    finally:
        srv.CLAIM_IP_HOURLY_WALLETS = original_cap
        srv.claim_ip_wallets.clear()


def test_uptime_rewards_count_in_hourly_quota(client):
    now = int(time.time())
    conn = db()
    c = conn.cursor()
    epoch_id, _, _ = srv.get_hourly_epoch_state(c, now)
    srv.record_epoch_mint(c, epoch_id, srv.TOKENS_PER_HOUR - 10)  # sobram 10 na hora
    c.execute("INSERT INTO active_miners (node_id, wallet_address, registered_at, last_heartbeat, epoch_uptime_seconds, is_online) "
              "VALUES ('node-test', '0x" + "ab" * 20 + "', ?, ?, 600, 1)", (now, now))
    conn.commit()
    conn.close()

    wallet = "0x" + "ab" * 20
    before = asyncio.run(srv.get_user_balance(wallet))["total_claim"]
    first = asyncio.run(srv._distribute_epoch())
    assert first["status"] == "distributed", first
    assert first["total_distributed"] <= 10 + 1e-9, first

    # The reward now has an UPTIME row waiting for a block. The balance counts
    # it once: mining_rewards credits it, the row is a mirror.
    after = asyncio.run(srv.get_user_balance(wallet))["total_claim"]
    assert abs((after - before) - first["total_distributed"]) < 1e-9, (before, after, first)
    conn = db()
    row = conn.execute(
        "SELECT t.block_height, t.value FROM mining_rewards m JOIN transactions t "
        "ON t.hash = m.tx_hash AND t.tx_type = 'UPTIME' AND t.to_address = m.wallet_address "
        "WHERE m.node_id = 'node-test'").fetchone()
    conn.close()
    assert row is not None and row[0] == 0 and abs(row[1] - first["total_distributed"]) < 1e-9, row

    conn = db()
    _, mined, depleted = srv.get_hourly_epoch_state(conn.cursor(), now)
    conn.execute("UPDATE active_miners SET epoch_uptime_seconds = 600, last_heartbeat = ? WHERE node_id = 'node-test'", (now,))
    conn.commit()
    conn.close()
    assert mined <= srv.TOKENS_PER_HOUR + 1e-6 and depleted, (mined, depleted)

    second = asyncio.run(srv._distribute_epoch())
    assert second == {"status": "hourly_quota_depleted", "distributed": 0}, second


def test_microclaim_withdraw_requires_owner_signature(client):
    acct = Account.create()
    user = acct.address.lower()
    conn = db()
    conn.execute("INSERT INTO microclaims_ledger (faucet_wallet, user_wallet, virtual_balance, total_claimed, claim_count, last_claim_at, created_at) "
                 "VALUES (?, ?, 20, 20, 1, 0, 0)", (FAUCET, user))
    conn.commit()
    conn.close()

    r = client.post("/api/faucethub/microclaim/withdraw", json={"user_wallet": user, "faucet_wallet": FAUCET})
    assert r.status_code == 401, r.text

    ts = int(time.time())
    msg = settlement.withdraw_message(user, FAUCET, srv.CHAIN_ID, ts)
    sig = Account.sign_message(encode_defunct(text=msg), acct.key).signature.hex()
    body = {"user_wallet": user, "faucet_wallet": FAUCET, "signature": sig, "sig_timestamp": ts}
    r = client.post("/api/faucethub/microclaim/withdraw", json=body)
    # Passou da autenticação; a torneira de teste não tem caução. O 400 (e não
    # 401) é o que esta linha existe para provar.
    #
    # Procurava a palavra "reserve", que saiu da mensagem quando ela passou a
    # dizer "cannot cover … Escrowed … free balance". O teste falhava desde
    # então por causa da palavra, não do comportamento, então agora aceita
    # qualquer um dos termos que signifiquem falta de lastro.
    detalhe = r.json()["detail"].lower()
    assert r.status_code == 400, r.text
    assert any(p in detalhe for p in ("reserve", "cover", "escrow", "balance")), r.text

    attacker = Account.create()
    forged = Account.sign_message(encode_defunct(text=msg), attacker.key).signature.hex()
    r = client.post("/api/faucethub/microclaim/withdraw", json={**body, "signature": forged})
    assert r.status_code == 401, r.text

    r = client.post("/api/faucethub/microclaim/withdraw", json=body)  # replay
    assert r.status_code == 401, r.text


def test_internal_microclaim_needs_proof_and_fixes_amount(client):
    user = Account.create().address.lower()
    r = client.post("/api/faucethub/internal/microclaim", json={"user_wallet": user})
    assert r.status_code == 400, r.text

    r = client.post("/api/faucethub/internal/microclaim",
                    json={"user_wallet": user, "amount": 100, **solve_proof(client, user)})
    assert r.status_code == 200, r.text
    assert r.json()["credited"] == srv.INTERNAL_MICROCLAIM_AMOUNT

    r = client.post("/api/faucethub/internal/microclaim", json={"user_wallet": user, **solve_proof(client, user)})
    assert r.status_code == 429, r.text

    conn = db()
    claims = conn.execute("SELECT total_claims FROM cyberdrip_profiles WHERE wallet = ?", (user,)).fetchone()[0]
    conn.close()
    assert claims == 1, claims

    assert client.post("/api/cyberdrip/record-claim", json={"wallet": user, "amount": 999}).status_code in (404, 405)
    with open(os.path.join(ROOT, "components", "useCyberDrip.ts"), encoding="utf-8") as f:
        assert "fch_" not in f.read(), "API key voltou para o frontend"


def test_cyberdrip_profile_rejects_partial_addresses(client):
    for partial in ("0", "0x", "0x7", "0x77"):
        assert client.get(f"/api/cyberdrip/profile/{partial}").status_code == 400
    conn = db()
    created = conn.execute("SELECT COUNT(*) FROM cyberdrip_profiles WHERE length(wallet) < 42").fetchone()[0]
    conn.close()
    assert created == 0, created
    assert client.get("/api/cyberdrip/profile/0x" + "cd" * 20).status_code == 200


def test_the_internal_faucet_drips_like_any_other(client):
    """A campaign that names the internal faucet pays through it.

    It is a faucet on this network like any other — its own wallet, its own row
    in faucet_api_keys. It simply did not drip, so the same click paid
    differently depending on which door it came through. That is not a rule
    anybody could explain to a partner.
    """
    import os

    faucet = "0x" + "fa" * 20
    os.environ["INTERNAL_FAUCET_WALLET"] = faucet
    conn = db()
    conn.execute(
        "INSERT OR IGNORE INTO faucet_api_keys (faucet_wallet, api_key_hash, created_at, is_active) "
        "VALUES (?, ?, 0, 1)", (faucet, srv._hash_token("test-internal-key")))
    campaign = 90410
    conn.execute("INSERT OR REPLACE INTO settlement_campaigns (campaign_id, sponsor, mint, "
                 "registered_at) VALUES (?, ?, ?, 0)", (campaign, "S", "M"))
    conn.execute("INSERT OR REPLACE INTO campaign_budget (campaign_id, total_budget, "
                 "monthly_cap, month_key, funding) VALUES (?, ?, ?, ?, 'vault')",
                 (campaign, 120_000_000_000, 10_000_000_000, srv._month_key(int(srv._time.time()))))
    conn.execute("INSERT OR IGNORE INTO campaign_faucets (campaign_id, faucet_wallet, "
                 "enrolled_at) VALUES (?, ?, 0)", (campaign, faucet))
    conn.commit(); conn.close()

    user = "0x" + "b7" * 20
    r = client.post("/api/faucethub/internal/microclaim",
                    json={"user_wallet": user, **solve_proof(client, user)})
    assert r.status_code == 200, r.text
    dripped = r.json().get("campaigns")
    assert dripped, f"the internal faucet did not drip: {r.json()}"
    assert dripped[0]["campaign_id"] == campaign, dripped
    assert dripped[0]["amount"] > 0, dripped


def test_a_stake_larger_than_the_token_is_refused(client):
    """Between April and June the staking endpoint took any number it was
    given. One identity minted by the old browser login locked 777,877,877
    $CLAIM having ever earned 6.26, against a supply of 99,000,000.

    The balance check that closed it is the real guard. This is the second
    one, and it is worth a line by itself: a position larger than the whole
    token is nonsense whatever the balance says, and two independent reasons
    to refuse is what the first version of this endpoint lacked."""
    user = custodial_account(client)
    r = client.post("/api/staking/stake", json={
        "staker_address": user, "amount": srv.MAX_SUPPLY + 1, "tier": 0,
    }, headers=session(user))
    assert r.status_code == 400, r.text
    assert "supply" in r.json()["detail"].lower(), r.json()

    conn = db()
    n = conn.execute("SELECT COUNT(*) FROM staking_positions WHERE staker_address = ?",
                     (user,)).fetchone()[0]
    conn.close()
    assert n == 0, "a refused stake still wrote a position"


def test_a_position_larger_than_the_token_cannot_be_paid_out(client):
    """Rows written before the balance check existed are still in the table.
    Paying one would mint past MAX_SUPPLY out of a row nobody audited, so the
    payout is refused and the position is left for a person to look at."""
    user = custodial_account(client)
    conn = db()
    conn.execute(
        "INSERT INTO staking_positions (token_id, staker_address, deposit_amount, "
        "deposit_timestamp, lock_duration, yield_basis_points, tier, is_spent, yield_paid) "
        "VALUES (9901, ?, ?, 1, 0, 50, 0, 0, 0)",
        (user, srv.MAX_SUPPLY * 8))
    conn.commit(); conn.close()

    r = client.post("/api/staking/unstake", json={
        "staker_address": user, "token_id": 9901,
    }, headers=session(user))
    assert r.status_code == 400, r.text

    conn = db()
    spent = conn.execute("SELECT is_spent FROM staking_positions WHERE token_id = 9901").fetchone()[0]
    conn.close()
    assert spent == 0, "a refused payout still burned the position"


def test_claims_sealed_together_keep_the_times_they_were_made(client):
    """A block carries up to MAX_CLAIMS_PER_BLOCK claims, and sealing used to
    stamp every one of them with the moment the block closed.

    Claims made hours apart can still be sealed together — that is exactly what
    happens when a chain has been stalled and then starts again. The Sybil
    detector reads the intervals between a user's claims to decide whether they
    are claiming too fast; sealing them together showed intervals of zero, and
    the account was then blocked from claiming at all. It is a pattern no honest
    user can avoid producing, and the block a claim landed in is already
    recorded in block_height.
    """
    user = custodial_account(client)
    made = [1789600000, 1789603600, 1789610800]      # três horas de intervalo

    conn = db()
    # Earlier tests in this file spend the hour's quota; this one is about
    # timestamps, not emission, so it starts the hour clean.
    conn.execute("UPDATE hourly_epochs SET tokens_mined = 0, is_depleted = 0")
    for i, ts in enumerate(made):
        conn.execute(
            "INSERT INTO pending_claims (user_address, amount, timestamp, tx_hash, "
            "block_height, status, source_platform) VALUES (?, ?, ?, ?, 0, 'pending', 'TESTE')",
            (user, 1.0, ts, f"0xpreso{i}"))
    conn.commit(); conn.close()

    # O no e registrado de verdade agora: explore exige o token emitido ali,
    # porque um node_id viaja em todo heartbeat e nao serve como credencial.
    reg = client.post("/api/mining/register", json={
        "node_id": "fcn-selagem", "wallet_address": user,
        "node_name": "selagem", "version": "1.0.0",
    })
    assert reg.status_code == 200, reg.text
    token = reg.json()["node_token"]

    r = client.post("/api/mining/explore",
                    json={"miner_address": user, "node_id": "fcn-selagem"},
                    headers={"X-Node-Token": token})
    assert r.status_code == 200 and r.json()["explored"], r.text

    conn = db()
    sealed = sorted(row[0] for row in conn.execute(
        "SELECT timestamp FROM user_claims WHERE user_address = ?", (user,)))
    conn.close()
    assert sealed == made, f"sealing overwrote the claim times: {sealed}"

    # And so the detector sees three hours between them, not zero seconds.
    intervals = [sealed[i+1] - sealed[i] for i in range(len(sealed) - 1)]
    assert min(intervals) >= 3600, intervals

    # Each sealer reward names the MINING_FEE row that seals it, so check A
    # pairs them by hash and not by a lookalike of the same size.
    conn = db()
    pairs = conn.execute(
        "SELECT m.tx_hash, t.hash FROM mining_rewards m LEFT JOIN transactions t "
        "ON t.hash = m.tx_hash AND t.tx_type = 'MINING_FEE' AND t.to_address = m.wallet_address "
        "WHERE m.node_id = 'fcn-selagem'").fetchall()
    conn.close()
    # The block also takes claims earlier tests left pending, so not just three.
    assert len(pairs) >= 3 and all(a and a == b for a, b in pairs), [tuple(p) for p in pairs]


def test_a_withdrawal_and_a_transfer_are_sealed_into_the_next_block(client):
    """Saque de torneira e transferencia ficavam com block_height = 0 para
    sempre: no extrato, fora de qualquer raiz. Agora o proximo bloco os sela,
    e a raiz prende o valor -- trocar o valor no banco quebra a verificacao."""
    import verify_chain
    user = custodial_account(client)
    conn = db()
    conn.execute("UPDATE hourly_epochs SET tokens_mined = 0, is_depleted = 0")
    conn.execute("INSERT INTO pending_claims (user_address, amount, timestamp, tx_hash, "
                 "block_height, status, source_platform) VALUES (?, 1.0, ?, '0xclaimmov', 0, 'pending', 'TESTE')",
                 # an hour old, so the sealer's 60s grace is over and the
                 # stake-weighted draw (seeded by the tip hash) cannot pick another node
                 (user, int(time.time()) - 3600))
    for h, frm, to, v in (("0xsaquemov", srv.TREASURY_ADDRESS, user, 12.5),
                          ("0xtransfmov", user, "0x" + "c3" * 20, 2.0)):
        conn.execute("INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
                     "gas_price, timestamp) VALUES (?, 0, ?, ?, ?, 0, ?)", (h, frm, to, v, int(time.time())))
    conn.commit(); conn.close()

    reg = client.post("/api/mining/register", json={
        "node_id": "fcn-movimentos", "wallet_address": user, "node_name": "mov", "version": "1.0.0"})
    assert reg.status_code == 200, reg.text
    r = client.post("/api/mining/explore", json={"miner_address": user, "node_id": "fcn-movimentos"},
                    headers={"X-Node-Token": reg.json()["node_token"]})
    assert r.status_code == 200 and r.json()["explored"], r.text
    altura = r.json()["block_height"]

    conn = db()
    alturas = dict(conn.execute(
        "SELECT hash, block_height FROM transactions WHERE hash IN ('0xsaquemov', '0xtransfmov')").fetchall())
    assert alturas == {"0xsaquemov": altura, "0xtransfmov": altura}, alturas
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE block_height = 0").fetchone()[0] == 0
    txs = [dict(zip(("hash", "block_height", "from_address", "to_address", "value", "tx_type"), row))
           for row in conn.execute("SELECT hash, block_height, from_address, to_address, value, tx_type "
                                   "FROM transactions WHERE block_height = ?", (altura,))]
    raiz = conn.execute("SELECT merkle_root FROM blocks WHERE height = ?", (altura,)).fetchone()[0]
    conn.close()

    # O auditor independente chega na mesma raiz...
    assert verify_chain.merkle_utf8(verify_chain.block_leaves(txs)[altura]) == raiz
    # ...e deixa de chegar se alguem mexer no valor do saque.
    for t in txs:
        if t["hash"] == "0xsaquemov":
            t["value"] = 125.0
    assert verify_chain.merkle_utf8(verify_chain.block_leaves(txs)[altura]) != raiz


def test_the_first_v2_block_pins_the_old_credits_and_the_fee(client):
    """From LEAF_V2_FROM on, the leaf carries kind and units and the sealer fee
    is in it; the first v2 block also seals CHECKPOINT, the root of the credits
    no v2 leaf will ever pin. The auditor rebuilds both from the export, and a
    changed old reward or a changed fee no longer rebuilds the root."""
    import verify_chain
    user = custodial_account(client)
    conn = db()
    tip = conn.execute("SELECT MAX(height) FROM blocks").fetchone()[0]
    conn.execute("UPDATE hourly_epochs SET tokens_mined = 0, is_depleted = 0")
    # an uptime reward from before mining_rewards had tx_hash
    conn.execute("INSERT INTO mining_rewards (epoch_id, wallet_address, node_id, reward_amount, "
                 "uptime_share, distributed_at) VALUES (999, ?, 'velho', 339.0, 100, 1)", (user,))
    conn.execute("INSERT INTO pending_claims (user_address, amount, timestamp, tx_hash, "
                 "block_height, status, source_platform) VALUES (?, 1.0, ?, '0xclaimv2', 0, 'pending', 'TESTE')",
                 (user, int(time.time()) - 3600))
    conn.commit(); conn.close()

    srv.LEAF_V2_FROM = tip + 1
    try:
        reg = client.post("/api/mining/register", json={
            "node_id": "fcn-folha-v2", "wallet_address": user, "node_name": "v2", "version": "1.0.0"})
        assert reg.status_code == 200, reg.text
        r = client.post("/api/mining/explore", json={"miner_address": user, "node_id": "fcn-folha-v2"},
                        headers={"X-Node-Token": reg.json()["node_token"]})
        assert r.status_code == 200 and r.json()["explored"], r.text
        assert r.json()["block_height"] == tip + 1, (r.json(), tip)
        data = client.get("/api/chain/export").json()
    finally:
        srv.LEAF_V2_FROM = None

    first = data["meta"]["leafV2From"]
    assert first == tip + 1, data["meta"]
    root = next(b["merkle_root"] for b in data["blocks"] if b["height"] == first)

    def rebuilt():
        cp = verify_chain.export_checkpoint(data)
        return verify_chain.merkle_utf8(verify_chain.block_leaves(data["transactions"], first, cp)[first])

    assert rebuilt() == root
    kinds = {t["tx_type"] for t in data["transactions"] if t["block_height"] == first}
    assert {"CLAIM", "MINING_FEE"} <= kinds, kinds
    for t in data["transactions"]:
        if t["block_height"] == first and t["tx_type"] == "MINING_FEE":
            t["value"] += 0.01
    assert rebuilt() != root, "a changed sealer fee kept the v2 root"
    for t in data["transactions"]:
        if t["block_height"] == first and t["tx_type"] == "MINING_FEE":
            t["value"] -= 0.01
    assert rebuilt() == root
    for m in data["mining_rewards"]:
        if m["epoch_id"] == 999:
            m["reward_amount"] = 340.0
    assert rebuilt() != root, "a changed old reward kept the checkpoint"


def test_a_withdrawal_gets_a_block_even_with_no_claim_waiting(client):
    """Sem claim na fila, o saque esperava ate alguem fazer claim."""
    user = custodial_account(client)
    conn = db()
    conn.execute("DELETE FROM pending_claims")
    conn.execute("INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
                 "gas_price, timestamp) VALUES ('0xsaquesozinho', 0, ?, ?, 7.0, 0, ?)",
                 # an hour old: past the sealer's grace, so any node may seal
                 (srv.TREASURY_ADDRESS, user, int(time.time()) - 3600))
    conn.commit(); conn.close()

    reg = client.post("/api/mining/register", json={
        "node_id": "fcn-sozinho", "wallet_address": user, "node_name": "s", "version": "1.0.0"})
    r = client.post("/api/mining/explore", json={"miner_address": user, "node_id": "fcn-sozinho"},
                    headers={"X-Node-Token": reg.json()["node_token"]})
    assert r.status_code == 200 and r.json()["explored"], r.text
    assert r.json()["miner_fee"] == 0 and r.json()["movements_sealed"] >= 1, r.json()
    conn = db()
    h = conn.execute("SELECT block_height FROM transactions WHERE hash = '0xsaquesozinho'").fetchone()[0]
    conn.close()
    assert h == r.json()["block_height"]


def test_cyberdrip_offline_refuses(client):
    """Fechada, nenhuma das rotas que mexem em saldo chega a olhar o pedido."""
    srv.CYBERDRIP_OPEN = False
    try:
        for rota in ("/api/faucethub/internal/microclaim", "/api/cyberdrip/minigame/verify",
                     "/api/cyberdrip/booster/buy"):
            r = client.post(rota, json={"user_wallet": "0x" + "d5" * 20, "wallet": "0x" + "d5" * 20,
                                        "score": 1, "booster_type": "X"})
            assert r.status_code == 503, (rota, r.status_code, r.text)
    finally:
        srv.CYBERDRIP_OPEN = True


def test_a_faucet_whose_wallet_is_not_an_address_offers_no_withdrawal(client):
    """Producao tinha INTERNAL_FAUCET_WALLET = '0xfaucetchaininternal000...':
    o saldo aparecia sacavel e o botao so devolvia o erro do normalize_address."""
    user = "0x" + "d4" * 20
    conn = db()
    conn.execute("INSERT INTO microclaims_ledger (faucet_wallet, user_wallet, virtual_balance, total_claimed, "
                 "claim_count, last_claim_at, created_at) VALUES (?, ?, 2.0, 2.0, 4, 0, 0)",
                 ("0xfaucetchaininternal000000000000000000000", user))
    conn.commit(); conn.close()
    f = client.get(f"/api/faucethub/microclaim/balance/{user}").json()["faucets"][0]
    assert f["invalid_faucet_wallet"] is True and f["can_withdraw"] is False, f


def test_a_node_that_reconnects_pays_the_wallet_it_arrives_with(client):
    """A node id lives in a file next to the miner, so the same machine
    reconnects under the same id after its payout address changes. The server
    used to keep the address it saw first: it answered "reconnected" and the
    node mined for a stranger, with nothing on screen to say so."""
    node = "fcn-test-rotacao"
    first = "0x" + "a1" * 20
    second = "0x" + "b2" * 20

    def register(wallet, token=None):
        headers = {"X-Node-Token": token} if token else {}
        return client.post("/api/mining/register", json={
            "node_id": node, "wallet_address": wallet,
            "node_name": "teste", "version": "1.0.0",
        }, headers=headers)

    first_reg = register(first)
    assert first_reg.status_code == 200
    token = first_reg.json()["node_token"]
    assert wallet_of(node) == first

    # Sem o token, reconectar sob este node_id e recusado -- que e o ponto:
    # saber o id de alguem deixou de ser suficiente para desviar o pagamento
    # dele. O resto do teste prova que o dono legitimo ainda consegue mudar.
    assert register(second).status_code == 401

    # Uptime accrued for the first address.
    conn = db()
    conn.execute("UPDATE active_miners SET epoch_uptime_seconds = 600 WHERE node_id = ?", (node,))
    conn.commit(); conn.close()

    r = register(second, token)
    assert r.status_code == 200, r.text
    assert wallet_of(node) == second, "the node kept paying the old address"

    # And the presence earned by the old address does not follow the node.
    conn = db()
    uptime = conn.execute("SELECT epoch_uptime_seconds FROM active_miners WHERE node_id = ?",
                          (node,)).fetchone()[0]
    conn.close()
    assert uptime == 0, uptime


def test_resposta_carrega_os_cabecalhos_de_seguranca(client):
    """CSP e amigos em toda resposta, com a saida de dados fechada.

    O achado do DoniJR (10/10/2026) e que o token de sessao fica no
    localStorage por sete dias, entao um XSS futuro o roubaria. Guardar em
    cookie HttpOnly e a correcao de raiz e continua por fazer -- mexe no fluxo
    de autenticacao inteiro.

    O que da para fechar sem isso e a SAIDA: roubar exige mandar o token para
    fora. Com connect-src 'self' e img-src sem host externo, fetch, XHR,
    WebSocket e beacon de imagem para dominio de terceiro sao recusados pelo
    navegador. Verificado em Chrome: os tres vetores bloqueados.

    'unsafe-inline' e 'unsafe-eval' estao em script-src de proposito, porque a
    configuracao do Tailwind e inline e o CDN dele compila em tempo de
    execucao. Enfraquece a defesa contra injecao, nao a defesa contra saida.
    """
    r = client.get("/api/faucethub/faucets")

    csp = r.headers.get("content-security-policy", "")
    assert csp, "sem Content-Security-Policy"
    # O que impede o token de sair.
    assert "connect-src 'self'" in csp, csp
    assert "img-src 'self' data: blob:" in csp, csp
    # Nenhum host externo pode entrar nessas duas sem quebrar a promessa acima.
    saida = [d for d in csp.split(";") if d.strip().startswith(("connect-src", "img-src"))]
    for d in saida:
        assert "http://" not in d and "https://" not in d, f"host externo na saida: {d}"
    # Enquadramento e sniffing.
    assert "frame-ancestors 'none'" in csp, csp
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert "max-age=" in r.headers.get("strict-transport-security", ""), "sem HSTS"


def test_registro_de_no_tem_teto_por_ip_mas_reconexao_nao(client):
    """Criar no novo tem teto por IP; reconectar um existente nao.

    O registro nao prova posse da carteira, e assinar nao resolveria o Sybil --
    quem inventa as carteiras assina por todas. O que serve e encarecer volume.

    A reconexao fica de fora porque o minerador chama /register a cada start,
    com cinco tentativas: um teto cego trancaria o dono reiniciando o proprio
    no. Achado do DoniJR em 10/10/2026, corrigido por teto em vez de assinatura.
    """
    # O balde e por IP e todos os testes chegam pelo mesmo cliente, entao este
    # comeca e termina com ele limpo -- senao outro teste gasta a cota deste, e
    # este gasta a dos que vierem depois. Foi o que aconteceu na primeira versao.
    srv._rate_windows["mining_register"].clear()
    teto = srv.MINING_REGISTER_HOURLY_PER_IP
    tokens = {}

    # Ate o teto, cada no novo entra. Carteira diferente a cada um, para nao
    # esbarrar no limite por carteira antes do limite por IP.
    for i in range(teto):
        node = f"fcn-teto-{i}"
        r = client.post("/api/mining/register", json={
            "node_id": node,
            "wallet_address": "0x" + f"{i:02x}" * 20,
            "node_name": f"no-{i}",
        })
        assert r.status_code == 200, f"no {i} deveria entrar: {r.text}"
        tokens[node] = r.json()["node_token"]

    # O seguinte bate no teto.
    r = client.post("/api/mining/register", json={
        "node_id": "fcn-teto-excedente",
        "wallet_address": "0x" + "ee" * 20,
        "node_name": "excedente",
    })
    assert r.status_code == 429, f"deveria recusar o no {teto + 1}: {r.status_code}"

    # Mas reconectar um no ja existente continua passando, com o token dele.
    node = "fcn-teto-0"
    r = client.post("/api/mining/register",
                    json={"node_id": node, "wallet_address": "0x" + "00" * 20,
                          "node_name": "no-0"},
                    headers={"X-Node-Token": tokens[node]})
    assert r.status_code == 200, f"reconexao nao pode ser barrada pelo teto: {r.text}"
    assert r.json()["status"] == "reconnected", r.json()

    srv._rate_windows["mining_register"].clear()


def test_ler_perfil_cyberdrip_nao_grava(client):
    """GET de perfil nao pode criar perfil nem cunhar NFT.

    A rota e publica e criava a linha de quem ainda nao existia, mais um NFT
    "Primeiro Contato": gerar enderecos validos ao acaso fazia o banco crescer
    sem teto. O teste de rotas perigosas nao pegava, porque olha POST, PUT,
    PATCH e DELETE. Achado do DoniJR em 10/10/2026.

    Morde se alguem devolver o INSERT ao GET.
    """
    carteira = "0x" + "5c" * 20

    def contar():
        conn = db()
        p = conn.execute("SELECT COUNT(*) FROM cyberdrip_profiles WHERE wallet = ?",
                         (carteira,)).fetchone()[0]
        n = conn.execute("SELECT COUNT(*) FROM cyberdrip_nfts WHERE wallet = ?",
                         (carteira,)).fetchone()[0]
        conn.close()
        return p, n

    assert contar() == (0, 0), "a carteira do teste ja existia"

    # Tres leituras: se gravasse, a primeira ja criaria.
    for _ in range(3):
        r = client.get(f"/api/cyberdrip/profile/{carteira}")
        assert r.status_code == 200, r.text
        corpo = r.json()
        assert corpo["wallet"] == carteira
        assert corpo["total_claims"] == 0

    perfis, nfts = contar()
    assert perfis == 0, f"a leitura criou {perfis} perfil(is)"
    assert nfts == 0, f"a leitura cunhou {nfts} NFT(s)"


def test_node_lookup_nao_entrega_o_token(client):
    """A rota publica do no nao pode devolver node_token.

    Ela fazia SELECT * em active_miners e devolvia a linha inteira, entao quem
    soubesse um endereco de carteira recebia o token do no dela -- e esse token
    e o que require_node_token compara em /heartbeat, /explore e /disconnect.
    Saber o endereco bastava para inflar uptime alheio, minerar no lugar do dono
    e derrubar o no dele.

    Achado do DoniJR em 10/10/2026. Morde se alguem voltar ao SELECT *.
    """
    carteira = "0x" + "77" * 20
    node = "fcn-vazamento-token"
    r = client.post("/api/mining/register", json={
        "node_id": node, "wallet_address": carteira, "node_name": "no-de-teste",
    })
    assert r.status_code == 200, r.text

    # O registro devolve o token uma vez, de proposito: e o dono recebendo o dele.
    emitido = r.json().get("node_token")
    assert emitido, "o registro deveria emitir um token para o dono"

    r = client.get(f"/api/mining/node/{carteira}")
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo, "deveria listar o no recem-registrado"

    for no in corpo:
        assert "node_token" not in no, f"node_token vazou na rota publica: {list(no)}"
        # E nenhum campo pode carregar o valor por outro nome.
        assert emitido not in str(no), "o token apareceu na resposta sob outra chave"


def wallet_of(node_id):
    conn = db()
    row = conn.execute("SELECT wallet_address FROM active_miners WHERE node_id = ?",
                       (node_id,)).fetchone()
    conn.close()
    return row[0] if row else None


if __name__ == "__main__":
    tests = [v for k, v in list(globals().items()) if k.startswith("test_")]
    failures = 0
    with TestClient(srv.app) as client:
        for test in tests:
            try:
                test(client)
                print(f"OK    {test.__name__}")
            except AssertionError as e:
                failures += 1
                print(f"FAIL  {test.__name__}: {e}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed (temporary database in {TMP})")
    sys.exit(1 if failures else 0)
