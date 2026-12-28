"""Passo 4: a torneira abre e enche o proprio cofre, e define o ritmo da campanha.

A cadeia e simulada como em test_faucet_own_campaign.py: contas montadas aqui,
saldos de token num dicionario, blockhash fixo. O que se testa e o que o
servidor monta e confere -- nada e assinado nem enviado.

    .venv/Scripts/python.exe tests/test_faucet_vault.py
"""
import base64
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp(prefix="faucetchain-cofre-"))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from assina_registro import assinatura, carteira, registrar  # noqa: E402

os.environ.setdefault("PASSWORD_SALT", "test-salt")
os.environ.setdefault("REGISTER_HOURLY_PER_IP", "500")

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
import solana_settlement as chain  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from solders.hash import Hash  # noqa: E402
from solders.keypair import Keypair  # noqa: E402
from solders.transaction import Transaction  # noqa: E402

IDL = chain.load_idl()
PID = chain.program_id(IDL)
OPERADOR = str(Keypair().pubkey())
MINT = str(Keypair().pubkey())
os.environ["SOLANA_OPERATOR_PUBKEY"] = OPERADOR
srv.conferir_mint_na_cadeia = lambda mint: {}
srv._rpc_or_503 = lambda chain_, method, params: {"value": {"blockhash": str(Hash.new_unique())}}

CADEIA, SALDOS = {}, {}
chain.fetch_accounts = lambda url, enderecos: [CADEIA.get(str(e)) for e in enderecos]


def _saldo(url, conta):
    if str(conta) not in SALDOS:
        raise chain.ChainError("could not find account")
    return SALDOS[str(conta)]


chain.token_balance = _saldo


def _abrir_na_solana(sponsor, campaign_id, funded=0, paid=0):
    marca = next(bytes(a["discriminator"]) for a in IDL["accounts"] if a["name"] == "Campaign")
    corpo = (bytes(chain.Pubkey.from_string(sponsor)) + bytes(chain.Pubkey.from_string(OPERADOR))
             + bytes(chain.Pubkey.from_string(MINT)) + campaign_id.to_bytes(8, "little")
             + funded.to_bytes(8, "little") + paid.to_bytes(8, "little") + bytes(8)
             + bytes(4) + bytes([0]) + bytes(2))
    pda = chain.campaign_pda(PID, chain.Pubkey.from_string(sponsor), campaign_id)
    CADEIA[str(pda)] = marca + corpo
    return pda


_n = [0]


def _torneira(client):
    _n[0] += 1
    torneira = carteira(f"cofre-{_n[0]}")
    assert registrar(client, "Torneira", torneira).status_code == 200
    sol = str(Keypair().pubkey())
    conn = srv.get_db_connection()
    conn.execute("INSERT INTO solana_links VALUES (?, ?, 0)", (torneira, sol))
    conn.commit()
    conn.close()
    return torneira, sol


def _ata(sol):
    return str(chain.associated_token_address(chain.Pubkey.from_string(sol), chain.Pubkey.from_string(MINT)))


def _orcamento(client, torneira, cid, mensal):
    msg = lambda ts: srv.settlement.faucet_budget_message(torneira, cid, mensal, "7777", ts)
    return client.post(f"/api/faucethub/campaign/{cid}/budget",
                       json={"wallet_address": torneira, "monthly_cap": mensal, **assinatura(torneira, msg)})


