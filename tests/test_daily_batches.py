"""The daily batch closes and publishes only campaigns with someone to pay.

daily_batches.run() against the local API, with a stand-in for Solana:
- a campaign with a user at the minimum gets a batch, and it is published;
- a campaign with only users under the minimum gets no batch (no rent spent);
- a batch that fails to publish blocks that campaign the next run until it
  goes out, oldest first, because root indexes are sequential on Solana;
- a second run with nothing new closes nothing;
- a campaign another key operates is left alone: no batch closed, none published.

    .venv/Scripts/python.exe tests/test_daily_batches.py
"""
import importlib
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp(prefix="faucetchain-daily-"))
sys.path.insert(0, ROOT)
os.environ.setdefault("PASSWORD_SALT", "test-salt")
os.environ["SETTLEMENT_OPERATOR_TOKEN"] = "op"
os.environ["SETTLEMENT_TREASURY_SOLANA"] = ""  # only user leaves in these batches

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

importlib.reload(api_server)
api_server.autoridade_de_emissao = lambda chain, mints: {}  # /campaigns would ask Solana

import daily_batches  # noqa: E402

PAGA, ABAIXO, TRAVADA = 101, 102, 103
SOL = ["So11111111111111111111111111111111111111112",
       "Vote111111111111111111111111111111111111111",
       "Stake11111111111111111111111111111111111111"]

with TestClient(api_server.app) as client:
    daily_batches.requests = client
    api = "http://testserver"
    OP = {"x-operator-token": "op"}

    conn = api_server.get_db_connection()
    agora = int(time.time())
    for n, cid in enumerate((PAGA, ABAIXO, TRAVADA)):
        api_server._gravar_campanha(conn, cid, "11111111111111111111111111111111", SOL[0], None)
        conn.execute("UPDATE settlement_campaigns SET min_withdraw = 100 WHERE campaign_id = ?", (cid,))
        conn.execute("INSERT OR REPLACE INTO solana_links (user_address, solana_address, linked_at) "
                     "VALUES (?, ?, ?)", (f"0x{n + 1:040x}", SOL[n], agora))
    conn.executemany("INSERT INTO settlement_rewards (campaign_id, user_address, amount, created_at) "
                     "VALUES (?, ?, ?, ?)",
                     [(PAGA, "0x" + "1".rjust(40, "0"), 150, agora),     # at the minimum
                      (ABAIXO, "0x" + "2".rjust(40, "0"), 40, agora),    # under it
                      (TRAVADA, "0x" + "3".rjust(40, "0"), 200, agora)])
    conn.commit()
    conn.close()

    # The stuck campaign already has a batch closed by hand and never published.
    r = client.post("/api/solana/batch", json={"campaign_id": TRAVADA}, headers=OP)
    assert r.status_code == 200, r.text
    preso = r.json()["batch_id"]
    conn = api_server.get_db_connection()
    conn.execute("INSERT INTO settlement_rewards (campaign_id, user_address, amount, created_at) "
                 "VALUES (?, ?, ?, ?)", (TRAVADA, "0x" + "3".rjust(40, "0"), 200, agora))
    conn.commit()
    conn.close()

    publicados, falhar = [], {preso}

    def publicar(cid, batch, sponsor):
        if batch["batch_id"] in falhar:
            raise SystemExit("the vault does not cover it")
        publicados.append((cid, batch["batch_id"], batch["root_index"]))
        r = client.post(f"/api/solana/batch/{batch['batch_id']}/published",
                        json={"signature": f"sig{batch['batch_id']}"}, headers=OP)
        assert r.status_code == 200, r.text

    def lotes(cid):
        return client.get("/api/solana/batches", params={"campaign_id": cid}).json()["batches"]

    problemas = daily_batches.run(api, "op", publicar)
    assert [c for c, _, _ in publicados] == [PAGA], publicados
    assert lotes(ABAIXO) == [], "under the minimum: no batch, no rent"
    assert len(lotes(TRAVADA)) == 1, "a stuck batch must not let a second one be closed behind it"
    assert len(problemas) == 1 and str(preso) in problemas[0], problemas

    # The vault is topped up: next run publishes the stuck batch first, then closes the new one.
    falhar.clear()
    publicados.clear()
    problemas = daily_batches.run(api, "op", publicar)
    assert problemas == [], problemas
    assert publicados[0] == (TRAVADA, preso, 0), publicados
    assert publicados[1][0] == TRAVADA and publicados[1][2] == 1, publicados
    assert len(publicados) == 2, "PAGA has nothing new; ABAIXO is still under the minimum"
    assert all(b["published_signature"] for c in (PAGA, TRAVADA) for b in lotes(c))

    # Another key operates OUTRA: this run closes nothing there, even with someone to pay.
    OUTRA = 104
    conn = api_server.get_db_connection()
    api_server._gravar_campanha(conn, OUTRA, "11111111111111111111111111111111", SOL[0], None)
    conn.execute("UPDATE settlement_campaigns SET min_withdraw = 100 WHERE campaign_id = ?", (OUTRA,))
    conn.execute("INSERT INTO settlement_rewards (campaign_id, user_address, amount, created_at) "
                 "VALUES (?, ?, ?, ?)", (OUTRA, "0x" + "1".rjust(40, "0"), 500, agora))
    conn.commit()
    conn.close()
    publicados.clear()
    problemas = daily_batches.run(api, "op", publicar, owns=lambda cid: cid != OUTRA)
    assert problemas == [] and lotes(OUTRA) == [] and publicados == [], (problemas, publicados)

    def nao_le(cid):
        raise RuntimeError("rpc down")
    problemas = daily_batches.run(api, "op", publicar, owns=nao_le)
    assert problemas and all("could not read its operator" in p for p in problemas), problemas
    assert lotes(OUTRA) == [], "an unreadable operator closes nothing"

print("daily batches: only campaigns with someone to pay, stuck batches first, own campaigns only")
