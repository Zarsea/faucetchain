"""scripts/seal_demo_claims.py against the real sealer and the real auditor.

Production holds 13 `demo_` claims with no CLAIM row; 10 are worth 0. The
script deletes those and writes the missing CLAIM rows for the rest, and the
first v2 block seals them. This builds that state in a temporary database,
runs the script, seals the block and audits the export with verify_chain.

    .venv/Scripts/python.exe tests/test_seal_demo_claims.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="faucetchain-demo-")
os.chdir(TMP)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("PASSWORD_SALT", "test-salt")

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
srv.HAS_VECTOR_DB = False
from fastapi.testclient import TestClient  # noqa: E402

import reconcile  # noqa: E402
import seal_demo_claims as script  # noqa: E402

DB = os.path.join(TMP, "blockchain.db")


def db():
    return srv.get_db_connection()


def main():
    with TestClient(srv.app) as client:
        user = client.post("/api/auth/guest").json()["wallet_address"]
        conn = db()
        # Production has a genesis at height 0; a fresh install does not.
        import hashlib
        import verify_chain
        parent, ts = "0x" + "00" * 32, int(time.time()) - 2 * 86400
        genesis = "0x" + hashlib.sha256(f"0{parent}{ts}{verify_chain.GENESIS_SEED}".encode()).hexdigest()
        conn.execute("INSERT INTO blocks (height, hash, parent_hash, validator, tx_count, timestamp, "
                     "gas_used, gas_limit, reward) VALUES (0, ?, ?, '', 0, ?, 0, 30000000, 0)",
                     (genesis, parent, ts))
        tip = conn.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]
        conn.execute("DELETE FROM pending_claims")
        # As in production: credited outside the sealer, block_height 0, no CLAIM row.
        for h, amount in (("demo_zero1", 0.0), ("demo_zero2", 0.0), ("demo_valor1", 6.264)):
            conn.execute("INSERT INTO user_claims (user_address, amount, timestamp, tx_hash, "
                         "block_height, source_platform) VALUES (?, ?, ?, ?, 0, 'WEB3')",
                         (user, amount, int(time.time()) - 86400, h))
        conn.commit()
        claims_before = {f.check for f in reconcile.tables_match_sealed_rows(conn) or []}
        balance_before = client.get(f"/api/address/{user}").json()
        conn.close()
        assert "claim without its CLAIM row" in claims_before, claims_before

        # A height past the next block would seal the rows in a v1 block.
        assert script.main(["--db", DB, "--leaf-v2-from", str(tip + 2), "--apply"]) == 1
        # The dry run writes nothing.
        assert script.main(["--db", DB, "--leaf-v2-from", str(tip + 1)]) == 0
        conn = db()
        assert conn.execute("SELECT COUNT(*) FROM user_claims WHERE tx_hash LIKE 'demo_%'").fetchone()[0] == 3
        conn.close()

        assert script.main(["--db", DB, "--leaf-v2-from", str(tip + 1), "--apply"]) == 0
        conn = db()
        left = {r[0] for r in conn.execute("SELECT tx_hash FROM user_claims WHERE tx_hash LIKE 'demo_%'")}
        assert left == {"demo_valor1"}, left
        found = {f.check for f in reconcile.tables_match_sealed_rows(conn) or []}
        conn.close()
        assert "claim without its CLAIM row" not in found, found
        # Running it again finds nothing to do.
        conn = db()
        assert script.plan(conn) == ([], [])
        conn.close()
        # The balance did not move: the CLAIM row is a mirror of the credit.
        balance_after = client.get(f"/api/address/{user}").json()
        assert balance_after.get("balance") == balance_before.get("balance"), (balance_before, balance_after)

        # The first v2 block seals the new CLAIM row.
        srv.LEAF_V2_FROM = tip + 1
        try:
            reg = client.post("/api/mining/register", json={
                "node_id": "fcn-demo", "wallet_address": user, "node_name": "d", "version": "1.0.0"})
            assert reg.status_code == 200, reg.text
            r = client.post("/api/mining/explore", json={"miner_address": user, "node_id": "fcn-demo"},
                            headers={"X-Node-Token": reg.json()["node_token"]})
            assert r.status_code == 200 and r.json()["explored"], r.text
            assert r.json()["block_height"] == tip + 1, (r.json(), tip)
            data = client.get("/api/chain/export").json()
        finally:
            srv.LEAF_V2_FROM = None

    sealed = [t for t in data["transactions"] if t["hash"] == "demo_valor1"]
    assert len(sealed) == 1 and sealed[0]["block_height"] == tip + 1, sealed

    # The independent auditor passes on the whole export.
    path = os.path.join(TMP, "export.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    out = subprocess.run([sys.executable, os.path.join(ROOT, "verify_chain.py"), path],
                         capture_output=True, text=True, encoding="utf-8",
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert out.returncode == 0, out.stdout[-1500:] + out.stderr[-1500:]
    print("OK    seal_demo_claims: deletes zeros, seals the rest, v2 block verifies")


if __name__ == "__main__":
    main()
