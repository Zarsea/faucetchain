"""Uma campanha não entra no banco com um mint que a cadeia não reconhece.

Este arquivo existe por causa de uma conta medida em 25/10/2026. Das 28
campanhas registradas, **23 estavam aposentadas** por terem mint que não é
mint: 14 endereços sem conta nenhuma na devnet, e um que é o sysvar Clock. Os
motivos ficaram gravados no próprio banco, com estas palavras: "nao existe
conta nenhuma neste endereco" e "a conta existe mas pertence a Sysvar1111".

O registro só conferia se o endereço decodifica em base58. Então elas entraram,
acumularam recompensa, e tiveram lote fechado em cima: **3.400.210.048 unidades
creditadas contra campanhas que nunca existiram na cadeia.**

Esse valor não está congelado à espera de decisão. `publish_root` exige conta
Campaign e cofre que cubra o lote, e para essas não há nem conta, nem cofre,
nem mint. É impagável, e `reopen` não alcança -- ele devolve a recompensa para
`batch_id = NULL` e ela fica esperando uma raiz que não pode ser publicada.

O que este arquivo prende é o ponto onde isso ainda dava para evitar:

  - endereço sem conta na cadeia **não** registra;
  - conta que existe mas não é mint **não** registra (o caso do sysvar);
  - mint de Token-2022 **não** registra, porque `create_campaign` o recusa pelo
    `token_program` travado e ele nunca pagaria nada;
  - cadeia muda devolve **503, não sucesso** -- deixar passar "porque não deu
    para conferir" é exatamente como as 23 entraram;
  - e em toda recusa, **nada é escrito no banco.**

    .venv/Scripts/python.exe tests/test_campaign_mint_check.py
"""
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="faucetchain-mint-")
os.chdir(TMP)
sys.path.insert(0, ROOT)

os.environ.setdefault("PASSWORD_SALT", "test-salt")
os.environ["SETTLEMENT_OPERATOR_TOKEN"] = "token-de-teste"

import indexer_service  # noqa: E402

indexer_service.init_db()

import api_server as srv  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

srv.init_settlement_tables()

cliente = TestClient(srv.app)
CABECALHO = {"X-Operator-Token": "token-de-teste"}

SPL = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN22 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
SYSVAR = "Sysvar1111111111111111111111111111111111111"

PATROCINADOR = "75vW4HnhtMVcLuHLh3Tm8S1BuFvLVBoLqYoRxQT3SDnE"
MINT_BOM = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"   # USDC devnet, real
MINT_RUIM = "9Phv8cbF9Uqrk4KvdiszjHo6gfkxpW7CsQtYXosnmUvk"  # um dos 14 inexistentes


def cadeia(valor, falhar=False):
    """`valor` é o que `getAccountInfo` devolve: None, ou o dict da conta."""
    m = types.ModuleType("solana_settlement")
    m.TOKEN_PROGRAM = SPL
    m.default_rpc_url = lambda: "http://fake"

    def rpc(url, metodo, params):
        if falhar:
            raise RuntimeError("devnet fora do ar")
        return {"value": valor}

    m.rpc = rpc
    return m


def conta(dono, tipo="mint", decimais=6):
    return {"owner": dono, "data": {"parsed": {"type": tipo,
                                               "info": {"decimals": decimais}}}}


def registrar(mint, valor, falhar=False, campaign_id=901):
    anterior = sys.modules.get("solana_settlement")
    sys.modules["solana_settlement"] = cadeia(valor, falhar)
    try:
        return cliente.post("/api/solana/campaign", headers=CABECALHO, json={
            "campaign_id": campaign_id, "sponsor": PATROCINADOR, "mint": mint})
    finally:
        if anterior is None:
            sys.modules.pop("solana_settlement", None)
        else:
            sys.modules["solana_settlement"] = anterior


def existe(campaign_id):
    conn = srv.get_db_connection()
    try:
        return bool(conn.execute(
            "SELECT 1 FROM settlement_campaigns WHERE campaign_id = ?",
            (campaign_id,)).fetchone())
    finally:
        conn.close()


# ───────────────────────────────────────────────── as recusas, que é o ponto

def test_endereco_sem_conta_nao_registra():
    """Os 14 mints que não existem. É a maioria do caso real."""
    r = registrar(MINT_RUIM, None, campaign_id=911)
    assert r.status_code == 400, f"HTTP {r.status_code}: {r.text}"
    assert "does not exist" in r.json()["detail"] or "No account" in r.json()["detail"]
    assert not existe(911), "a campanha entrou no banco mesmo com mint inexistente"


