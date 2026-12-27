"""Abrir /api/epoch/{id}/root nao apaga a assinatura do notario.

    .venv/Scripts/python.exe tests/test_epoch_root_keeps_signature.py
"""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp(prefix="faucetchain-epoch-"))  # api_server abre 'blockchain.db' relativo ao cwd
sys.path.insert(0, ROOT)
os.environ.setdefault("PASSWORD_SALT", "test-salt")

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

with TestClient(srv.app) as client:
    db = sqlite3.connect("blockchain.db")
    db.executemany("INSERT INTO blocks (height, hash) VALUES (?, ?)",
                   [(h, "0x" + f"{h + 1:064x}") for h in range(16)])
    for col in ("signature TEXT", "signer TEXT", "anchor_tx TEXT"):  # como o notario cria
        try:
            db.execute(f"ALTER TABLE epoch_roots ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass
    db.execute("INSERT INTO epoch_roots VALUES (0, 16, 0, 15, '0xabc', 16, 1, '0xsig', '0xnotario', NULL)")
    db.commit()

    r = client.get("/api/epoch/0/root", params={"epoch_size": 16})
    assert r.status_code == 200, r.text
    linha = db.execute("SELECT signature, signer FROM epoch_roots WHERE epoch_id = 0 AND epoch_size = 16").fetchone()
    assert linha == ("0xsig", "0xnotario"), linha
    db.close()

print("test_epoch_root_keeps_signature OK")