with TestClient(srv.app) as client:
    torneira, sol = _torneira(client)
    SALDOS[_ata(sol)] = 1_000

    # Abrir: duas instrucoes, criar e encher, pagas pela carteira da torneira.
    r = client.get("/api/faucethub/campaign/prepare",
                   params={"wallet_address": torneira, "mint": MINT, "amount": 800, "monthly_cap": 300})
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["opens"] and corpo["sponsor"] == sol and corpo["period_cap"] == 600, corpo
    tx = Transaction.from_bytes(base64.b64decode(corpo["transaction"]))
    contas = tx.message.account_keys
    assert str(contas[0]) == sol, "the faucet's own wallet pays the fee"
    assert [str(contas[ix.program_id_index]) for ix in tx.message.instructions] == [str(PID), str(PID)]
    cria = bytes(tx.message.instructions[0].data)
    assert cria[:8] == chain.discriminator(IDL, "create_campaign")
    assert cria[16:48] == bytes(chain.Pubkey.from_string(OPERADOR)), "the campaign names this server's publishing key"
    assert int.from_bytes(cria[48:56], "little") == 600
    assert bytes(tx.message.instructions[1].data)[:8] == chain.discriminator(IDL, "fund_campaign")

    # A carteira nao tem o bastante: recusa antes de a carteira assinar.
    r = client.get("/api/faucethub/campaign/prepare",
                   params={"wallet_address": torneira, "mint": MINT, "amount": 5_000, "monthly_cap": 300})
    assert r.status_code == 400 and "holds 1000" in r.text, r.text

    # Sem chave de publicacao no servidor, abrir fica fechado (o Passo 2).
    del os.environ["SOLANA_OPERATOR_PUBKEY"]
    r = client.get("/api/faucethub/campaign/prepare",
                   params={"wallet_address": torneira, "mint": MINT, "amount": 100, "monthly_cap": 50})
    assert r.status_code == 503, r.text
    os.environ["SOLANA_OPERATOR_PUBKEY"] = OPERADOR

    # A campanha entra (Passo 1) e ganha orcamento: total = cofre + ja pago.
    cid = corpo["campaign_id"]
    pda = _abrir_na_solana(sol, cid, funded=1_000, paid=300)
    SALDOS[str(chain.vault_pda(PID, pda))] = 700
    msg = lambda ts: srv.settlement.faucet_campaign_message(torneira, cid, sol, "7777", ts)
    r = client.post("/api/faucethub/campaign",
                    json={"wallet_address": torneira, "campaign_id": cid, **assinatura(torneira, msg)})
    assert r.status_code == 200, r.text

    conn = srv.get_db_connection()
    _, recusa = srv._campaign_quote(conn.cursor(), cid, int(time.time()), write=False)
    conn.close()
    assert recusa and recusa["reason"] == "no_budget", "without a budget the campaign pays nothing"

    r = _orcamento(client, torneira, cid, 400)
    assert r.status_code == 200, r.text
    assert r.json()["total_budget"] == 1_000 and r.json()["monthly_cap"] == 400, r.json()
    r = _orcamento(client, torneira, cid, 50_000)
    assert r.json()["monthly_cap"] == 1_000, "a month never promises more than the whole vault"

    conn = srv.get_db_connection()
    linha = conn.execute("SELECT total_budget, monthly_cap, funding FROM campaign_budget WHERE campaign_id = ?",
                         (cid,)).fetchone()
    _, recusa = srv._campaign_quote(conn.cursor(), cid, int(time.time()), write=False)
    conn.close()
    assert tuple(linha) == (1_000, 1_000, "vault"), tuple(linha)
    assert not recusa or recusa["reason"] != "no_budget", recusa

    # Encher de novo: so a instrucao de encher, na campanha desta torneira.
    r = client.get("/api/faucethub/campaign/prepare",
                   params={"wallet_address": torneira, "mint": MINT, "amount": 200, "campaign_id": cid})
    assert r.status_code == 200 and not r.json()["opens"], r.text
    tx = Transaction.from_bytes(base64.b64decode(r.json()["transaction"]))
    assert len(tx.message.instructions) == 1

    # Outra torneira nao enche nem define o ritmo da campanha desta.
    outra, sol2 = _torneira(client)
    SALDOS[_ata(sol2)] = 1_000
    r = client.get("/api/faucethub/campaign/prepare",
                   params={"wallet_address": outra, "mint": MINT, "amount": 100, "campaign_id": cid})
    assert r.status_code == 404, r.text
    assert _orcamento(client, outra, cid, 10).status_code == 404

print("faucet vault: open and fund unsigned, budget read from the vault, other faucets refused")