def test_conta_que_nao_e_mint_nao_registra():
    """O sysvar Clock: a conta existe, e não é mint."""
    r = registrar(SYSVAR, conta(SYSVAR, tipo="unknown"), campaign_id=912)
    assert r.status_code == 400, f"HTTP {r.status_code}: {r.text}"
    assert "not a token mint" in r.json()["detail"]
    assert not existe(912)


def test_data_em_lista_recusa_em_vez_de_estourar():
    """A forma que a Solana devolve quando NÃO sabe interpretar a conta.

    Com `jsonParsed`, `data` só vem como dicionário para conta de programa
    conhecido. Para qualquer outra -- o sysvar Clock entre elas -- vem como
    lista `[base64, "base64"]`. A primeira versão desta checagem chamava
    `.get("parsed")` nela e estourava com 500, que não recusa nada: quem
    tomasse o 500 podia registrar de novo e seguir em frente.
    """
    bruta = {"owner": SYSVAR, "data": ["AQIDBA==", "base64"]}
    r = registrar(SYSVAR, bruta, campaign_id=918)
    assert r.status_code == 400, f"esperava recusa, veio HTTP {r.status_code}: {r.text}"
    assert "not a token mint" in r.json()["detail"]
    assert not existe(918)


def test_token_2022_nao_registra():
    """O programa recusaria depois; recusar aqui poupa o cofre e a confusão."""
    r = registrar(MINT_BOM, conta(TOKEN22), campaign_id=913)
    assert r.status_code == 400, f"HTTP {r.status_code}: {r.text}"
    detalhe = r.json()["detail"]
    assert "classic SPL" in detalhe
    assert not existe(913)


def test_mint_com_autoridade_de_congelamento_nao_registra():
    """Quem congela trava o token na carteira do usuario depois do saque."""
    com_freeze = conta(SPL)
    com_freeze["data"]["parsed"]["info"]["freezeAuthority"] = PATROCINADOR
    r = registrar(MINT_BOM, com_freeze, campaign_id=919)
    assert r.status_code == 400, f"HTTP {r.status_code}: {r.text}"
    assert "freeze authority" in r.json()["detail"]
    assert not existe(919), "a campanha entrou com um mint que pode ser congelado"


def test_lista_mostra_emissao_aberta_e_token_de_teste():
    """Passo 2: a lista diz se o emissor ainda pode criar tokens, lido da cadeia."""
    aberto, fechado = MINT_BOM, "So11111111111111111111111111111111111111112"
    assert registrar(aberto, conta(SPL), campaign_id=931).status_code == 200
    assert registrar(fechado, conta(SPL), campaign_id=932).status_code == 200

    m = cadeia(None)
    # conta de mint SPL: 82 bytes, os 4 primeiros dizem se ha autoridade de emissao
    contas = {aberto: b"\x01\x00\x00\x00" + bytes(78), fechado: bytes(82)}
    m.fetch_accounts = lambda url, chaves: [contas.get(str(k)) for k in chaves]
    anterior = sys.modules.get("solana_settlement")
    sys.modules["solana_settlement"] = m
    try:
        corpo = cliente.get("/api/solana/campaigns").json()
        m.fetch_accounts = lambda url, chaves: (_ for _ in ()).throw(RuntimeError("fora do ar"))
        mudo = cliente.get("/api/solana/campaigns").json()
    finally:
        sys.modules["solana_settlement"] = anterior
    por_id = {c["campaign_id"]: c for c in corpo["campaigns"]}
    assert por_id[931]["mint_authority_active"] is True
    assert por_id[932]["mint_authority_active"] is False
    assert corpo["test_network"] is True and por_id[931]["test_token"] is True
    # cadeia muda nao vira "fechada": fica None, desconhecido
    assert all(c["mint_authority_active"] is None for c in mudo["campaigns"])


