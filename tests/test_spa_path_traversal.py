"""SEC-001: a rota do site não pode servir arquivo de fora de dist/ (o blockchain.db fica ao lado).

    .venv/Scripts/python.exe tests/test_spa_path_traversal.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="faucetchain-spa-")
os.chdir(TMP)  # api_server só registra a rota do site se existir dist/ no cwd
os.makedirs("dist/assets")
with open("dist/index.html", "w") as f:
    f.write("INDEX")
with open("dist/logo.svg", "w") as f:
    f.write("LOGO")
with open("segredo.db", "w") as f:
    f.write("SEGREDO")
sys.path.insert(0, ROOT)
os.environ.setdefault("PASSWORD_SALT", "test-salt")

import indexer_service  # noqa: E402

indexer_service.init_db()
import api_server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

c = TestClient(api_server.app)

for rota in ["/..%2Fsegredo.db", "/%2E%2E/segredo.db", "/%2E%2E%2Fsegredo.db",
             "/assets/..%2F..%2Fsegredo.db", "/" + os.path.join(TMP, "segredo.db").replace("\\", "/")]:
    r = c.get(rota)
    assert "SEGREDO" not in r.text, rota
    if not rota.startswith("/assets/"):  # /assets é do StaticFiles, que já responde 404
        assert r.text == "INDEX", (rota, r.status_code, r.text[:80])

assert c.get("/logo.svg").text == "LOGO"
assert c.get("/qualquer/rota/do/app").text == "INDEX"
assert c.get("/api/nao-existe").status_code == 404
print("ok: SPA não sai de dist/")
