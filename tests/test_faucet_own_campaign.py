"""A torneira registra a propria campanha da Solana, sem o token do operador.

A cadeia e simulada: `fetch_accounts` devolve a conta Campaign montada aqui, e
o mint e aceito sem RPC. O que se testa e o que o servidor confere nela.

    .venv/Scripts/python.exe tests/test_faucet_own_campaign.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="faucetchain-campanha-")
os.chdir(TMP)  # api_server abre 'blockchain.db' relativo ao cwd
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from assina_registro import assinatura, carteira, registrar  # noqa: E402

os.environ.setdefault("PASSWORD_SALT", "test-salt")
os.environ.setdefault("REGISTER_HOURLY_PER_IP", "500")

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
import solana_settlement as chain  # noqa: E402
from solders.keypair import Keypair  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

IDL = chain.load_idl()
OPERADOR = str(Keypair().pubkey())
MINT = str(Keypair().pubkey())
os.environ["SOLANA_OPERATOR_PUBKEY"] = OPERADOR
srv.conferir_mint_na_cadeia = lambda mint: {}

CADEIA = {}  # endereco da conta -> bytes
chain.fetch_accounts = lambda url, enderecos: [CADEIA.get(str(e)) for e in enderecos]


def _abrir_na_solana(sponsor, campaign_id, operador=OPERADOR, fechada=False):
    marca = next(bytes(a["discriminator"]) for a in IDL["accounts"] if a["name"] == "Campaign")
    corpo = (bytes(chain.Pubkey.from_string(sponsor)) + bytes(chain.Pubkey.from_string(operador))
             + bytes(chain.Pubkey.from_string(MINT)) + campaign_id.to_bytes(8, "little")
             + bytes(8 * 3) + bytes(4) + bytes([1 if fechada else 0]) + bytes(2))
    pda = chain.campaign_pda(chain.program_id(IDL), chain.Pubkey.from_string(sponsor), campaign_id)
    CADEIA[str(pda)] = marca + corpo


_n = [0]


def _torneira(client, vincular=True):
    _n[0] += 1
    torneira = carteira(f"campanha-{_n[0]}")
    assert registrar(client, "Torneira", torneira).status_code == 200
    sol = str(Keypair().pubkey())
    if vincular:  # o vinculo tem rota e teste proprios; aqui so o resultado dele
        conn = srv.get_db_connection()
        conn.execute("INSERT INTO solana_links VALUES (?, ?, 0)", (torneira, sol))
        conn.commit()
        conn.close()
    return torneira, sol


def _registrar(client, torneira, sol, campaign_id, por=None):
    msg = lambda ts: srv.settlement.faucet_campaign_message(torneira, campaign_id, sol, "7777", ts)
    return client.post("/api/faucethub/campaign",
                       json={"wallet_address": torneira, "campaign_id": campaign_id,
                             "name": "Campanha da torneira", **assinatura(torneira, msg, por)})


def _inscrita(torneira, campaign_id):
    conn = srv.get_db_connection()
    linha = conn.execute("SELECT 1 FROM campaign_faucets WHERE campaign_id = ? AND faucet_wallet = ?",
                         (campaign_id, torneira)).fetchone()
    conn.close()
    return linha is not None


def test_campanha_aberta_pela_carteira_vinculada_entra(client):
    torneira, sol = _torneira(client)
    _abrir_na_solana(sol, 9001)
    r = _registrar(client, torneira, sol, 9001)
    assert r.status_code == 200, r.text
    assert r.json()["sponsor"] == sol and r.json()["mint"] == MINT, r.json()
    assert _inscrita(torneira, 9001)


def test_sem_carteira_solana_vinculada_recusa(client):
    torneira, sol = _torneira(client, vincular=False)
    _abrir_na_solana(sol, 9002)
    assert _registrar(client, torneira, sol, 9002).status_code == 400


def test_assinatura_de_outra_carteira_recusa(client):
    torneira, sol = _torneira(client)
    outra, _ = _torneira(client)
    _abrir_na_solana(sol, 9003)
    assert _registrar(client, torneira, sol, 9003, por=outra).status_code == 401
    assert not _inscrita(torneira, 9003)


def test_campanha_que_nao_existe_na_solana_recusa(client):
    torneira, sol = _torneira(client)
    assert _registrar(client, torneira, sol, 9004).status_code == 404


def test_campanha_aberta_por_outra_carteira_nao_serve(client):
    # A conta existe, mas com outro patrocinador: o endereco derivado da
    # carteira vinculada nao tem nada.
    torneira, sol = _torneira(client)
    _abrir_na_solana(str(Keypair().pubkey()), 9005)
    assert _registrar(client, torneira, sol, 9005).status_code == 404


def test_operador_diferente_recusa(client):
    torneira, sol = _torneira(client)
    _abrir_na_solana(sol, 9006, operador=str(Keypair().pubkey()))
    r = _registrar(client, torneira, sol, 9006)
    assert r.status_code == 400 and "operator" in r.text, r.text


def test_campanha_fechada_recusa(client):
    torneira, sol = _torneira(client)
    _abrir_na_solana(sol, 9007, fechada=True)
    assert _registrar(client, torneira, sol, 9007).status_code == 400


def test_id_ja_de_outro_patrocinador_recusa(client):
    a, sol_a = _torneira(client)
    b, sol_b = _torneira(client)
    _abrir_na_solana(sol_a, 9008)
    _abrir_na_solana(sol_b, 9008)
    assert _registrar(client, a, sol_a, 9008).status_code == 200
    assert _registrar(client, b, sol_b, 9008).status_code == 409
    assert not _inscrita(b, 9008)


def test_torneira_nao_cadastrada_recusa(client):
    sol = str(Keypair().pubkey())
    fantasma = carteira("campanha-fantasma")
    _abrir_na_solana(sol, 9009)
    assert _registrar(client, fantasma, sol, 9009).status_code == 404


def test_sem_chave_de_publicacao_configurada_fica_fechada(client):
    torneira, sol = _torneira(client)
    _abrir_na_solana(sol, 9010)
    del os.environ["SOLANA_OPERATOR_PUBKEY"]
    try:
        assert _registrar(client, torneira, sol, 9010).status_code == 503
    finally:
        os.environ["SOLANA_OPERATOR_PUBKEY"] = OPERADOR


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    falhas = 0
    with TestClient(srv.app) as client:
        for teste in tests:
            try:
                teste(client)
                print("OK    %s" % teste.__name__)
            except AssertionError as e:
                falhas += 1
                print("FAIL  %s: %s" % (teste.__name__, e))
    print("\n%d/%d passed (banco temporario em %s)" % (len(tests) - falhas, len(tests), TMP))
    sys.exit(1 if falhas else 0)