def test_token_que_se_chama_usdc_sem_ser_usdc_nao_registra():
    """Passo 5: a carteira mostra o nome, nao o endereco."""
    anterior = sys.modules.get("solana_settlement")
    m = cadeia(conta(SPL))
    m.mint_metadata = lambda url, mint: {"name": "USD Coin", "symbol": "usdc"}
    sys.modules["solana_settlement"] = m
    try:
        r = cliente.post("/api/solana/campaign", headers=CABECALHO, json={
            "campaign_id": 941, "sponsor": PATROCINADOR, "mint": MINT_RUIM})
        # o USDC verdadeiro, com o mesmo nome, entra
        ok = cliente.post("/api/solana/campaign", headers=CABECALHO, json={
            "campaign_id": 942, "sponsor": PATROCINADOR, "mint": MINT_BOM})
    finally:
        if anterior is None:
            sys.modules.pop("solana_settlement", None)
        else:
            sys.modules["solana_settlement"] = anterior
    assert r.status_code == 400, f"HTTP {r.status_code}: {r.text}"
    assert "calls itself USDC" in r.json()["detail"]
    assert not existe(941)
    assert ok.status_code == 200, ok.text
    # nomes parecidos mas diferentes nao sao imitacao
    assert srv.token_imitado(MINT_RUIM, {"name": "StableCoin Test", "symbol": "USDCT"}) is None
    assert srv.token_imitado(MINT_RUIM, None) is None


def test_concentracao_ignora_o_cofre_e_falha_vira_none():
    """Passo 5: a maior conta fora do cofre; cadeia muda nao vira numero."""
    m = types.ModuleType("cadeia_falsa")
    respostas = {
        "getTokenLargestAccounts": {"value": [{"address": "COFRE", "amount": "900"},
                                              {"address": "BALEIA", "amount": "60"},
                                              {"address": "outro", "amount": "40"}]},
        "getTokenSupply": {"value": {"amount": "1000"}},
    }
    m.rpc = lambda url, metodo, params: respostas[metodo]
    srv._CONCENTRACAO.clear()
    c = srv.concentracao_do_token(m, "u", "MINTX", "COFRE")
    assert c == {"top_account": "BALEIA", "top_share": 0.06}, c

    def cai(url, metodo, params):
        raise RuntimeError("429")
    m.rpc = cai
    assert srv.concentracao_do_token(m, "u", "MINTY", "COFRE") is None
    # o que foi lido fica 10 min em cache, sem nova chamada
    assert srv.concentracao_do_token(m, "u", "MINTX", "COFRE")["top_account"] == "BALEIA"


def jupiter(preco=1.0, recebe_usdc=99.0, fora=False):
    """Jupiter falsa: preco do token e quantos USDC voltam da venda de US$ 100."""
    def falsa(caminho, params):
        if fora:
            raise RuntimeError("jupiter fora do ar")
        if caminho == "/price/v3":
            return {params["ids"]: {"usdPrice": preco, "decimals": 6}} if preco else {}
        return {"outAmount": str(int(recebe_usdc * 1e6))}
    return falsa


def na_mainnet(valor=None):
    m = cadeia(valor if valor is not None else conta(SPL))
    m.default_rpc_url = lambda: "https://mainnet.fake"
    return m


def test_mainnet_recusa_token_sem_mercado_ou_com_pool_rasa():
    """Passo 3: vender US$ 100 tem de render ao menos US$ 95 em USDC."""
    anterior_mod, anterior_jup = sys.modules.get("solana_settlement"), srv._jupiter
    sys.modules["solana_settlement"] = na_mainnet()
    try:
        respostas = {}
        for cid, falsa in ((951, jupiter(preco=None)), (952, jupiter(recebe_usdc=90)),
                           (953, jupiter(fora=True)), (954, jupiter(recebe_usdc=0)),
                           (955, jupiter(recebe_usdc=96))):
            srv._PRECO_USD.clear()
            srv._jupiter = falsa
            respostas[cid] = cliente.post("/api/solana/campaign", headers=CABECALHO, json={
                "campaign_id": cid, "sponsor": PATROCINADOR, "mint": MINT_RUIM})
    finally:
        srv._jupiter = anterior_jup
        sys.modules["solana_settlement"] = anterior_mod
    assert respostas[951].status_code == 400 and "no price" in respostas[951].json()["detail"]
    assert respostas[952].status_code == 400 and "10% loss" in respostas[952].json()["detail"]
    assert respostas[953].status_code == 503, "Jupiter muda nao pode virar aprovacao"
    assert respostas[954].status_code == 400 and "no route" in respostas[954].json()["detail"]
    assert respostas[955].status_code == 200, respostas[955].text
    assert not any(existe(c) for c in (951, 952, 953, 954)) and existe(955)


def test_checagem_diaria_pausa_e_retoma_sem_pausar_por_falha_nossa():
    """Passo 3: perdeu mercado, para de creditar; voltou, volta sozinha."""
    assert registrar(MINT_BOM, conta(SPL), campaign_id=961).status_code == 200
    anterior_mod, anterior_jup = sys.modules.get("solana_settlement"), srv._jupiter
    sys.modules["solana_settlement"] = na_mainnet()

    def rodar(falsa):
        srv._PRECO_USD.clear()
        srv._jupiter = falsa
        return srv.checar_liquidez_das_campanhas(pausa=0)

    def recusa_do_credito():
        conn = srv.get_db_connection()
        try:
            return srv._campaign_quote(conn.cursor(), 961, 0, write=False)[1]
        finally:
            conn.close()
    try:
        assert rodar(jupiter(recebe_usdc=50)).get(961) == "paused"
        assert recusa_do_credito()["reason"] == "liquidity_paused"
        lista = {c["campaign_id"]: c for c in cliente.get("/api/solana/campaigns").json()["campaigns"]}
        assert "50% loss" in lista[961]["liquidity_reason"]
        assert 961 not in rodar(jupiter(fora=True)), "Jupiter fora do ar mudou o estado"
        assert recusa_do_credito()["reason"] == "liquidity_paused"
        assert rodar(jupiter(recebe_usdc=99)).get(961) == "resumed"
        r = recusa_do_credito()
        assert r is None or r["reason"] != "liquidity_paused", r
    finally:
        srv._jupiter = anterior_jup
        sys.modules["solana_settlement"] = anterior_mod


def test_clique_em_dolar():
    """Passo 4: 0,5 token a US$ 2 vale US$ 1; sem preco ou Jupiter fora, None."""
    anterior = srv._jupiter
    try:
        srv._PRECO_USD.clear()
        srv._jupiter = jupiter(preco=2.0)
        assert srv.usd_por_clique("MINTZ", 500_000) == 1.0
        srv._PRECO_USD.clear()
        srv._jupiter = jupiter(fora=True)
        assert srv.usd_por_clique("MINTZ", 500_000) is None
        assert srv.usd_por_clique(None, 500_000) is None
    finally:
        srv._jupiter = anterior


def test_cadeia_muda_devolve_503_e_nao_registra():
    """Silêncio não é ausência -- e aceitar sem conferir foi o erro original."""
    r = registrar(MINT_BOM, None, falhar=True, campaign_id=914)
    assert r.status_code == 503, f"HTTP {r.status_code}: {r.text}"
    assert not existe(914), "registrou sem conseguir conferir a cadeia"


# ───────────────────────────────────────────────── o caminho feliz

def test_mint_real_registra():
    r = registrar(MINT_BOM, conta(SPL), campaign_id=915)
    assert r.status_code == 200, f"HTTP {r.status_code}: {r.text}"
    assert existe(915)


def test_renomear_nao_exige_cadeia_diferente_mas_reconfere_o_mint():
    """Re-chamar para mudar o nome passa pela mesma porta.

    É de propósito: o upsert sobrescreve `mint`, então uma re-chamada é uma
    chance de trocar o mint por um quebrado, e ela merece a mesma checagem.
    """
    assert registrar(MINT_BOM, conta(SPL), campaign_id=916).status_code == 200
    r = registrar(MINT_RUIM, None, campaign_id=916)
    assert r.status_code == 400
    conn = srv.get_db_connection()
    try:
        mint = conn.execute("SELECT mint FROM settlement_campaigns WHERE campaign_id = 916"
                            ).fetchone()[0]
    finally:
        conn.close()
    assert mint == MINT_BOM, "a re-chamada recusada trocou o mint mesmo assim"


def test_sem_token_de_operador_nao_passa():
    anterior = sys.modules.get("solana_settlement")
    sys.modules["solana_settlement"] = cadeia(conta(SPL))
    try:
        r = cliente.post("/api/solana/campaign", json={
            "campaign_id": 917, "sponsor": PATROCINADOR, "mint": MINT_BOM})
    finally:
        if anterior is None:
            sys.modules.pop("solana_settlement", None)
        else:
            sys.modules["solana_settlement"] = anterior
    assert r.status_code == 401, f"HTTP {r.status_code}"
    assert not existe(917)


if __name__ == "__main__":
    testes = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    falhas = 0
    for teste in testes:
        try:
            teste()
            print("OK    %s" % teste.__name__)
        except AssertionError as e:
            falhas += 1
            print("FAIL  %s: %s" % (teste.__name__, e))
        except Exception as e:
            falhas += 1
            print("ERRO  %s: %r" % (teste.__name__, e))
    print("\n%d/%d passed" % (len(testes) - falhas, len(testes)))
    sys.exit(1 if falhas else 0)
