from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, Header
import time as _time
import os
import sys
import asyncio

# Force UTF-8 output on Windows (prevents cp1252 emoji crash)
if sys.platform == 'win32':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')
    os.environ['PYTHONIOENCODING'] = 'utf-8'

# Read .env before anything asks for a secret. Values already in the real
# environment win, so a deployment overrides the file rather than fighting it.
try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:  # the appchain still starts; PASSWORD_SALT must then be exported
    pass

import calendar
import distribution  # how much one click of a campaign budget is worth
import webhooks      # avisos para a torneira parceira (inerte sem o segredo)
import faucetpay    # identity against FaucetPay; moves no money
import social_auth  # signing in through a platform, proved rather than announced
import settlement  # the sentences wallets sign live here, shared with the browser
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, validator
from urllib.parse import urlsplit
from typing import Annotated, List, Optional, Dict
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import uvicorn
import re
import json
import math
import secrets
import hashlib
import base64
import bcrypt
import traceback
from eth_account.messages import encode_defunct
from eth_account import Account
import logging
import sqlite3
from typing import Tuple
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

CHAIN_ID = "7777"
MAX_SUPPLY = 99000000.0
PASSWORD_MIN_LENGTH = 8

# ===========================
# LOGGING CONFIGURATION
# ===========================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('vector_db_audit.log', encoding='utf-8'),
        logging.StreamHandler()
    ]
)
audit_logger = logging.getLogger('audit')

try:
    from VectorKnowledgeBase import VectorKnowledgeBase, seed_knowledge_base
    HAS_VECTOR_DB = True
except ImportError:
    HAS_VECTOR_DB = False
    print("⚠️ VectorKnowledgeBase dependencies missing. Knowledge base features disabled.")

try:
    from FraudAndBonusDetector import FraudDetector
    _fraud_detector = FraudDetector()
    HAS_FRAUD_DETECTOR = True
except ImportError:
    HAS_FRAUD_DETECTOR = False
    _fraud_detector = None
    print("⚠️ FraudDetector not available. Fraud detection disabled.")

# A documentacao publicava 99 rotas, quinze sensiveis pelo nome, e os quatro
# cabecalhos de autenticacao que a API espera. As rotas seguem guardadas; o que
# ia de graca era o reconhecimento -- ninguem precisava adivinhar nem uma rota
# nem o nome do cabecalho a forjar. Fica ligada em desenvolvimento, onde ela
# serve a quem esta construindo.
EXPOSE_API_DOCS = os.getenv("EXPOSE_API_DOCS", "0") == "1"

# json.loads aceita NaN, e NaN responde False a toda comparacao: passava por
# `<= 0`, por `> 100` e por `saldo < valor`, e o SQLite gravava NULL no razao.
ValorFinito = Annotated[float, Field(allow_inf_nan=False)]

app = FastAPI(
    title="FaucetChain Vector Knowledge API",
    description="Semantic search API for FaucetChain documentation (Secured)",
    version="2.0.0",
    docs_url="/docs" if EXPOSE_API_DOCS else None,
    redoc_url="/redoc" if EXPOSE_API_DOCS else None,
    openapi_url="/openapi.json" if EXPOSE_API_DOCS else None,
)

# CORS for frontend integration
_raw_origins = os.getenv("ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000")
ALLOWED_ORIGINS = [o.strip() for o in _raw_origins.split(",") if o.strip()]

if "*" in ALLOWED_ORIGINS:
    raise RuntimeError("ALLOWED_ORIGINS cannot contain '*' when credentials are enabled")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Cabecalhos de seguranca, montados a partir do que a pagina realmente carrega.
#
# Levantado no navegador, nao suposto: script vem de cdn.tailwindcss.com e da
# propria origem; estilo de fonts.googleapis.com; fonte de fonts.gstatic.com;
# imagem e fetch so da propria origem.
#
# `'unsafe-inline'` em script e inevitavel enquanto a configuracao do Tailwind
# for um <script> inline no index.html, e `'unsafe-eval'` enquanto o CDN do
# Tailwind compilar classe em tempo de execucao. Isso enfraquece a defesa
# contra injecao de script, mas NAO e o que esta em jogo aqui: o achado e que
# um XSS futuro roubaria o token de sessao do localStorage, e roubar exige
# MANDAR o token para fora. `connect-src 'self'` e `img-src` sem host externo
# fecham a saida -- fetch, XHR, WebSocket e beacon de imagem para dominio de
# terceiro sao recusados pelo navegador.
#
# Guardar a sessao em cookie HttpOnly seria a correcao de raiz, e continua por
# fazer: mexe no fluxo de autenticacao inteiro e nao se faz na vespera.
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

# includeSubDomains fica de fora de proposito: forca HTTPS em todo subdominio de
# faucetchain.com.br, e um subdominio ainda em HTTP sairia do ar sem aviso. Sem
# preload pelo mesmo motivo -- a lista de preload e dificil de desfazer.
# Navegador ignora HSTS recebido por HTTP (RFC 6797), entao mandar sempre e seguro.
HSTS = "max-age=15552000"


@app.middleware("http")
async def cabecalhos_de_seguranca(request: Request, call_next):
    resposta = await call_next(request)
    resposta.headers.setdefault("Content-Security-Policy", CSP)
    resposta.headers.setdefault("Strict-Transport-Security", HSTS)
    resposta.headers.setdefault("X-Content-Type-Options", "nosniff")
    resposta.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resposta.headers.setdefault("X-Frame-Options", "DENY")
    return resposta


# An unhandled exception skips the CORS middleware, so the browser sees an
# opaque "Failed to fetch" and the real error never reaches the screen. This
# turns it into an ordinary response, which the middleware then decorates.
@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    """O log recebe tudo; o cliente recebe um numero para citar.

    Isto devolvia `f"{type(exc).__name__}: {exc}"`, e aconteceu de verdade: um
    banco sem a tabela do indexer respondeu `no such table: transactions` a quem
    perguntou. Um erro de arquivo devolveria caminho absoluto do disco.

    As mensagens escritas a mao neste codigo sao boas e continuam chegando
    inteiras -- HTTPException passa longe daqui. O que esta linha cobre e o que
    ninguem previu, que e justamente onde o detalhe vaza.
    """
    incidente = secrets.token_hex(4)
    audit_logger.error(
        f"Unhandled error [{incidente}] on {request.method} {request.url.path}: {exc!r}"
    )
    return JSONResponse(
        status_code=500,
        content={"detail": f"Something failed on our side. Incident {incidente}."},
    )


# A resposta padrao repete a entrada recebida, e NaN nao se serializa em JSON:
# a recusa de um valor invalido virava 500.
@app.exception_handler(RequestValidationError)
async def entrada_invalida(request: Request, exc: RequestValidationError):
    campos = ("type", "loc", "msg")
    return JSONResponse(
        status_code=422,
        content={"detail": [{k: e[k] for k in campos if k in e} for e in exc.errors()]},
    )


def falha_interna(e: Exception) -> HTTPException:
    """O mesmo trato do tratador global, para quem levanta o 500 na mao.

    Treze sitios faziam `raise HTTPException(500, detail=str(e))`. Consertar o
    tratador global nao os alcancou, porque HTTPException nunca chega la: eles
    continuaram devolvendo o texto da excecao a quem perguntou, que e como
    `no such table: transactions` saiu daqui uma vez.

    O traceback inteiro vai para o log de auditoria. Ele identifica a funcao e
    a linha melhor do que um rotulo escrito a mao, e nao envelhece quando o
    codigo se move.
    """
    incidente = secrets.token_hex(4)
    audit_logger.error(f"Handled 500 [{incidente}]: {e!r}\n{traceback.format_exc()}")
    return HTTPException(
        status_code=500,
        detail=f"Something failed on our side. Incident {incidente}.",
    )


# Initialize Vector DB
kb = None

def init_epoch_roots_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS epoch_roots (
            epoch_id INTEGER NOT NULL,
            epoch_size INTEGER NOT NULL,
            start_height INTEGER NOT NULL,
            end_height INTEGER NOT NULL,
            root TEXT NOT NULL,
            leaf_count INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            PRIMARY KEY(epoch_id, epoch_size)
        )
    ''')
    conn.commit()
    conn.commit()
    conn.close()

def init_pending_claims_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS pending_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_address TEXT NOT NULL,
            amount REAL NOT NULL,
            timestamp INTEGER NOT NULL,
            tx_hash TEXT NOT NULL,
            block_height INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            source_platform TEXT DEFAULT 'WEB3'
        )
    ''')
    # Fase B (Proof of Claim): colunas do proof em bancos pré-existentes
    for col, decl in (("poc_nonce", "INTEGER"), ("poc_hash", "TEXT")):
        try:
            c.execute(f"ALTER TABLE pending_claims ADD COLUMN {col} {decl}")
        except sqlite3.OperationalError:
            pass  # coluna já existe
    conn.commit()
    conn.close()

def init_user_claims_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS user_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_address TEXT NOT NULL,
            amount REAL NOT NULL,
            timestamp INTEGER NOT NULL,
            tx_hash TEXT NOT NULL,
            block_height INTEGER NOT NULL,
            source_platform TEXT DEFAULT 'WEB3'
        )
    ''')
    conn.commit()
    conn.close()

def init_faucet_registry_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS faucet_registry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            wallet_address TEXT NOT NULL UNIQUE,
            registered_at INTEGER NOT NULL
        )
    ''')
    # O registro guardava nome e carteira, e nenhum caminho de volta ate a
    # torneira. O painel mostrava os fundos dela e o usuario nao tinha como
    # chegar la para claimar -- um beco visivel na propria tela.
    try:
        c.execute("ALTER TABLE faucet_registry ADD COLUMN site_url TEXT")
    except sqlite3.OperationalError:
        pass  # coluna ja existe
    conn.commit()
    conn.close()

def init_faucet_api_keys_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS faucet_api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            faucet_wallet TEXT NOT NULL,
            api_key_hash TEXT NOT NULL UNIQUE,
            created_at INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            last_used INTEGER,
            total_requests INTEGER NOT NULL DEFAULT 0,
            total_settled REAL NOT NULL DEFAULT 0.0,
            FOREIGN KEY (faucet_wallet) REFERENCES faucet_registry(wallet_address)
        )
    ''')
    # Quanto uma torneira diz estar guardando para os usuarios dela. Uma linha
    # por torneira: declarar de novo substitui a anterior, e o historico nao
    # importa aqui -- o que o painel compara e a declaracao atual contra o
    # saldo de agora.
    # Os tokens que esta rede sabe liquidar. Cada linha foi lida da cadeia:
    # `decimals` e `token_program` vem da conta do mint, e `name`/`symbol`
    # dos metadados quando existem. Um mint sem metadados entra com nome
    # nulo, em vez de um rotulo que ninguem pode conferir.
    # O que cada saque relayado custou. Tres parcelas, todas conhecidas
    # antes de enviar -- nada aqui e estimativa.
    c.execute('''
        CREATE TABLE IF NOT EXISTS relayer_spend (
            signature TEXT PRIMARY KEY,
            batch_id INTEGER NOT NULL,
            recipient TEXT NOT NULL,
            mint TEXT,
            amount INTEGER NOT NULL,
            base_fee INTEGER NOT NULL,
            priority_fee INTEGER NOT NULL,
            rent_lamports INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS token_registry (
            mint TEXT PRIMARY KEY,
            cluster TEXT NOT NULL,
            name TEXT,
            symbol TEXT,
            decimals INTEGER NOT NULL,
            token_program TEXT NOT NULL,
            settleable INTEGER NOT NULL,
            note TEXT,
            added_at INTEGER NOT NULL
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS faucet_reserves (
            faucet_wallet TEXT PRIMARY KEY,
            amount REAL NOT NULL,
            declared_at INTEGER NOT NULL,
            signature TEXT,
            FOREIGN KEY (faucet_wallet) REFERENCES faucet_registry(wallet_address)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS faucet_settlements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            faucet_wallet TEXT NOT NULL,
            user_wallet TEXT NOT NULL,
            amount REAL NOT NULL,
            tx_hash TEXT NOT NULL,
            timestamp INTEGER NOT NULL,
            api_key_used TEXT NOT NULL
        )
    ''')
    # Fase 1 da FaucetPay: a conta do dev ao lado da torneira dele. Vira coluna
    # e nao tabela nova porque e atributo da chave, nao entidade -- e
    # `faucetpay_proved_at` nulo significa nomeada, nunca provada.
    for column, decl in (
        ("faucetpay_address", "TEXT"),
        ("faucetpay_user_hash", "TEXT"),
        ("faucetpay_linked_at", "INTEGER"),
        ("faucetpay_proof_amount", "INTEGER"),
        ("faucetpay_proved_at", "INTEGER"),
    ):
        try:
            c.execute(f"ALTER TABLE faucet_api_keys ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError:
            pass  # already there

    # A coluna guardava a chave em claro, e uma leitura do banco entregava o
    # direito de distribuir em nome de todas as torneiras. Agora guarda o
    # sha256 dela, e o nome diz isso -- `api_key` com um hash dentro e o tipo
    # de mentira no esquema que custa caro um ano depois.
    #
    # sha256 e nao bcrypt de proposito: a chave e `fch_` mais 32 bytes
    # aleatorios, entao nao ha dicionario a tentar, e a busca precisa ser
    # determinavel para continuar indexada. E a mesma escolha que `_hash_token`
    # faz para as sessoes.
    #
    # A chave que cada parceiro ja tem continua valendo: quem chega e hasheado
    # antes da comparacao. O que se perde e a capacidade de mostra-la de novo.
    colunas = {r[1] for r in c.execute("PRAGMA table_info(faucet_api_keys)")}
    if "api_key_hash" not in colunas:
        c.execute("ALTER TABLE faucet_api_keys RENAME COLUMN api_key TO api_key_hash")
        em_claro = c.execute(
            "SELECT id, api_key_hash FROM faucet_api_keys WHERE api_key_hash LIKE 'fch_%'"
        ).fetchall()
        for linha in em_claro:
            c.execute("UPDATE faucet_api_keys SET api_key_hash = ? WHERE id = ?",
                      (_hash_token(linha[1]), linha[0]))
        if em_claro:
            print(f"  {len(em_claro)} chave(s) de API convertidas para hash")

    conn.commit()
    conn.close()

def init_microclaims_tables():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS microclaims_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            faucet_wallet TEXT NOT NULL,
            user_wallet TEXT NOT NULL,
            virtual_balance REAL NOT NULL DEFAULT 0.0,
            total_claimed REAL NOT NULL DEFAULT 0.0,
            total_withdrawn REAL NOT NULL DEFAULT 0.0,
            claim_count INTEGER NOT NULL DEFAULT 0,
            last_claim_at INTEGER,
            created_at INTEGER NOT NULL,
            UNIQUE(faucet_wallet, user_wallet)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS microclaims_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            faucet_wallet TEXT NOT NULL,
            user_wallet TEXT NOT NULL,
            amount REAL NOT NULL,
            event_type TEXT NOT NULL,
            tx_hash TEXT,
            timestamp INTEGER NOT NULL
        )
    ''')
    conn.commit()
    conn.close()

def init_internal_faucet():
    conn = get_db_connection()
    c = conn.cursor()
    wallet = os.getenv("INTERNAL_FAUCET_WALLET")
    key = os.getenv("INTERNAL_FAUCET_API_KEY")
    if not wallet or not key:
        conn.close()
        audit_logger.warning("Internal faucet bootstrap skipped: INTERNAL_FAUCET_WALLET or INTERNAL_FAUCET_API_KEY not configured")
        return
    try:
        timestamp = int(_time.time())
        c.execute("INSERT OR IGNORE INTO faucet_registry (name, wallet_address, registered_at) VALUES (?, ?, ?)",
                  ("FaucetInternal", wallet, timestamp))
        c.execute("SELECT id FROM faucet_api_keys WHERE api_key_hash = ?", (_hash_token(key),))
        if not c.fetchone():
            c.execute("INSERT INTO faucet_api_keys (faucet_wallet, api_key_hash, created_at, is_active) VALUES (?, ?, ?, 1)",
                      (wallet, _hash_token(key), timestamp))
        conn.commit()
    except Exception as e:
        print(f"⚠️ Failed to init internal faucet: {e}")
    finally:
        conn.close()

def generate_api_key() -> str:
    """Generate a secure FaucetHub API key with prefix fch_"""
    return f"fch_{secrets.token_hex(32)}"

def keccak256(data: bytes) -> bytes:
    """
    Keccak-256 compatible com Solidity keccak256.
    Requer uma dependencia:
    - eth-hash (recomendado) ou
    - pycryptodome (Crypto.Hash.keccak)
    """
    try:
        from eth_hash.auto import keccak  # type: ignore
        return keccak(data)
    except Exception:
        try:
            from Crypto.Hash import keccak as keccaklib  # type: ignore
            k = keccaklib.new(digest_bits=256)
            k.update(data)
            return k.digest()
        except Exception as e:
            raise HTTPException(
                status_code=501,
                detail="Keccak dependency missing. Install 'eth-hash' or 'pycryptodome' to enable Merkle proofs."
            ) from e

def _hex_to_bytes32(h: str) -> bytes:
    if h.startswith("0x"):
        h = h[2:]
    b = bytes.fromhex(h)
    if len(b) != 32:
        raise HTTPException(status_code=400, detail="Expected 32-byte hex (bytes32)")
    return b

def _leaf_hash_from_block_hash(block_hash_hex: str) -> bytes:
    # leafHash = keccak256(bytes32(blockHash))
    leaf = _hex_to_bytes32(block_hash_hex)
    return keccak256(leaf)

def compute_merkle_root_and_proof(block_hashes_hex: List[str], index: int) -> Tuple[str, List[str], str]:
    """
    Merkle tree:
    - leafHash = keccak256(bytes32(blockHash))
    - parent = keccak256(left || right)
    - if odd number of nodes at any level: duplicate last
    Returns: (rootHex, siblingsHex[], leafHashHex)
    """
    if index < 0 or index >= len(block_hashes_hex):
        raise HTTPException(status_code=400, detail="Index out of range")
    level = [_leaf_hash_from_block_hash(h) for h in block_hashes_hex]
    leaf_hash = level[index]
    proof: List[bytes] = []
    idx = index
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        sibling = level[idx ^ 1]
        proof.append(sibling)
        # build next level
        next_level: List[bytes] = []
        for i in range(0, len(level), 2):
            next_level.append(keccak256(level[i] + level[i + 1]))
        level = next_level
        idx //= 2
    root = level[0]
    return "0x" + root.hex(), ["0x" + p.hex() for p in proof], "0x" + leaf_hash.hex()


def claims_merkle_root(tx_hashes: List[str]) -> str:
    """Merkle root dos claims de um bloco (Fase B).

    - folhas ORDENADAS lexicograficamente por tx_hash — regra canônica que
      torna o root independente da ordem de persistência/consulta (o auditor
      externo recomputa sem precisar conhecer a ordem de inserção)
    - leaf = keccak256(utf8(tx_hash))  — robusto a hashes de qualquer formato
    - parent = keccak256(left || right); nível ímpar duplica o último
    (mesma regra de combinação do compute_merkle_root_and_proof)
    """
    if not tx_hashes:
        return "0x" + "0" * 64
    level = [keccak256(h.encode()) for h in sorted(tx_hashes)]
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [keccak256(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return "0x" + level[0].hex()


# Movimentos (saque de torneira, transferencia, stake, deposito...) entram no
# proximo bloco selado. Antes ficavam com block_height = 0 para sempre: estavam no
# extrato, mas fora de qualquer raiz, e uma linha alterada no banco nao deixava
# rastro. verify_chain.py monta a mesma folha.
# ponytail: teto fixo por bloco; o que sobra espera o bloco seguinte.
MAX_MOVEMENTS_PER_BLOCK = 500

# Primeira altura selada com a folha v2 (tipo|hash|de|para|unidades, com a
# MINING_FEE dentro). Sem a variavel, tudo segue v1. Os blocos antigos nao sao
# refeitos: o bloco desta altura leva a folha CHECKPOINT com a raiz dos creditos
# antigos (reconcile.checkpoint_leaves). Escolha uma altura acima da ponta no
# dia da migracao: um bloco ja selado em v1 nessa altura nao confere mais.
# ponytail: o numero vem do operador; nada impede escolher uma altura ja selada.
LEAF_V2_FROM = int(os.getenv("LEAF_V2_FROM_HEIGHT", "0")) or None


def movement_leaf(tx_hash: str, from_addr: str, to_addr: str, value) -> str:
    """Folha de um movimento. So o hash nao prende o valor: trocar `value` no
    banco manteria a folha igual. Com origem, destino e valor dentro, muda a raiz."""
    return f"{tx_hash}|{from_addr}|{to_addr}|{float(value)!r}"


def init_blocks_merkle_column():
    """Fase B: coluna merkle_root no header dos blocos (bancos pré-existentes)."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("ALTER TABLE blocks ADD COLUMN merkle_root TEXT")
    except sqlite3.OperationalError:
        pass  # coluna já existe
    conn.commit()
    conn.close()


def init_users_table():

    conn = get_db_connection()
    c = conn.cursor()
    # Which platform identity reaches which account. The account is derived
    # from the identity, so this table is not the source of truth for that --
    # it exists so somebody who links Telegram to an account they already have
    # reaches *that* account, the way a linked Solana wallet does.
    c.execute('''
        CREATE TABLE IF NOT EXISTS social_identities (
            provider    TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            address     TEXT NOT NULL,
            verified_at INTEGER NOT NULL,
            PRIMARY KEY (provider, provider_id)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            wallet_address TEXT UNIQUE NOT NULL,
            created_at INTEGER
        )
    ''')
    conn.commit()
    conn.close()

TRUSTED_PROXIES = os.getenv("FORWARDED_ALLOW_IPS", "")


@app.on_event("startup")
async def announce_proxy_mode():
    """Diz, no arranque, de quem o rate limit acha que as requisicoes vem.

    Sem --proxy-headers o servidor atras de um tunel ve 127.0.0.1 em tudo e
    aplica um teto unico a internet inteira: um abusador sozinho derruba o
    servico para todos, e os tetos por IP viram tetos globais. Nada nisso
    aparece em log de erro, porque nada falha -- so protege a coisa errada.
    """
    if TRUSTED_PROXIES:
        audit_logger.info(
            f"Rate limiting keys on the forwarded client IP, trusting {TRUSTED_PROXIES}. "
            "Start uvicorn with --proxy-headers for this to take effect."
        )
    else:
        audit_logger.warning(
            "FORWARDED_ALLOW_IPS is unset: rate limiting keys on the TCP peer. "
            "Correct when the API is reached directly. Behind a proxy or tunnel "
            "every visitor arrives as one address and shares one bucket, which "
            "turns the limit into a denial-of-service amplifier."
        )


@app.on_event("startup")
async def startup_event():
    """Initialize the knowledge base on startup (gracefully)."""
    global kb
    if HAS_VECTOR_DB:
        try:
            kb = VectorKnowledgeBase()
            stats = kb.get_stats()
            if stats['total_documents'] == 0:
                print("Database empty, seeding with initial documents...")
                kb = seed_knowledge_base()
            else:
                print(f"Loaded existing database with {stats['total_documents']} documents")
        except Exception as e:
            print(f"Failed to initialize knowledge base: {e}")
            kb = None
    else:
        print("Knowledge base disabled (dependencies missing)")

    # Merkle / epoch roots storage
    try:
        init_epoch_roots_table()
    except Exception as e:
        print(f"⚠️ Failed to init epoch_roots table: {e}")

    # Fase B: header do bloco com Merkle root dos claims
    try:
        init_blocks_merkle_column()
    except Exception as e:
        print(f"⚠️ Failed to init blocks.merkle_root column: {e}")

    try:
        init_user_claims_table()
    except Exception as e:
        print(f"⚠️ Failed to init user_claims table: {e}")

    try:
        init_pending_claims_table()
    except Exception as e:
        print(f"⚠️ Failed to init pending_claims table: {e}")

    try:
        init_faucet_registry_table()
    except Exception as e:
        print(f"⚠️ Failed to init faucet_registry table: {e}")

    try:
        init_faucet_api_keys_table()
    except Exception as e:
        print(f"⚠️ Failed to init faucet_api_keys table: {e}")

    try:
        init_microclaims_tables()
    except Exception as e:
        print(f"⚠️ Failed to init microclaims tables: {e}")

    try:
        init_internal_faucet()
    except Exception as e:
        print(f"⚠️ Failed to init internal faucet: {e}")

# Rate Limiting Storage (in-memory, use Redis in production)
rate_limit_storage = defaultdict(list)
RATE_LIMIT_MAX_REQUESTS = 100  # Max requests per window
# On for local development; has to be turned off when the API is reachable from
# outside, which is the only situation where trusting 127.0.0.1 is dangerous.
RATE_LIMIT_TRUST_LOCALHOST = os.getenv("RATE_LIMIT_TRUST_LOCALHOST", "1") != "0"
# Hourly ceilings. A route that is open by design cannot know who is calling,
# so the ceiling is the only thing between it and a loop.
AUTH_HOURLY_PER_IP = int(os.getenv("AUTH_HOURLY_PER_IP", "30"))
REGISTER_HOURLY_PER_IP = int(os.getenv("REGISTER_HOURLY_PER_IP", "10"))
TRACKER_HOURLY_PER_IP = int(os.getenv("TRACKER_HOURLY_PER_IP", "60"))
HOLDINGS_HOURLY_PER_IP = int(os.getenv("HOLDINGS_HOURLY_PER_IP", "120"))
# Este teto nao e por IP, e por no, e o balde "mining" e UM so para heartbeat,
# explore e disconnect. A conta de um no honesto, com os intervalos que o
# mining-node usa (miner-core.js: heartbeat 30s, EXPLORE_SECONDS = 30):
#
#     heartbeat  120/hora
#     explore    120/hora
#                ---------
#                240/hora
#
# Contra 300, isso deixava 60 chamadas de folga. Qualquer reinicio, reconexao
# ou tentativa repetida passava do teto, e o no levava 429 no heartbeat ate a
# janela deslizar -- aparecendo offline no painel, perdendo a epoca, por estar
# fazendo exatamente o que foi desenhado para fazer. Aconteceu em 18/10/2026.
#
# 900 da folga de 3,75x sobre o trafego honesto e ainda segura um laco solto,
# que faria milhares. Baixar este numero sem refazer a conta acima repete o
# mesmo dia.
MINING_HOURLY_PER_NODE = int(os.getenv("MINING_HOURLY_PER_NODE", "900"))
# Nos NOVOS por IP por hora. Reconectar um no existente nao conta, entao reiniciar
# o minerador quantas vezes quiser nao esbarra nisto. Oito deixa folga para quem
# roda varios nos legitimos numa maquina e ainda assim encarece registro em massa.
MINING_REGISTER_HOURLY_PER_IP = int(os.getenv("MINING_REGISTER_HOURLY_PER_IP", "8"))
RATE_LIMIT_WINDOW = timedelta(minutes=1)  # Time window

# Explore rate limiting (per node_id, in-memory)
explore_last_call: Dict[str, float] = {}
EXPLORE_MIN_INTERVAL = 10  # minimum seconds between explore calls per node

# How long the elected sealer gets before anyone may seal in their place.
#
# The draw is a head start, not a veto. Without this the chain halts the
# moment an elected staker stops showing up -- and since the round is seeded
# from the tip, which only moves when a block is sealed, the same absent
# sealer is elected on every call afterwards. That is not a stall, it is a
# standstill: this chain sat on block 19 from June to September behind an
# address holding 0.1% of the stake.
#
# Measured from the oldest waiting claim rather than from the tip, because the
# promise is about claims, not blocks: no claim waits longer than this for
# somebody to be allowed to seal it.
SEALER_GRACE_SECONDS = int(os.getenv("SEALER_GRACE_SECONDS", "60"))

# Sensitive data patterns to filter
SENSITIVE_PATTERNS = [
    r'0x[a-fA-F0-9]{64}',  # Private keys
    r'[a-zA-Z0-9]{64,}',   # Long hex strings (potential keys)
    r'sk_[a-zA-Z0-9]{32,}', # API keys
    r'pk_[a-zA-Z0-9]{32,}', # Private keys
]


# ===========================
# SECURITY UTILITIES
# ===========================

def sanitize_input(text: str) -> str:
    """
    Sanitize user input to prevent injection attacks.
    - Remove SQL injection patterns
    - Remove script tags
    - Limit length
    """
    if not text:
        return ""
    
    # Remove potential script tags
    text = re.sub(r'<script[^>]*>.*?</script>', '', text, flags=re.IGNORECASE | re.DOTALL)
    
    # Remove SQL injection patterns
    sql_patterns = [r';\s*DROP', r';\s*DELETE', r';\s*INSERT', r'UNION\s+SELECT']
    for pattern in sql_patterns:
        text = re.sub(pattern, '', text, flags=re.IGNORECASE)
    
    # Limit length to prevent DoS
    max_length = 1000
    if len(text) > max_length:
        text = text[:max_length]
    
    return text.strip()

def check_rate_limit(client_ip: str) -> bool:
    """
    Check if client has exceeded rate limit.
    Returns True if allowed, False if rate limited.
    Localhost is exempt since mining node and frontend share the same IP in dev.
    """
    # Exempt localhost/loopback — mining endpoints have their own per-node rate
    # limits. Opt-in, because behind a reverse proxy on the same host every
    # caller arrives as 127.0.0.1, and this would switch rate limiting off for
    # the whole internet at exactly the moment the API stops being local.
    if RATE_LIMIT_TRUST_LOCALHOST and client_ip in ("127.0.0.1", "::1", "localhost"):
        return True

    now = datetime.now()
    
    # Clean old requests outside the window
    rate_limit_storage[client_ip] = [
        req_time for req_time in rate_limit_storage[client_ip]
        if now - req_time < RATE_LIMIT_WINDOW
    ]
    
    # Check if under limit
    if len(rate_limit_storage[client_ip]) >= RATE_LIMIT_MAX_REQUESTS:
        return False
    
    # Add current request
    rate_limit_storage[client_ip].append(now)
    return True

def audit_log(event_type: str, client_ip: str, data: Dict):
    """Log security-relevant events for audit trail."""
    audit_logger.info(json.dumps({
        "timestamp": datetime.now().isoformat(),
        "event": event_type,
        "client_ip": client_ip,
        "data": data
    }))

def contains_sensitive_data(text: str) -> bool:
    """Check if text contains sensitive data patterns."""
    for pattern in SENSITIVE_PATTERNS:
        if re.search(pattern, text):
            return True
    return False

# ===========================
# WEBSOCKET MANAGER
# ===========================

class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        audit_logger.info(f"New WebSocket connection. Active: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            audit_logger.info(f"WebSocket disconnected. Active: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception as e:
                audit_logger.error(f"Error broadcasting to WS: {e}")

manager = ConnectionManager()

# ===========================
# DATABASE UTILITIES
# ===========================

def get_db_connection():
    conn = sqlite3.connect('blockchain.db')
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    return conn

# ===========================
# PYDANTIC MODELS
# ===========================

class BlockInfo(BaseModel):
    height: int
    hash: str
    validator: str
    tx_count: int
    timestamp: int
    reward: float

class TransactionInfo(BaseModel):
    hash: str
    block_height: int
    from_address: str
    to_address: Optional[str]
    value: float
    timestamp: int
    # Sem isto o response_model descartava o tipo, e o painel nunca via STAKE/UNSTAKE.
    tx_type: Optional[str] = None

class SearchQuery(BaseModel):
    query: str
    top_k: int = 3
    filter_category: Optional[str] = None
    
    @validator('query')
    def validate_query(cls, v):
        if not v or len(v.strip()) == 0:
            raise ValueError('Query cannot be empty')
        if len(v) > 1000:
            raise ValueError('Query too long (max 1000 chars)')
        return sanitize_input(v)
    
    @validator('top_k')
    def validate_top_k(cls, v):
        if v < 1 or v > 10:
            raise ValueError('top_k must be between 1 and 10')
        return v

class SearchResult(BaseModel):
    id: str
    content: str
    metadata: Dict
    score: float

class AddDocumentRequest(BaseModel):
    content: str
    metadata: Optional[Dict] = None
    doc_id: Optional[str] = None
    
    @validator('content')
    def validate_content(cls, v):
        if not v or len(v.strip()) == 0:
            raise ValueError('Content cannot be empty')
        if contains_sensitive_data(v):
            raise ValueError('Content contains sensitive data (private keys, etc.)')
        return sanitize_input(v)

# Update existing startup to include DB initialization if needed
@app.get("/api/health")
async def root():
    """Health check endpoint.

    "indexer_db" media a busca vetorial, nao o banco do indexer, e chamava de
    "error" uma funcionalidade opcional que simplesmente nao esta instalada em
    producao. Quem lia via a palavra error ao lado da palavra db e ia procurar
    um banco quebrado que nunca existiu.

    Agora cada campo mede o que o nome dele diz. "indexer_db" continua
    existindo porque ja ha quem leia este endpoint, mas passou a responder
    sobre o banco de verdade.
    """
    try:
        conn = get_db_connection()
        try:
            conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone()
            indexer = "active"
        finally:
            conn.close()
    except Exception:
        indexer = "error"

    return {
        "status": "online",
        "service": "FaucetChain Vector Knowledge API",
        "version": "1.1.0",
        "indexer_db": indexer,
        # Opcional: sem as dependencias de vetor a API inteira funciona, so a
        # busca semantica fica fora. Ausente nao e falha.
        "vector_search": "active" if kb else "unavailable",
    }

@app.post("/api/vector-search", response_model=List[SearchResult])
async def vector_search(query: SearchQuery, request: Request):
    """Semantic search endpoint with security features."""
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        audit_log("RATE_LIMIT_EXCEEDED", client_ip, {"query": query.query[:100]})
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    
    audit_log("SEARCH_QUERY", client_ip, {"query": query.query[:200]})
    if not kb:
        raise HTTPException(status_code=503, detail="Knowledge base not initialized")
    
    try:
        filter_metadata = {"category": query.filter_category} if query.filter_category else None
        results = kb.search(query.query, top_k=query.top_k, filter_metadata=filter_metadata)
        return results
    except Exception as e:
        audit_log("SEARCH_ERROR", client_ip, {"error": str(e)})
        raise falha_interna(e)

# Escreve na base que o assistente le. Operador, nao usuario.
@app.post("/api/add-document")
async def add_document(doc: AddDocumentRequest, request: Request,
                       x_operator_token: Optional[str] = Header(None)):
    """Add a new document to the knowledge base.

    What goes in here is what the in-app assistant later repeats as fact, so an
    open write is a way to put words in its mouth.
    """
    require_operator(x_operator_token)
    if not HAS_VECTOR_DB:
        raise HTTPException(status_code=501, detail="Vector DB not available")
        
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    
    if not kb:
        raise HTTPException(status_code=503, detail="Knowledge base not initialized")
    
    try:
        doc_id = kb.add_document(doc.content, doc.metadata, doc.doc_id)
        return {"status": "success", "doc_id": doc_id}
    except Exception as e:
        raise falha_interna(e)

@app.websocket("/ws/network")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Keep connection alive, wait for anything (we don't expect client messages)
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)

@app.post("/api/internal/notify-block")
async def notify_block(payload: dict, request: Request):
    """Internal endpoint for indexer to notify API of new blocks."""
    expected_secret = os.getenv("INTERNAL_SECRET")
    if not expected_secret:
        raise HTTPException(status_code=503, detail="Internal secret not configured")
    if not hmac.compare_digest(request.headers.get("X-Internal-Secret", "").encode(), expected_secret.encode()):
        raise HTTPException(status_code=403, detail="Unauthorized internal call")
    try:
        # Trigger broadcast to all UI clients
        await manager.broadcast({
            "type": "NEW_BLOCK",
            "data": payload
        })
        return {"status": "broadcasted"}
    except Exception as e:
        audit_log("NOTIFY_ERROR", "internal", {"error": str(e)})
        raise falha_interna(e)

# [REMOVED] Duplicate /api/blocks endpoint — kept the version at line ~670 which uses user_claims + transactions

@app.get("/api/address/{address}/transactions", response_model=List[TransactionInfo])
def get_address_transactions(address: str, limit: int = 50):
    """Get real transaction history for an address."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        try:
            c.execute('''
                SELECT * FROM transactions 
                WHERE from_address = ? OR to_address = ? 
                ORDER BY timestamp DESC LIMIT ?
            ''', (address.strip().lower(), address.strip().lower(), limit))
            rows = c.fetchall()
        except sqlite3.OperationalError:
            rows = []
            
        conn.close()
        
        return [dict(row) for row in rows]
    except Exception as e:
        raise falha_interna(e)

def _site_navegavel(v):
    # Vira href numa tela publica.
    v = (v or "").strip()
    if not v:
        return None
    partes = urlsplit(v)
    if len(v) > 300 or partes.scheme not in ("http", "https") or not partes.netloc:
        raise ValueError("site_url must be an http or https address up to 300 characters")
    return v


class FaucetRegisterRequest(BaseModel):
    name: str
    wallet_address: str
    site_url: Optional[str] = None
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

    @validator("name")
    def nome_curto(cls, v):
        if not v.strip() or len(v) > 100:
            raise ValueError("name must have between 1 and 100 characters")
        return v

    _site = validator("site_url", allow_reuse=True)(_site_navegavel)


class FaucetSiteRequest(BaseModel):
    wallet_address: str
    site_url: Optional[str] = None
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

    _site = validator("site_url", allow_reuse=True)(_site_navegavel)


@app.post("/api/faucethub/site")
async def set_faucet_site(req: FaucetSiteRequest, x_session_token: Optional[str] = Header(None)):
    """Set or clear the site of a faucet that is already registered.

    The FaucetHub list shows only faucets with a site, and before this route a
    faucet registered without one had no way to get on it.
    """
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    require_action_signature(
        wallet_lower,
        settlement.faucet_site_message(wallet_lower, req.site_url, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    conn = get_db_connection()
    try:
        cur = conn.execute("UPDATE faucet_registry SET site_url = ? WHERE wallet_address = ?",
                           (req.site_url, wallet_lower))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Faucet not registered")
        conn.commit()
    finally:
        conn.close()
    return {"status": "success", "wallet_address": wallet_lower, "site_url": req.site_url}

@app.post("/api/faucethub/register")
async def register_faucet(req: FaucetRegisterRequest, request: Request,
                          x_session_token: Optional[str] = Header(None)):
    # Cada registro devolve uma chave de API. Sem teto, um laco fabrica
    # torneiras e chaves ate encher a tabela.
    if not within_rate("register", request.client.host, REGISTER_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many registrations from here this hour.")
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # A chave que sai daqui paga do saldo desta carteira (/settle). Sem prova
    # de dono, registrar a carteira de outra pessoa entregava o saldo dela.
    require_action_signature(
        wallet_lower,
        settlement.faucet_register_message(wallet_lower, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    conn = get_db_connection()
    c = conn.cursor()
    api_key = generate_api_key()
    try:
        timestamp = int(datetime.now().timestamp())
        c.execute('''
            INSERT INTO faucet_registry (name, wallet_address, registered_at, site_url)
            VALUES (?, ?, ?, ?)
        ''', (req.name, wallet_lower, timestamp, (req.site_url or '').strip() or None))
        c.execute('''
            INSERT INTO faucet_api_keys (faucet_wallet, api_key_hash, created_at)
            VALUES (?, ?, ?)
        ''', (wallet_lower, _hash_token(api_key), timestamp))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="Wallet address already registered")
    except Exception as e:
        conn.close()
        raise falha_interna(e)
    
    conn.close()
    return {
        "status": "success",
        "message": "Faucet registered successfully",
        "api_key": api_key,
        "wallet_address": wallet_lower
    }

@app.get("/api/faucethub/faucets")
async def get_faucets():
    conn = get_db_connection()
    c = conn.cursor()
    
    try:
        c.execute("SELECT name, wallet_address, registered_at, site_url FROM faucet_registry ORDER BY registered_at DESC")
        faucets = c.fetchall()
    except sqlite3.OperationalError:
        conn.close()
        return []

    result = []
    current_time = int(datetime.now().timestamp())
    
    for row in faucets:
        wallet = row["wallet_address"]
        balance_info = await get_user_balance(wallet)
        
        # 'transactions' e criada pelo indexer_service, nao por este processo:
        # num banco novo o painel inteiro respondia 500 por causa desta linha,
        # enquanto a consulta de settlements duas linhas abaixo ja se protegia.
        try:
            c.execute("SELECT COUNT(*) FROM transactions WHERE from_address = ? AND timestamp > ?", (wallet, current_time - 3600))
            tx_count = c.fetchone()[0]
        except sqlite3.OperationalError:
            tx_count = 0
        
        # Check settlement count
        try:
            c.execute("SELECT COUNT(*), COALESCE(SUM(amount),0) FROM faucet_settlements WHERE faucet_wallet = ?", (wallet,))
            settle_row = c.fetchone()
            settle_count = settle_row[0]
            settle_volume = settle_row[1]
        except sqlite3.OperationalError:
            settle_count = 0
            settle_volume = 0.0
        
        # A reserva que o proprietario declarou, se declarou. Sem ela o saldo
        # ao lado nao quer dizer nada: 500 $CLAIM e muito ou pouco depender do
        # que a torneira prometeu, e so o proprietario sabe isso.
        try:
            c.execute("SELECT amount, declared_at FROM faucet_reserves WHERE faucet_wallet = ?", (wallet,))
            res_row = c.fetchone()
        except sqlite3.OperationalError:
            res_row = None
        reserve = res_row["amount"] if res_row else 0.0
        declared_at = res_row["declared_at"] if res_row else None
        # O que a torneira deve de verdade. Estava no banco desde sempre, e o
        # painel comparava o saldo contra a declaracao em vez disto.
        owed = faucet_owed(conn, wallet)

        status = "Ativa" if tx_count > 0 else "Hiato"
        
        result.append({
            "name": row["name"],
            "wallet_address": wallet,
            "liquidity": balance_info["total_claim"],
            "reserve": reserve,
            "reserve_declared_at": declared_at,
            "owed": round(owed, 4),
            # Cobertura agora e caucao sobre divida, nao saldo sobre promessa:
            # o dinheiro que responde, contra aquilo que ele responde.
            "coverage": settlement.reserve_coverage(reserve, owed),
            "status": status,
            "recent_txs": tx_count,
            "settlements": settle_count,
            "volume_settled": round(settle_volume, 4),
            "registered_at": row["registered_at"],
            "site_url": row["site_url"]
        })
        
    conn.close()
    return result

@app.get("/api/faucethub/my-key/{wallet}")
async def get_my_api_key(wallet: str):
    """Usage figures for a faucet. Deliberately no key.

    This used to return `api_key` to anyone who asked, keyed on the faucet's
    wallet address -- which GET /api/faucethub/faucets publishes. Reading the
    directory was enough to take over any partner faucet and distribute in its
    name. Nothing reveals a key now: only its sha256 is stored, so the key is
    shown once at registration and once at POST /api/faucethub/regenerate-key,
    and whoever loses it rotates it.

    What stays here is not secret: the directory already names the faucet, and
    these are counters against it.
    """
    try:
        wallet_lower = normalize_address(wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT created_at, is_active, last_used, total_requests, total_settled
        FROM faucet_api_keys WHERE faucet_wallet = ? AND is_active = 1
    ''', (wallet_lower,))
    row = c.fetchone()
    conn.close()
    
    if not row:
        raise HTTPException(status_code=404, detail="No active API key found for this wallet")
    
    return {
        "created_at": row["created_at"],
        "is_active": bool(row["is_active"]),
        "last_used": row["last_used"],
        "total_requests": row["total_requests"],
        "total_settled": row["total_settled"]
    }

class RevealKeyRequest(BaseModel):
    wallet_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


# POST /api/faucethub/reveal-key foi removido em 8 de outubro de 2026.
#
# Ele devolvia a chave viva ao dono da torneira, e para isso ela precisava
# existir em claro no banco. O preco era que uma unica leitura do banco
# entregava o direito de distribuir em nome de todas as torneiras de uma vez.
#
# Agora so o sha256 e guardado, entao nao ha o que revelar: a chave aparece uma
# vez na criacao e uma vez na rotacao, e quem a perder rotaciona. A propria tela
# ja dizia "mostrada uma vez so" -- isto alinha o codigo ao que ela promete.
#
# `RevealKeyRequest` e `settlement.api_key_reveal_message` continuam aqui de
# proposito: um cliente antigo que ainda poste para esta rota recebe 404 do
# FastAPI, e nao um erro de importacao em outro lugar do arquivo.


class RegenerateKeyRequest(BaseModel):
    wallet_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

@app.post("/api/faucethub/regenerate-key")
async def regenerate_api_key(req: RegenerateKeyRequest, x_session_token: Optional[str] = Header(None)):
    """Retire the current key and issue a new one, for the owning wallet only.

    Unsigned, this was the sharper half of the same hole as my-key: a wallet
    address off the public directory bought a brand new key AND cut off the
    real owner, whose faucet then failed every call it made afterwards.
    """
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    require_action_signature(
        wallet_lower,
        settlement.api_key_rotate_message(wallet_lower, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    
    conn = get_db_connection()
    c = conn.cursor()
    
    # Check faucet exists
    c.execute("SELECT id FROM faucet_registry WHERE wallet_address = ?", (wallet_lower,))
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Faucet not registered")
    
    # Deactivate all old keys
    c.execute("UPDATE faucet_api_keys SET is_active = 0 WHERE faucet_wallet = ?", (wallet_lower,))
    
    # Generate new key
    new_key = generate_api_key()
    timestamp = int(datetime.now().timestamp())
    c.execute('''
        INSERT INTO faucet_api_keys (faucet_wallet, api_key_hash, created_at)
        VALUES (?, ?, ?)
    ''', (wallet_lower, _hash_token(new_key), timestamp))
    conn.commit()
    conn.close()
    
    return {"status": "success", "api_key": new_key, "wallet_address": wallet_lower}


# ---------------------------------------------------------------------------
# FaucetPay, fase 1: identidade. Nenhum centavo passa por aqui.
# ---------------------------------------------------------------------------

class FaucetPayLinkRequest(BaseModel):
    wallet_address: str
    faucetpay_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


class ReserveRequest(BaseModel):
    wallet_address: str
    amount: float
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


def faucet_owed(conn, faucet_wallet: str) -> float:
    """O que a torneira deve aos usuarios dela, medido -- nao declarado.

    A soma dos saldos virtuais que os usuarios daquela torneira ainda podem
    sacar. Este numero o sistema ja sabia desde sempre; o painel e que comparava
    o saldo contra uma declaracao quando tinha a divida real a mao.
    """
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(virtual_balance), 0) FROM microclaims_ledger WHERE faucet_wallet = ?",
            (faucet_wallet,)).fetchone()
    except sqlite3.OperationalError:
        return 0.0
    return float(row[0] or 0.0)


def _torneira_do_usuario(conn, conta: str) -> str:
    """A torneira parceira, se este usuario for dela. Senao, string vazia.

    Um usuario pode ter claimado em varias torneiras, e so os saques da
    parceira sao dela para receber. O registro de campanha entra na conta
    porque desde o claim separado por token existe usuario que so tem claim de
    campanha e nenhuma linha no livro de $CLAIM.
    """
    alvo = webhooks.torneira()
    if not alvo:
        return ""
    for sql in ("SELECT 1 FROM microclaims_ledger WHERE faucet_wallet = ? AND user_wallet = ?",
                "SELECT 1 FROM campaign_claim_cooldown WHERE faucet_wallet = ? AND user_wallet = ?"):
        try:
            if conn.execute(sql, (alvo, conta)).fetchone():
                return alvo
        except sqlite3.OperationalError:
            pass
    return ""


def _avisar_saque(tipo: str, faucet: str, conta: str, quantia: float, token: str,
                  tx_hash: str, reason: str = None):
    """Avisa a parceira sobre um saque de $CLAIM de um usuario dela.

    Nunca levanta: um saque ja liquidado nao pode falhar porque o aviso falhou.
    Enfileira e volta; quem envia e o laco de fundo.
    """
    alvo = webhooks.torneira()
    if not alvo or not webhooks.configurado() or (faucet or "").lower() != alvo:
        return
    try:
        conn = get_db_connection()
        try:
            linha = conn.execute(
                "SELECT solana_address FROM solana_links WHERE user_address = ?",
                (conta,)).fetchone()
            if not linha:
                # solana_address e obrigatorio do outro lado -- e por ele que a
                # parceira acha o usuario dela. Sem ele o evento chegaria
                # inutil. E o mesmo buraco que deixa recompensa de campanha
                # parada sem liquidar, entao fica no log, nomeado.
                audit_logger.warning(
                    "Webhook %s nao enviado: %s nao tem carteira Solana ligada", tipo, conta)
                return
            dados = {
                "solana_address": linha["solana_address"],
                "account": conta,
                "amount": quantia,
                "token": token,
                "tx_hash": tx_hash,
                "faucet_wallet": alvo,
            }
            if reason:
                dados["reason"] = reason
            webhooks.enfileirar(conn, tipo, dados)
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        audit_logger.warning("Webhook %s nao foi enfileirado: %r", tipo, e)


def _avisar_saque_de_token(signature: str, recipient: str, mint: str, bruto: int):
    """withdrawal.settled de um saque de token, vindo do relayer.

    O relayer so conhece a carteira Solana; o resto (de quem e a conta, de qual
    torneira, e qual token) sai do banco. Nunca levanta.
    """
    alvo = webhooks.torneira()
    if not alvo or not webhooks.configurado():
        return
    try:
        conn = get_db_connection()
        try:
            linha = conn.execute(
                "SELECT user_address FROM solana_links WHERE solana_address = ? "
                "ORDER BY linked_at LIMIT 1", (recipient,)).fetchone()
            if not linha:
                return
            conta = linha["user_address"]
            if _torneira_do_usuario(conn, conta) != alvo:
                return  # usuario de outra torneira: nao e evento dela
            t = conn.execute("SELECT symbol, decimals FROM token_registry WHERE mint = ?",
                             (mint,)).fetchone() if mint else None
            casas = t["decimals"] if t else 0
            webhooks.enfileirar(conn, "withdrawal.settled", {
                "solana_address": recipient,
                "account": conta,
                # unidades legiveis, nao a menor unidade: o outro lado le 10.0
                "amount": bruto / (10 ** casas) if casas else float(bruto),
                "token": (t["symbol"] if t else None) or "TOKEN",
                "tx_hash": signature,
                "faucet_wallet": alvo,
            })
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        audit_logger.warning("Webhook withdrawal.settled (token) nao enfileirado: %r", e)


async def _conferir_reserva_da_parceira():
    """Avisa quando a torneira parceira deixa, ou volta, a cobrir o que deve.

    So na MUDANCA de estado: mandar a cada verificacao faria a parceira pausar
    e despausar o credito dela o dia inteiro.

    A condicao e `caucao + saldo livre < divida`, que e exatamente a conta que
    o saque faz para decidir se consegue pagar -- primeiro a caucao, depois o
    saldo livre. O pedido falava em "liquidez nao cobre o que deve" e mandava
    junto um coverage que no painel e caucao/divida; sao duas contas diferentes,
    e o exemplo do pedido nao fechava com nenhuma das duas. Os tres numeros vao
    no evento, mais a caucao, para o outro lado poder conferir qual usou.
    """
    alvo = webhooks.torneira()
    if not alvo or not webhooks.configurado():
        return
    conn = get_db_connection()
    try:
        devido = faucet_owed(conn, alvo)
        caucao = faucet_escrow(conn, alvo)
        saldo = await get_user_balance(alvo)
        livre = saldo["total_claim"]
        cobertura = settlement.reserve_coverage(caucao, devido)

        # Sem divida nao ha descoberto. Cobertura None nao e falha.
        novo = "ok" if devido <= 0 or (caucao + livre) >= devido else "low"
        linha = conn.execute("SELECT state FROM faucet_reserve_state WHERE faucet_wallet = ?",
                             (alvo,)).fetchone()
        # Comeca em "ok": assim o primeiro aviso de uma instalacao nova so sai
        # se houver mesmo descoberto, e nao um reserve_ok do nada.
        antigo = linha["state"] if linha else "ok"
        if novo == antigo:
            return

        conn.execute(
            "INSERT INTO faucet_reserve_state (faucet_wallet, state, changed_at) "
            "VALUES (?, ?, ?) ON CONFLICT(faucet_wallet) DO UPDATE SET "
            "state = excluded.state, changed_at = excluded.changed_at",
            (alvo, novo, int(_time.time())))
        webhooks.enfileirar(
            conn,
            "faucet.reserve_low" if novo == "low" else "faucet.reserve_ok",
            {"faucet_wallet": alvo, "liquidity": livre, "escrow": round(caucao, 4),
             "owed": round(devido, 4), "coverage": cobertura})
        conn.commit()
    finally:
        conn.close()


def faucet_escrow(conn, faucet_wallet: str) -> float:
    """Quanto desta torneira esta parado na tesouraria."""
    try:
        row = conn.execute(
            "SELECT amount FROM faucet_reserves WHERE faucet_wallet = ?",
            (faucet_wallet,)).fetchone()
    except sqlite3.OperationalError:
        return 0.0
    return float(row["amount"]) if row else 0.0


@app.post("/api/faucethub/reserve")
async def declare_reserve(req: ReserveRequest, x_session_token: Optional[str] = Header(None)):
    """Moves $CLAIM out of the faucet's balance and into the treasury, where it
    answers for what that faucet owes its users.

    This used to be a sentence. The owner declared a number, the board printed
    the real balance beside it, and nothing stopped the owner spending that
    balance the next day -- so a faucet showing 100% coverage and a faucet
    showing nothing were the same faucet with different typing.

    Moving the money is the isolation. There is no second ledger of "locked"
    that could drift from the balance: the transfer to the treasury leaves the
    faucet's wallet by the same arithmetic get_user_balance already does, so
    what remains in the wallet is, by construction, what the faucet may still
    spend.

    Three rules hold it together. You cannot escrow what you do not have. You
    cannot release below what you owe. And the withdrawal draws on the escrow
    before it touches the faucet's free balance, so the guarantee is spent on
    the people it was posted for.
    """
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    amount = float(req.amount)
    if amount < 0 or amount != amount or amount in (float("inf"), float("-inf")):
        raise HTTPException(status_code=400, detail="Reserve must be zero or more")

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT 1 FROM faucet_registry WHERE wallet_address = ?", (wallet_lower,))
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="No faucet registered to this wallet")

    require_action_signature(
        wallet_lower,
        settlement.reserve_declare_message(wallet_lower, amount, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    escrowed = faucet_escrow(conn, wallet_lower)
    delta = round(amount - escrowed, 8)
    now = int(datetime.now().timestamp())

    if delta > 0:
        # Travar mais. O saldo livre ja esta liquido do que foi travado antes,
        # porque aquilo saiu da carteira numa transferencia de verdade.
        livre = (await get_user_balance(wallet_lower))["total_claim"]
        if livre + 1e-9 < delta:
            conn.close()
            raise HTTPException(
                status_code=400,
                detail=(f"Not enough free balance to lock. Free: {round(livre, 4)}, "
                        f"needed to reach this reserve: {round(delta, 4)}"),
            )
        c.execute(
            """INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'RESERVE_LOCK')""",
            ("0x" + keccak256(f"RESERVE_LOCK:{now}:{wallet_lower}:{delta}".encode()).hex(),
             0, wallet_lower, TREASURY_ADDRESS, delta, 0.0, now),
        )
    elif delta < 0:
        # Destravar. O limite nao e o que a torneira quer, e o que ela deve:
        # liberar caucao abaixo da divida transforma um saque garantido num
        # saque que depende da boa vontade de quem ja tirou o dinheiro.
        devido = faucet_owed(conn, wallet_lower)
        if amount + 1e-9 < devido:
            conn.close()
            raise HTTPException(
                status_code=400,
                detail=(f"Cannot release below what this faucet owes its users. "
                        f"Owed: {round(devido, 4)}, requested reserve: {round(amount, 4)}"),
            )
        c.execute(
            """INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'RESERVE_RELEASE')""",
            ("0x" + keccak256(f"RESERVE_RELEASE:{now}:{wallet_lower}:{-delta}".encode()).hex(),
             0, TREASURY_ADDRESS, wallet_lower, -delta, 0.0, now),
        )

    c.execute(
        """INSERT INTO faucet_reserves (faucet_wallet, amount, declared_at, signature)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(faucet_wallet) DO UPDATE SET
               amount = excluded.amount,
               declared_at = excluded.declared_at,
               signature = excluded.signature""",
        (wallet_lower, amount, now, req.signature),
    )
    conn.commit()
    devido = faucet_owed(conn, wallet_lower)
    conn.close()

    balance = (await get_user_balance(wallet_lower))["total_claim"]
    return {
        "wallet_address": wallet_lower,
        "reserve": amount,
        "locked": amount,
        "moved": delta,
        "balance": balance,
        "owed": devido,
        "coverage": settlement.reserve_coverage(amount, devido),
    }


@app.post("/api/faucethub/faucetpay/link")
async def link_faucetpay(req: FaucetPayLinkRequest, x_session_token: Optional[str] = Header(None)):
    """Names the FaucetPay account behind a faucet, and opens the proof.

    check-address only confirms the address belongs to some account, so what
    gets written here is a claim. The response carries the amount that turns it
    into a fact: send exactly that, from that account, and it counts.
    """
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    fp_address = (req.faucetpay_address or "").strip()
    if not fp_address:
        raise HTTPException(status_code=400, detail="A FaucetPay payout address is required")

    require_action_signature(
        wallet_lower,
        settlement.faucetpay_link_message(wallet_lower, fp_address, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    try:
        user_hash = faucetpay.check_address(fp_address)
    except faucetpay.FaucetPayUnavailable as exc:
        # Nao gravar nada. Um link escrito porque a rede caiu e pior do que
        # nenhum link, porque tem a mesma aparencia de um verificado.
        raise HTTPException(status_code=503, detail=f"FaucetPay could not be reached: {exc}")
    if not user_hash:
        raise HTTPException(
            status_code=400,
            detail="FaucetPay does not know that address. Check it and try again.",
        )

    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT id FROM faucet_api_keys WHERE faucet_wallet = ? AND is_active = 1",
        (wallet_lower,),
    )
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="No active faucet for this wallet")

    # Um valor que nenhum outro desafio aberto esteja esperando, senao um
    # pagamento so satisfaz varios de uma vez.
    c.execute(
        "SELECT faucetpay_proof_amount FROM faucet_api_keys "
        "WHERE faucetpay_proof_amount IS NOT NULL AND faucetpay_proved_at IS NULL "
        "AND faucetpay_linked_at > ?",
        (int(datetime.now().timestamp()) - faucetpay.PROOF_WINDOW_SECONDS,),
    )
    taken = {row["faucetpay_proof_amount"] for row in c.fetchall()}
    amount = faucetpay.open_challenge(taken)
    now_ts = int(datetime.now().timestamp())

    c.execute(
        "UPDATE faucet_api_keys SET faucetpay_address = ?, faucetpay_user_hash = ?, "
        "faucetpay_linked_at = ?, faucetpay_proof_amount = ?, faucetpay_proved_at = NULL "
        "WHERE faucet_wallet = ? AND is_active = 1",
        (fp_address, user_hash, now_ts, amount, wallet_lower),
    )
    conn.commit()
    conn.close()

    return {
        "status": "named",
        "faucetpay_user_hash": user_hash,
        "proved": False,
        "proof": {
            "amount": amount,
            "currency": faucetpay.IDENTITY_CURRENCY,
            "expires_at": now_ts + faucetpay.PROOF_WINDOW_SECONDS,
            "instructions": (
                f"Send exactly {amount} satoshi of {faucetpay.IDENTITY_CURRENCY} from "
                "this FaucetPay account to FaucetChain. The exact amount is what "
                "identifies you, so do not round it."
            ),
        },
    }


class FaucetPayProveRequest(BaseModel):
    wallet_address: str
    payments: list = []


@app.post("/api/faucethub/faucetpay/prove")
async def prove_faucetpay(req: FaucetPayProveRequest, x_operator_token: Optional[str] = Header(None)):
    """Settles a pending link against payments that actually arrived.

    The operator passes the observed payments, because FaucetPay takes incoming
    money through merchant checkout and that callback is not wired here yet.
    This is the one manual step in phase 1, and it is deliberate: the matching
    below is the same code the callback will call, so wiring it later changes
    who supplies the list and nothing else.

    Each payment is a dict: user_hash, amount (satoshi), timestamp.
    """
    require_operator(x_operator_token)
    try:
        wallet_lower = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT faucetpay_user_hash, faucetpay_proof_amount, faucetpay_linked_at, "
        "faucetpay_proved_at FROM faucet_api_keys "
        "WHERE faucet_wallet = ? AND is_active = 1",
        (wallet_lower,),
    )
    row = c.fetchone()
    if not row or not row["faucetpay_user_hash"]:
        conn.close()
        raise HTTPException(status_code=404, detail="No FaucetPay account named for this faucet")
    if row["faucetpay_proved_at"]:
        conn.close()
        return {"status": "already proved", "proved_at": row["faucetpay_proved_at"]}

    hit = faucetpay.match_proof(
        req.payments,
        row["faucetpay_user_hash"],
        row["faucetpay_proof_amount"],
        row["faucetpay_linked_at"],
    )
    if not hit:
        needed = row["faucetpay_proof_amount"]
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=(
                "No payment matches. It has to come from the named account, for "
                f"exactly {needed} satoshi, inside the window."
            ),
        )

    now_ts = int(datetime.now().timestamp())
    c.execute(
        "UPDATE faucet_api_keys SET faucetpay_proved_at = ? "
        "WHERE faucet_wallet = ? AND is_active = 1",
        (now_ts, wallet_lower),
    )
    conn.commit()
    conn.close()
    return {
        "status": "proved",
        "proved_at": now_ts,
        "faucetpay_user_hash": row["faucetpay_user_hash"],
    }


@app.get("/api/faucethub/faucetpay/devs")
async def faucetpay_devs():
    """One row per proved developer, however many faucets they run.

    This is the question the chain could not answer before: the API keys said
    nothing about how many people stood behind them. A campaign cap per
    developer needs this row, and a cap per faucet is not the same thing.
    """
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT faucetpay_user_hash AS dev, COUNT(*) AS faucets, "
        "GROUP_CONCAT(faucet_wallet) AS wallets, MIN(faucetpay_proved_at) AS proved_since "
        "FROM faucet_api_keys "
        "WHERE is_active = 1 AND faucetpay_proved_at IS NOT NULL "
        "GROUP BY faucetpay_user_hash ORDER BY faucets DESC"
    )
    devs = [
        {
            "dev": r["dev"],
            "faucets": r["faucets"],
            "wallets": (r["wallets"] or "").split(","),
            "proved_since": r["proved_since"],
        }
        for r in c.fetchall()
    ]
    c.execute(
        "SELECT COUNT(*) AS n FROM faucet_api_keys WHERE is_active = 1 "
        "AND faucetpay_user_hash IS NOT NULL AND faucetpay_proved_at IS NULL"
    )
    named_only = c.fetchone()["n"]
    conn.close()
    # Nomeadas mas nao provadas ficam fora da contagem e aparecem a parte:
    # somar as duas seria dizer que valem a mesma coisa.
    return {"developers": devs, "proved": len(devs), "named_not_proved": named_only}


class SettlementRequest(BaseModel):
    user_wallet: str
    amount: ValorFinito

@app.post("/api/faucethub/settle")
async def settle_claim(req: SettlementRequest, x_api_key: Optional[str] = Header(None)):
    """
    Core settlement endpoint. A registered Faucet uses its API key to transfer
    $CLAIM from its institutional wallet to a user's wallet on L1.
    This is the bridge between the off-chain L2 micro-claims and the on-chain L1.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-Api-Key header")
    
    if req.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    
    # Authenticate via API Key
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT faucet_wallet FROM faucet_api_keys
        WHERE api_key_hash = ? AND is_active = 1
    ''', (_hash_token(x_api_key),))
    key_row = c.fetchone()
    
    if not key_row:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    
    faucet_wallet = key_row["faucet_wallet"]
    
    # Validate user wallet
    try:
        user_lower = normalize_address(req.user_wallet)
    except ValueError as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Invalid user wallet: {e}")
    
    # Check faucet has sufficient balance
    balance_info = await get_user_balance(faucet_wallet)
    if balance_info["total_claim"] < req.amount:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"Insufficient reserve. Faucet balance: {balance_info['total_claim']}, requested: {req.amount}"
        )
    
    # Execute L1 settlement transaction
    timestamp = int(datetime.now().timestamp())
    payload_str = f"SETTLE:{timestamp}:{faucet_wallet}:{user_lower}:{req.amount}"
    tx_hash = "0x" + keccak256(payload_str.encode()).hex()
    
    try:
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (tx_hash, 0, faucet_wallet, user_lower, req.amount, 0.0, timestamp))
        
        # Log settlement
        c.execute('''
            INSERT INTO faucet_settlements (faucet_wallet, user_wallet, amount, tx_hash, timestamp, api_key_used)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (faucet_wallet, user_lower, req.amount, tx_hash, timestamp, _hash_token(x_api_key)))
        
        # Update API key stats
        c.execute('''
            UPDATE faucet_api_keys
            SET total_requests = total_requests + 1,
                total_settled = total_settled + ?,
                last_used = ?
            WHERE api_key_hash = ?
        ''', (req.amount, timestamp, _hash_token(x_api_key)))
        
        conn.commit()
    except Exception as e:
        conn.close()
        raise falha_interna(e)
    
    conn.close()
    
    audit_logger.info(f"SETTLEMENT: {faucet_wallet} -> {user_lower} | {req.amount} CLAIM | tx={tx_hash}")
    
    return {
        "status": "success",
        "tx_hash": tx_hash,
        "from": faucet_wallet,
        "to": user_lower,
        "amount": req.amount,
        "timestamp": timestamp
    }

@app.get("/api/faucethub/settlements/{wallet}")
async def get_settlements(wallet: str, limit: int = 50):
    """Get settlement history for a faucet or user wallet."""
    try:
        wallet_lower = normalize_address(wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            SELECT faucet_wallet, user_wallet, amount, tx_hash, timestamp
            FROM faucet_settlements
            WHERE faucet_wallet = ? OR user_wallet = ?
            ORDER BY timestamp DESC LIMIT ?
        ''', (wallet_lower, wallet_lower, limit))
        rows = c.fetchall()
    except sqlite3.OperationalError:
        rows = []
    
    conn.close()
    return [dict(row) for row in rows]

# ===========================
# LEDGER L2 MICRO-CLAIMS
# ===========================

MICROCLAIM_COOLDOWN = 300  # 5 minutes between claims

# Oferta x demanda (11/11/2026). O clique nao tem preco fixo: a torneira gasta
# por dia 1/30 da folga (caucao - divida) e divide isso pelos cliques do
# ultimo dia. Poucos usuarios, clique cheio (ate o teto); muitos, clique
# diluido. Refeita a cada clique, a folga encolhe pela metade a cada ~21 dias
# sem reposicao, mas nunca zera de uma vez, e a torneira nunca promete o que
# a caucao nao cobre.
CLICK_HORIZON_DAYS = 30
CLICK_CAP = 1.0
CLICK_FLOOR = 0.01       # abaixo disto o clique e poeira: 402, reponha caucao
MIN_WITHDRAW_CLICKS = 10  # o saque minimo e 10 cliques ao valor de agora
MIN_WITHDRAW_AMOUNT = MIN_WITHDRAW_CLICKS * CLICK_CAP  # o minimo com clique cheio
# O clique precisa trazer o Claim Proof que o usuario resolveu no navegador.
# Desligavel so para a ordem de deploy: a torneira parceira tem que mandar a
# prova antes de isto valer em producao.
MICROCLAIM_REQUIRE_PROOF = os.getenv("MICROCLAIM_REQUIRE_PROOF", "1") != "0"


def click_quote(conn, faucet_wallet: str, now: int) -> float:
    """Quanto vale um clique nesta torneira agora, em CLAIM."""
    folga = max(0.0, faucet_escrow(conn, faucet_wallet) - faucet_owed(conn, faucet_wallet))
    try:
        cliques = conn.execute(
            "SELECT COUNT(*) FROM microclaims_history "
            "WHERE faucet_wallet = ? AND event_type = 'CLAIM' AND timestamp > ?",
            (faucet_wallet, now - 86400)).fetchone()[0]
    except sqlite3.OperationalError:
        cliques = 0
    # +1: este clique tambem conta, e a primeira hora de uma torneira nova
    # nao divide por zero.
    return min(CLICK_CAP, folga / CLICK_HORIZON_DAYS / (cliques + 1))


def min_withdraw(conn, faucet_wallet: str, now: int) -> float:
    """O saque minimo acompanha o clique: sempre cerca de 10 cliques de trabalho."""
    return MIN_WITHDRAW_CLICKS * min(CLICK_CAP, click_quote(conn, faucet_wallet, now))


def exigir_prova_de_clique(conn, alvo: str, epoch_id, parent_hash, nonce, now: int) -> None:
    """Valida o Claim Proof do clique e impede que a mesma prova pague duas vezes.

    Sem o registro, uma prova valida por ate duas epocas pagaria em toda
    torneira em que o usuario clicasse, e o custo por clique, que e o que
    encarece carteiras falsas, cairia pela metade a cada torneira a mais.
    """
    if not MICROCLAIM_REQUIRE_PROOF:
        return
    c = conn.cursor()
    digest = verify_claim_proof(c, alvo, epoch_id, parent_hash, nonce, now)
    c.execute("CREATE TABLE IF NOT EXISTS microclaim_proofs (hash TEXT PRIMARY KEY, used_at INTEGER)")
    try:
        c.execute("INSERT INTO microclaim_proofs (hash, used_at) VALUES (?, ?)", (digest, now))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="This Proof of Claim was already used. Solve a fresh challenge.")

def faucet_user_address(given: str) -> str:
    """The FaucetChain address for whatever a partner faucet calls its user.

    A faucet may send an 0x address, or the Solana address its user handed it
    to be paid. The second is the useful case: that user signs in here with
    the same wallet and lands in exactly this account, with the rewards
    already in it. Nothing has to be shared between us and the faucet beyond
    a public key.

    Doing the derivation here rather than in their code is deliberate. It is
    a keccak over a decoded base58 key, and a faucet running PHP on shared
    hosting should not have to acquire either to integrate.
    """
    candidate = given.strip()
    if re.fullmatch(r"(0x)?[0-9a-fA-F]{40}", candidate):
        return normalize_address(candidate)
    try:
        settlement.decode_pubkey(candidate)
    except ValueError:
        raise ValueError(
            "user_wallet must be a FaucetChain address or a Solana address"
        )
    # The same resolution the sign-in uses. Deriving here instead would credit
    # an account the wallet cannot reach whenever that wallet was linked
    # elsewhere first -- which is what happened to ledger row 72.
    account, _derived, _links = account_reached_by_wallet(candidate)
    return account


class MicroClaimRequest(BaseModel):
    user_wallet: str
    amount: ValorFinito
    # Uma torneira que da um claim por token precisa dizer o que este clique e.
    # Ausentes os dois, nada muda: o clique paga $CLAIM e toda campanha, que e
    # o que as outras torneiras ja esperam deste endpoint.
    campaigns: Optional[bool] = None    # False: paga $CLAIM e nenhuma campanha
    campaign_id: Optional[int] = None   # paga so esta campanha, e nenhum $CLAIM
    # Claim Proof resolvido no navegador do usuario (GET /api/poc/challenge),
    # sobre o mesmo user_wallet que a torneira envia aqui.
    poc_nonce: Optional[int] = None
    poc_epoch_id: Optional[int] = None
    poc_parent_hash: Optional[str] = None

@app.post("/api/faucethub/microclaim")
async def credit_microclaim(req: MicroClaimRequest, x_api_key: Optional[str] = Header(None)):
    """
    L2 Micro-Claim: A registered Faucet credits virtual $CLAIM to a user's
    off-chain balance. No L1 transaction occurs. Instant and gasless.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-Api-Key header")
    
    # Os dois campos juntos pedem coisas opostas do mesmo clique. Recusar e
    # melhor que escolher um: escolhido em silencio, o parceiro so descobre
    # pelo saldo que nao bate, dias depois.
    if req.campaign_id is not None and req.campaigns is not None:
        raise HTTPException(
            status_code=400,
            detail="Send either 'campaign_id' (pays one campaign, no $CLAIM) or "
                   "'campaigns' (pays $CLAIM, no campaign), not both")

    # Com campaign_id nao ha $CLAIM para creditar, entao amount nao tem efeito
    # e nao e validado. Recusar um clique por um campo que ele nao usa e
    # recusar por engano.
    if req.campaign_id is None and (req.amount <= 0 or req.amount > 100):
        raise HTTPException(status_code=400, detail="Amount must be between 0 and 100")
    
    # Authenticate
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT faucet_wallet FROM faucet_api_keys WHERE api_key_hash = ? AND is_active = 1', (_hash_token(x_api_key),))
    key_row = c.fetchone()
    if not key_row:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    
    faucet_wallet = key_row["faucet_wallet"]

    try:
        user_lower = faucet_user_address(req.user_wallet)
    except ValueError as e:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Invalid user wallet: {e}")

    try:
        # A prova e sobre o endereco que o navegador do usuario conhece: o que
        # a torneira mandou, nao a conta derivada dele aqui.
        alvo = req.user_wallet.strip()
        if re.fullmatch(r"(0x)?[0-9a-fA-F]{40}", alvo):
            alvo = user_lower
        exigir_prova_de_clique(conn, alvo, req.poc_epoch_id, req.poc_parent_hash,
                               req.poc_nonce, int(_time.time()))
        if req.campaign_id is not None:
            result = _claim_one_campaign(conn, faucet_wallet, user_lower, req.campaign_id)
        else:
            result = _credit_microclaim(conn, faucet_wallet, user_lower, req.amount)
            if req.campaigns is False:
                # O clique pagou $CLAIM e so isso. As duas listas vao vazias de
                # proposito: chave ausente e indistinguivel de campanha que nao
                # pagou, e o parceiro le as duas da mesma forma.
                result["campaigns"], result["campaigns_skipped"] = [], []
            else:
                # The same click that mints $CLAIM also draws from every campaign
                # this faucet carries. One action, paid twice: the network's own
                # token for the work, and the partner's token from the budget
                # they committed.
                result["campaigns"], result["campaigns_skipped"] = _campaign_drip(
                    conn, faucet_wallet, user_lower)
        conn.execute('''
            UPDATE faucet_api_keys SET total_requests = total_requests + 1, last_used = ?
            WHERE api_key_hash = ?
        ''', (int(datetime.now().timestamp()), _hash_token(x_api_key)))
        conn.commit()
    finally:
        conn.close()
    # The faucet sent whatever it calls its user; this is where that landed.
    # Saying so lets a partner show it, and turns a wrong address into
    # something visible instead of a reward quietly going somewhere else.
    result["user_address"] = user_lower
    return result


def _claim_one_campaign(conn, faucet_wallet: str, user_lower: str, campaign_id: int) -> dict:
    """Paga uma campanha, e nada mais. Nao credita $CLAIM.

    O relogio so anda quando houve pagamento: campanha sem orcamento devolvendo
    429 na tentativa seguinte puniria a torneira por uma falta do patrocinador,
    e esconderia o motivo real atras de um codigo de espera.
    """
    c = conn.cursor()
    now = int(_time.time())

    c.execute("SELECT 1 FROM campaign_faucets WHERE campaign_id = ? AND faucet_wallet = ?",
              (campaign_id, faucet_wallet.lower()))
    if not c.fetchone():
        raise HTTPException(
            status_code=400,
            detail=f"This faucet is not enrolled in campaign {campaign_id}")

    c.execute("SELECT last_claim_at FROM campaign_claim_cooldown "
              "WHERE campaign_id = ? AND faucet_wallet = ? AND user_wallet = ?",
              (campaign_id, faucet_wallet.lower(), user_lower))
    row = c.fetchone()
    if row and row["last_claim_at"]:
        elapsed = now - row["last_claim_at"]
        if elapsed < MICROCLAIM_COOLDOWN:
            raise HTTPException(
                status_code=429,
                detail=f"Cooldown active for campaign {campaign_id}. "
                       f"Wait {MICROCLAIM_COOLDOWN - elapsed}s before next claim.")

    # O carimbo fica no _campaign_drip, junto do pagamento: campanha que nao
    # pagou nao adianta o relogio, entao orcamento vazio devolve o motivo real
    # na tentativa seguinte em vez de um 429 que culparia a torneira por uma
    # falta do patrocinador.
    credited, skipped = _campaign_drip(conn, faucet_wallet, user_lower, now=now,
                                       only_campaign=campaign_id)

    c.execute("SELECT virtual_balance FROM microclaims_ledger "
              "WHERE faucet_wallet = ? AND user_wallet = ?", (faucet_wallet, user_lower))
    saldo = c.fetchone()

    return {
        "status": "success",
        "faucet": faucet_wallet,
        "user": user_lower,
        # Este clique nao paga $CLAIM, de proposito. O saldo vai junto porque o
        # parceiro le o mesmo campo nos dois tipos de claim.
        "credited": 0.0,
        "virtual_balance": saldo["virtual_balance"] if saldo else 0.0,
        "campaigns": credited,
        "campaigns_skipped": skipped,
        "next_claim_in": MICROCLAIM_COOLDOWN,
    }


@app.get("/api/faucethub/my-campaigns")
async def my_campaigns(x_api_key: Optional[str] = Header(None)):
    """As campanhas em que a torneira dona da chave esta inscrita.

    Existe para a torneira montar a tela dela antes de cobrar: que tokens
    carrega, quanto um clique pagaria agora e, quando nao pagaria, por que.
    Sem isto o parceiro so descobre que uma campanha secou no claim que
    falhou, depois de ja ter prometido o token ao usuario dele.

    A estimativa sai da mesma funcao que credita de verdade, com write=False.
    Uma segunda conta aqui divergiria da primeira com o tempo, e quem leria a
    divergencia e o usuario do parceiro.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-Api-Key header")

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT faucet_wallet FROM faucet_api_keys WHERE api_key_hash = ? AND is_active = 1",
              (_hash_token(x_api_key),))
    key_row = c.fetchone()
    if not key_row:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    faucet_wallet = key_row["faucet_wallet"]
    now = int(_time.time())

    try:
        c.execute(
            "SELECT f.campaign_id, s.mint, s.name AS campaign_name, "
            "       s.min_withdraw, "
            "       t.name AS token_name, t.symbol, t.decimals "
            "FROM campaign_faucets f "
            "LEFT JOIN settlement_campaigns s ON s.campaign_id = f.campaign_id "
            "LEFT JOIN token_registry t ON t.mint = s.mint "
            "WHERE f.faucet_wallet = ? ORDER BY f.campaign_id",
            (faucet_wallet.lower(),))
        linhas = c.fetchall()

        import solana_settlement as chain
        mainnet = "mainnet" in chain.default_rpc_url()
        saida = []
        for r in linhas:
            pago, recusa = _campaign_quote(c, r["campaign_id"], now, write=False)
            orc = c.execute("SELECT funding FROM campaign_budget WHERE campaign_id = ?",
                            (r["campaign_id"],)).fetchone()
            saida.append({
                "campaign_id": r["campaign_id"],
                "mint": r["mint"],
                # A campanha costuma nascer sem nome proprio; o nome que o
                # usuario reconhece e o do token.
                "name": r["campaign_name"] or r["token_name"],
                "symbol": r["symbol"],
                "decimals": r["decimals"],
                "funding": orc["funding"] if orc else None,
                "per_click_estimate": pago["to_user"] if pago else 0,
                # Passo 4: o mesmo clique em dolar, pelo preco da Jupiter. None na
                # devnet (token de teste nao vale nada) ou quando nao ha preco.
                "per_click_usd": usd_por_clique(r["mint"], pago["to_user"]) if pago and mainnet else None,
                # Na menor unidade, como `per_click_estimate`, para a torneira
                # dividir os dois pela mesma potencia de dez.
                #
                # Faltava aqui, e a falta aparecia so no fim: o usuario via o
                # saldo subir e nao tinha como saber por que nao dava para
                # sacar. Com os dois numeros juntos a tela calcula quantos
                # cliques faltam -- que e a unica forma de a pessoa entender
                # uma campanha de stablecoin, onde a gota e pequena de
                # proposito e o piso existe porque entregar custa rent uma vez
                # por pessoa, qualquer que seja o valor.
                "min_withdraw": r["min_withdraw"] or 0,
                "cooldown_seconds": MICROCLAIM_COOLDOWN,
                # "active", ou o mesmo motivo que o claim devolveria em
                # campaigns_skipped. Sao seis motivos, nao quatro:
                # "rate_rounds_to_zero" e "user_share_rounds_to_zero" tambem
                # param o pagamento, e chamar isso de "active" seria prometer
                # um clique que nao paga.
                "status": "active" if pago else recusa["reason"],
                "detail": None if pago else recusa["detail"],
            })
    finally:
        conn.close()
    return {"campaigns": saida}


def _credit_microclaim(conn, faucet_wallet: str, user_lower: str, amount: float) -> dict:
    """Credita saldo virtual L2 (cooldown por usuário e faucet). Não fecha a conexão."""
    c = conn.cursor()
    now = int(datetime.now().timestamp())

    # Check cooldown per user per faucet
    c.execute('''
        SELECT last_claim_at FROM microclaims_ledger
        WHERE faucet_wallet = ? AND user_wallet = ?
    ''', (faucet_wallet, user_lower))
    ledger_row = c.fetchone()
    
    if ledger_row and ledger_row["last_claim_at"]:
        elapsed = now - ledger_row["last_claim_at"]
        if elapsed < MICROCLAIM_COOLDOWN:
            remaining = MICROCLAIM_COOLDOWN - elapsed
            raise HTTPException(
                status_code=429,
                detail=f"Cooldown active. Wait {remaining}s before next claim."
            )

    # Caucao obrigatoria (06/11) com preco por oferta x demanda (11/11): o
    # clique vale o que a folga da caucao aguenta, e `amount` passa a ser o
    # maximo que a torneira quer pagar. Como o valor e no maximo 1/30 da folga,
    # todo credito fica coberto pela caucao. Saldo livre nao conta.
    # ponytail: ler e gravar nao sao atomicos; dois cliques simultaneos leem a
    # mesma folga. Cada um paga <= 1/30 dela, entao nao descobre a divida.
    cotacao = click_quote(conn, faucet_wallet, now)
    if cotacao < CLICK_FLOOR:
        caucao, devido = faucet_escrow(conn, faucet_wallet), faucet_owed(conn, faucet_wallet)
        raise HTTPException(
            status_code=402,
            detail=(f"This faucet's escrow is too thin to pay a click: escrow {caucao:.4f} CLAIM, "
                    f"owed {devido:.4f}, a click would be worth {cotacao:.6f} "
                    f"(minimum {CLICK_FLOOR}). Add escrow with POST /api/faucethub/reserve."))
    amount = round(min(amount, cotacao), 8)

    # Upsert the ledger entry
    if ledger_row:
        c.execute('''
            UPDATE microclaims_ledger
            SET virtual_balance = virtual_balance + ?,
                total_claimed = total_claimed + ?,
                claim_count = claim_count + 1,
                last_claim_at = ?
            WHERE faucet_wallet = ? AND user_wallet = ?
        ''', (amount, amount, now, faucet_wallet, user_lower))
    else:
        c.execute('''
            INSERT INTO microclaims_ledger
            (faucet_wallet, user_wallet, virtual_balance, total_claimed, claim_count, last_claim_at, created_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
        ''', (faucet_wallet, user_lower, amount, amount, now, now))

    # Log claim event
    c.execute('''
        INSERT INTO microclaims_history (faucet_wallet, user_wallet, amount, event_type, timestamp)
        VALUES (?, ?, ?, 'CLAIM', ?)
    ''', (faucet_wallet, user_lower, amount, now))

    conn.commit()

    # Read updated balance
    c.execute('SELECT virtual_balance, total_claimed, claim_count FROM microclaims_ledger WHERE faucet_wallet = ? AND user_wallet = ?',
              (faucet_wallet, user_lower))
    updated = c.fetchone()

    return {
        "status": "success",
        "faucet": faucet_wallet,
        "user": user_lower,
        "credited": amount,
        "virtual_balance": updated["virtual_balance"],
        "total_claimed": updated["total_claimed"],
        "claim_count": updated["claim_count"],
        "next_claim_in": MICROCLAIM_COOLDOWN
    }


INTERNAL_MICROCLAIM_AMOUNT = 0.5  # $CLAIM por micro-claim da faucet interna (CyberDrip)

class InternalMicroClaimRequest(BaseModel):
    user_wallet: str
    poc_nonce: Optional[int] = None
    poc_epoch_id: Optional[int] = None
    poc_parent_hash: Optional[str] = None

# CyberDrip offline desde 16/12/2026: a FaucetInternal tem uma carteira que nao
# e endereco, entao o que se ganha ali nao se saca. Fecha o que mexe em saldo
# (clique, bonus do minigame, booster); as leituras continuam. True reabre.
CYBERDRIP_OPEN = False

@app.post("/api/faucethub/internal/microclaim")
async def internal_microclaim(req: InternalMicroClaimRequest, request: Request):
    """Micro-claim da faucet interna (CyberDrip) sem API key no navegador.

    A carteira da faucet vem do servidor (INTERNAL_FAUCET_WALLET), o valor é
    fixo e o clique precisa trazer Claim Proof, como no /api/claim.
    """
    if not CYBERDRIP_OPEN:
        raise HTTPException(status_code=503, detail="CyberDrip is offline")
    if not check_rate_limit(request.client.host):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    faucet_wallet = (os.getenv("INTERNAL_FAUCET_WALLET") or "").strip().lower()
    if not faucet_wallet:
        raise HTTPException(status_code=503, detail="Internal faucet not configured")
    try:
        user_lower = normalize_address(req.user_wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid user wallet: {e}")

    now_ts = int(datetime.now().timestamp())
    if not claim_ip_allowed(request.client.host, user_lower, now_ts):
        raise HTTPException(
            status_code=429,
            detail=f"This IP has already claimed for {CLAIM_IP_HOURLY_WALLETS} wallets this hour."
        )

    conn = get_db_connection()
    try:
        verify_claim_proof(conn.cursor(), user_lower, req.poc_epoch_id, req.poc_parent_hash,
                           req.poc_nonce, now_ts)
        result = _credit_microclaim(conn, faucet_wallet, user_lower, INTERNAL_MICROCLAIM_AMOUNT)
        # The internal faucet is a faucet on this network like any other: it has a
        # wallet and a row in faucet_api_keys. A campaign that names it should pay
        # through it. Without this the same click paid differently depending on
        # which door it came through, which is not a rule anyone could explain.
        result["campaigns"], result["campaigns_skipped"] = _campaign_drip(
            conn, faucet_wallet, user_lower)
        conn.commit()
    finally:
        conn.close()

    await record_cyberdrip_claim(CyberDripClaimEvent(wallet=user_lower, amount=INTERNAL_MICROCLAIM_AMOUNT))
    return result

@app.get("/api/faucethub/microclaim/balance/{user_wallet}")
async def get_microclaim_balance(user_wallet: str):
    """
    Returns all virtual balances a user has across all connected Faucets.
    This is the user's "pending withdrawals" view.
    """
    try:
        user_lower = normalize_address(user_wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            SELECT ml.faucet_wallet, ml.virtual_balance, ml.total_claimed,
                   ml.total_withdrawn, ml.claim_count, ml.last_claim_at,
                   fr.name as faucet_name, fr.site_url
            FROM microclaims_ledger ml
            LEFT JOIN faucet_registry fr ON ml.faucet_wallet = fr.wallet_address
            WHERE ml.user_wallet = ? AND ml.virtual_balance > 0
            ORDER BY ml.virtual_balance DESC
        ''', (user_lower,))
        rows = c.fetchall()
    except sqlite3.OperationalError:
        rows = []
    
    result = []
    total_pending = 0.0
    agora = int(_time.time())
    for row in rows:
        balance = row["virtual_balance"]
        total_pending += balance
        minimo = round(min_withdraw(conn, row["faucet_wallet"], agora), 8)
        # O saque normaliza a carteira e recusa o que nao e endereco; sem isto
        # a tela oferecia um botao que so devolvia esse erro.
        try:
            normalize_address(row["faucet_wallet"])
            endereco_valido = True
        except ValueError:
            endereco_valido = False
        result.append({
            "faucet_wallet": row["faucet_wallet"],
            "faucet_name": row["faucet_name"] or "Unknown",
            "virtual_balance": round(balance, 4),
            "total_claimed": round(row["total_claimed"], 4),
            "total_withdrawn": round(row["total_withdrawn"], 4),
            "claim_count": row["claim_count"],
            "can_withdraw": endereco_valido and balance > 0 and balance >= minimo,
            "invalid_faucet_wallet": not endereco_valido,
            # Acompanha o valor do clique desta torneira: ~10 cliques de agora.
            "min_withdraw": minimo,
            # Sem estes tres a tela so sabia dizer "abaixo do minimo", que e um
            # beco: o usuario ficava sabendo que nao pode sacar e nao ficava
            # sabendo o que fazer a respeito.
            "site_url": row["site_url"],
            "missing_to_withdraw": round(max(0.0, minimo - balance), 4),
            "next_claim_at": (row["last_claim_at"] + MICROCLAIM_COOLDOWN)
                             if row["last_claim_at"] else None
        })
    
    conn.close()
    return {
        "user": user_lower,
        "total_pending": round(total_pending, 4),
        "faucets": result
    }

class MicroClaimWithdrawRequest(BaseModel):
    user_wallet: str
    faucet_wallet: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

@app.post("/api/faucethub/microclaim/withdraw")
async def withdraw_microclaim(req: MicroClaimWithdrawRequest, x_session_token: Optional[str] = Header(None)):
    """
    L2 -> L1 Withdrawal: Converts virtual balance into a real on-chain
    settlement transaction. The faucet's institutional wallet sends $CLAIM
    to the user on Layer 1.
    """
    try:
        user_lower = normalize_address(req.user_wallet)
        faucet_lower = normalize_address(req.faucet_wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Só o dono decide quando sacar (antes, qualquer um disparava o saque).
    require_action_signature(
        user_lower,
        settlement.withdraw_message(user_lower, faucet_lower, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    # A torneira nao saca de si mesma, e a razao nao e politica: e aritmetica.
    # O saque grava uma transferencia de `pagador` para `user_lower`, e
    # get_user_balance soma o que entra e subtrai o que sai -- com o mesmo
    # endereco nos dois lados, as duas pontas se cancelam. O saldo virtual era
    # zerado, total_withdrawn crescia, e o saldo em $CLAIM nao se movia: o
    # dinheiro simplesmente deixava de existir, com HTTP 200 em cima.
    #
    # Medido em 4 de outubro, nao deduzido: 12 $CLAIM entraram, 12 sairam do
    # livro virtual, e o saldo ficou nos mesmos 500. test_self_payment.py
    # reproduz.
    #
    # Recusar e o conserto certo, e nao retem nada de ninguem: o que a torneira
    # deve a si mesma ja esta no saldo dela. Nao ha para onde mover.
    if faucet_lower == user_lower:
        conn_tmp = get_db_connection()
        devido = faucet_owed(conn_tmp, faucet_lower)
        conn_tmp.close()
        raise HTTPException(
            status_code=400,
            detail=(
                "A faucet cannot withdraw from itself: the transfer would have the same "
                "address on both sides and would cancel out, consuming the virtual balance "
                "without crediting anything. Whatever this faucet owes itself is already in "
                f"its own balance. (This faucet owes {round(devido, 4)} in total, including "
                "to other users.)"
            ),
        )

    conn = get_db_connection()
    c = conn.cursor()
    
    # Check virtual balance
    c.execute('''
        SELECT virtual_balance FROM microclaims_ledger
        WHERE faucet_wallet = ? AND user_wallet = ?
    ''', (faucet_lower, user_lower))
    row = c.fetchone()
    
    minimo = min_withdraw(conn, faucet_lower, int(_time.time()))
    if not row or row["virtual_balance"] <= 0 or row["virtual_balance"] < minimo:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=f"Minimum withdrawal is {round(minimo, 8)} CLAIM (10 clicks at this faucet's current click value). "
                   f"Current balance: {row['virtual_balance'] if row else 0}"
        )
    
    withdraw_amount = row["virtual_balance"]
    
    # De onde sai o dinheiro. A caucao primeiro: foi posta exatamente para
    # isto, e paga-la da carteira da torneira deixaria a garantia intacta
    # enquanto o saldo livre e que some -- o contrario do que ela promete.
    #
    # Sem caucao que cubra, cai no saldo livre, que e como todo saque
    # funcionou ate a caucao existir. Nao divide entre as duas fontes: uma
    # transferencia por saque mantem o extrato legivel, e a torneira que
    # quiser garantir o saque inteiro que caucione o suficiente.
    escrowed = faucet_escrow(conn, faucet_lower)
    if escrowed + 1e-9 >= withdraw_amount:
        pagador = TREASURY_ADDRESS
        nova_caucao = round(escrowed - withdraw_amount, 8)
    else:
        pagador = faucet_lower
        nova_caucao = None
        balance_info = await get_user_balance(faucet_lower)
        if balance_info["total_claim"] < withdraw_amount:
            conn.close()
            # A recusa que a parceira precisa saber: o usuario dela pediu e nao
            # recebeu, e a causa e desta ponta. As outras recusas deste endpoint
            # (abaixo do minimo, assinatura invalida) nao sao enviadas de
            # proposito -- a tela dela ja as impede, e virariam ruido que
            # esconde esta.
            _avisar_saque("withdrawal.failed", faucet_lower, user_lower,
                          withdraw_amount, "CLAIM", "",
                          reason="Faucet reserve insufficient")
            raise HTTPException(
                status_code=400,
                detail=(f"Faucet cannot cover this withdrawal. Escrowed: {round(escrowed, 4)}, "
                        f"free balance: {balance_info['total_claim']}, needed: {withdraw_amount}")
            )
    
    # Execute L1 settlement
    timestamp = int(datetime.now().timestamp())
    payload_str = f"L2WITHDRAW:{timestamp}:{pagador}:{user_lower}:{withdraw_amount}"
    tx_hash = "0x" + keccak256(payload_str.encode()).hex()
    
    try:
        # L1 transaction
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (tx_hash, 0, pagador, user_lower, withdraw_amount, 0.0, timestamp))

        # A caucao gasta encolhe. Sem isto a tesouraria pagaria e a torneira
        # seguiria mostrando a garantia inteira, que e a mesma mentira que a
        # declaracao sem trava era.
        if nova_caucao is not None:
            c.execute("UPDATE faucet_reserves SET amount = ? WHERE faucet_wallet = ?",
                      (nova_caucao, faucet_lower))
        
        # Settlement log
        c.execute('''
            INSERT INTO faucet_settlements (faucet_wallet, user_wallet, amount, tx_hash, timestamp, api_key_used)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (faucet_lower, user_lower, withdraw_amount, tx_hash, timestamp, 'L2_WITHDRAW'))
        
        # Zero out virtual balance, update totals
        c.execute('''
            UPDATE microclaims_ledger
            SET virtual_balance = 0.0,
                total_withdrawn = total_withdrawn + ?
            WHERE faucet_wallet = ? AND user_wallet = ?
        ''', (withdraw_amount, faucet_lower, user_lower))
        
        # History log
        c.execute('''
            INSERT INTO microclaims_history (faucet_wallet, user_wallet, amount, event_type, tx_hash, timestamp)
            VALUES (?, ?, ?, 'WITHDRAW', ?, ?)
        ''', (faucet_lower, user_lower, withdraw_amount, tx_hash, timestamp))
        
        conn.commit()
    except Exception as e:
        conn.close()
        _avisar_saque("withdrawal.failed", faucet_lower, user_lower,
                      withdraw_amount, "CLAIM", "", reason="Settlement error")
        raise falha_interna(e)
    
    conn.close()
    
    # Depois do commit e depois do close, como manda o pedido: enfileirar e
    # um INSERT proprio e nunca entra na transacao do saque.
    _avisar_saque("withdrawal.settled", faucet_lower, user_lower,
                  withdraw_amount, "CLAIM", tx_hash)

    audit_logger.info(f"L2_WITHDRAW: {faucet_lower} -> {user_lower} | {withdraw_amount} CLAIM | tx={tx_hash}")
    
    return {
        "status": "success",
        "tx_hash": tx_hash,
        "from": pagador,
        "faucet": faucet_lower,
        "paid_from": "escrow" if pagador == TREASURY_ADDRESS else "faucet balance",
        "to": user_lower,
        "amount": withdraw_amount,
        "timestamp": timestamp,
        "layer": "L1"
    }


class MicroClaimDepositRequest(BaseModel):
    user_wallet: str
    faucet_wallet: str
    amount: ValorFinito
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


@app.post("/api/faucethub/microclaim/deposit")
async def deposit_microclaim(req: MicroClaimDepositRequest, x_session_token: Optional[str] = Header(None)):
    """O saque ao contrario: $CLAIM da conta do usuario para o saldo dele numa torneira.

    O dinheiro nao sai da FaucetChain. Vai da conta para a tesouraria, como na
    caucao, e caucao e divida da torneira sobem o mesmo valor: a cobertura nao
    piora e a folga, que da o preco do clique, nao muda. A torneira gasta pelo
    /spend, que exige a assinatura do usuario, entao nao pode tomar o deposito.
    """
    try:
        user_lower = normalize_address(req.user_wallet)
        faucet_lower = normalize_address(req.faucet_wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    amount = round(float(req.amount), 8)
    if amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be a positive number")
    if faucet_lower == user_lower:
        raise HTTPException(status_code=400, detail="A faucet cannot deposit into itself")

    require_action_signature(
        user_lower,
        settlement.deposit_message(user_lower, faucet_lower, amount, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    conn = get_db_connection()
    c = conn.cursor()
    try:
        # A linha (torneira, usuario) so existe se a torneira ja creditou esta
        # conta, e isso prova que ela conhece a identidade. Sem a trava, quem
        # minerou numa conta 0x nunca ligada a Solana depositaria numa linha que
        # a torneira nunca consulta, e o dinheiro sumiria para os dois lados.
        c.execute("SELECT 1 FROM microclaims_ledger WHERE faucet_wallet = ? AND user_wallet = ?",
                  (faucet_lower, user_lower))
        if not c.fetchone():
            raise HTTPException(
                status_code=400,
                detail="This faucet does not know this account yet. Claim there once with "
                       "this wallet, or link your Solana wallet on the payouts screen, then deposit.")

        # Trava a escrita antes de ler o saldo: dois depositos ao mesmo tempo
        # leriam o mesmo saldo livre e gastariam duas vezes.
        conn.execute("BEGIN IMMEDIATE")
        livre = (await get_user_balance(user_lower))["total_claim"]
        if livre + 1e-9 < amount:
            raise HTTPException(
                status_code=400,
                detail=f"Not enough free balance. Free: {round(livre, 4)}, deposit: {amount}")

        agora = int(_time.time())
        tx_hash = "0x" + keccak256(f"FAUCET_DEPOSIT:{agora}:{user_lower}:{faucet_lower}:{amount}".encode()).hex()
        c.execute("INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
                  "gas_price, timestamp, tx_type) VALUES (?, 0, ?, ?, ?, 0.0, ?, 'FAUCET_DEPOSIT')",
                  (tx_hash, user_lower, TREASURY_ADDRESS, amount, agora))
        c.execute("INSERT INTO faucet_reserves (faucet_wallet, amount, declared_at) VALUES (?, ?, ?) "
                  "ON CONFLICT(faucet_wallet) DO UPDATE SET amount = amount + excluded.amount",
                  (faucet_lower, amount, agora))
        c.execute("UPDATE microclaims_ledger SET virtual_balance = virtual_balance + ? "
                  "WHERE faucet_wallet = ? AND user_wallet = ?", (amount, faucet_lower, user_lower))
        c.execute("INSERT INTO microclaims_history (faucet_wallet, user_wallet, amount, event_type, "
                  "tx_hash, timestamp) VALUES (?, ?, ?, 'DEPOSIT', ?, ?)",
                  (faucet_lower, user_lower, amount, tx_hash, agora))
        saldo = c.execute("SELECT virtual_balance FROM microclaims_ledger WHERE faucet_wallet = ? "
                          "AND user_wallet = ?", (faucet_lower, user_lower)).fetchone()[0]
        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    finally:
        conn.close()

    _avisar_saque("deposit.settled", faucet_lower, user_lower, amount, "CLAIM", tx_hash)
    audit_logger.info("L2_DEPOSIT: %s -> %s | %s CLAIM | tx=%s", user_lower, faucet_lower, amount, tx_hash)
    return {"status": "deposited", "tx_hash": tx_hash, "amount": amount,
            "faucet_wallet": faucet_lower, "balance": round(saldo, 8)}

@app.get("/api/faucethub/microclaim/history/{user_wallet}")
async def get_microclaim_history(user_wallet: str, limit: int = 50):
    """Get micro-claim history (claims + withdrawals) for a user."""
    try:
        user_lower = normalize_address(user_wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            SELECT mh.faucet_wallet, mh.user_wallet, mh.amount, mh.event_type,
                   mh.tx_hash, mh.timestamp, fr.name as faucet_name
            FROM microclaims_history mh
            LEFT JOIN faucet_registry fr ON mh.faucet_wallet = fr.wallet_address
            WHERE mh.user_wallet = ?
            ORDER BY mh.timestamp DESC LIMIT ?
        ''', (user_lower, limit))
        rows = c.fetchall()
    except sqlite3.OperationalError:
        rows = []
    
    conn.close()
    return [dict(row) for row in rows]

@app.get("/api/faucethub/microclaim/stats")
async def get_microclaim_stats():
    """Global L2 micro-claims statistics for the FaucetHub dashboard."""
    conn = get_db_connection()
    c = conn.cursor()
    
    stats = {
        "total_users": 0,
        "total_virtual_balance": 0.0,
        "total_claimed_all_time": 0.0,
        "total_withdrawn_all_time": 0.0,
        "total_claims_count": 0
    }
    
    try:
        c.execute('SELECT COUNT(DISTINCT user_wallet) FROM microclaims_ledger')
        stats["total_users"] = c.fetchone()[0]
        
        c.execute('SELECT COALESCE(SUM(virtual_balance),0), COALESCE(SUM(total_claimed),0), COALESCE(SUM(total_withdrawn),0), COALESCE(SUM(claim_count),0) FROM microclaims_ledger')
        row = c.fetchone()
        stats["total_virtual_balance"] = round(row[0], 4)
        stats["total_claimed_all_time"] = round(row[1], 4)
        stats["total_withdrawn_all_time"] = round(row[2], 4)
        stats["total_claims_count"] = row[3]
    except sqlite3.OperationalError:
        pass
    
    conn.close()
    return stats


@app.get("/api/faucethub/microclaim/leaderboard")
async def get_microclaim_leaderboard(limit: int = 10):
    """Get L2 leaderboard (top claiming wallets) with their favorite faucets."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            SELECT ml.user_wallet, ml.faucet_wallet, ml.total_claimed, ml.claim_count, fr.name as faucet_name
            FROM microclaims_ledger ml
            LEFT JOIN faucet_registry fr ON ml.faucet_wallet = fr.wallet_address
            ORDER BY ml.total_claimed DESC LIMIT ?
        ''', (limit,))
        rows = c.fetchall()
    except Exception as e:
        print(f"Leaderboard query failed: {e}")
        rows = []
    conn.close()
    return [dict(row) for row in rows]


@app.get("/api/faucethub/microclaim/activity-links")
async def get_microclaim_activity_links(limit: int = 20):
    """Get recent micro-claim activities showing user wallet, amount, and faucet source."""
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            SELECT mh.faucet_wallet, mh.user_wallet, mh.amount, mh.event_type, mh.timestamp, fr.name as faucet_name
            FROM microclaims_history mh
            LEFT JOIN faucet_registry fr ON mh.faucet_wallet = fr.wallet_address
            ORDER BY mh.timestamp DESC LIMIT ?
        ''', (limit,))
        rows = c.fetchall()
    except Exception as e:
        print(f"Activity query failed: {e}")
        rows = []
    conn.close()
    return [dict(row) for row in rows]


# [REMOVED] Duplicate /api/network-metrics endpoint — kept the version at line ~710 with mining/staking data


@app.get("/api/epoch/{epoch_id}/root")
async def get_epoch_root(epoch_id: int, epoch_size: int = 128):
    """
    Retorna o Merkle root do epoch (range de blocos) baseado nos hashes dos blocos.
    leafHash = keccak(bytes32(blockHash))
    parent = keccak(left||right)
    """
    try:
        if epoch_size <= 0 or epoch_size > 4096:
            raise HTTPException(status_code=400, detail="Invalid epoch_size")

        start_height = epoch_id * epoch_size
        end_height = start_height + epoch_size - 1

        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT height, hash FROM blocks WHERE height BETWEEN ? AND ? ORDER BY height ASC", (start_height, end_height))
        rows = c.fetchall()

        if not rows:
            conn.close()
            raise HTTPException(status_code=404, detail="Epoch not found (no blocks indexed)")

        block_hashes = [row["hash"] for row in rows]
        root_hex, _, _ = compute_merkle_root_and_proof(block_hashes, 0)

        leaf_count = len(block_hashes)
        updated_at = int(datetime.now().timestamp())
        # Nada de gravar em epoch_roots aqui: um INSERT OR REPLACE a partir de
        # um GET publico trocava a linha inteira e apagava a assinatura do notario.
        conn.close()

        return {
            "epochId": epoch_id,
            "epochSize": epoch_size,
            "startHeight": start_height,
            "endHeight": start_height + leaf_count - 1,
            "leafCount": leaf_count,
            "root": root_hex,
            "updatedAt": updated_at
        }
    except HTTPException:
        raise
    except Exception as e:
        raise falha_interna(e)


@app.get("/api/blocks/{height}/merkle-proof")
async def get_block_merkle_proof(height: int, epoch_size: int = 128):
    """
    Retorna prova de inclusão Merkle para um bloco (leaf = blockHash) no epoch.
    O Explorer pode recomputar a raiz e comparar com a raiz ancorada on-chain (HubRegistryRoots).
    """
    try:
        if epoch_size <= 0 or epoch_size > 4096:
            raise HTTPException(status_code=400, detail="Invalid epoch_size")

        epoch_id = height // epoch_size
        start_height = epoch_id * epoch_size
        end_height = start_height + epoch_size - 1

        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT height, hash FROM blocks WHERE height BETWEEN ? AND ? ORDER BY height ASC", (start_height, end_height))
        rows = c.fetchall()
        if not rows:
            conn.close()
            raise HTTPException(status_code=404, detail="Epoch not found (no blocks indexed)")

        block_hashes = [row["hash"] for row in rows]
        # locate index by height
        index = None
        for i, row in enumerate(rows):
            if int(row["height"]) == height:
                index = i
                break
        if index is None:
            conn.close()
            raise HTTPException(status_code=404, detail="Block not found in indexed epoch")

        root_hex, siblings_hex, leaf_hash_hex = compute_merkle_root_and_proof(block_hashes, index)
        conn.close()

        return {
            "height": height,
            "blockHash": block_hashes[index],
            "epochId": epoch_id,
            "epochSize": epoch_size,
            "startHeight": start_height,
            "endHeight": start_height + len(block_hashes) - 1,
            "index": index,
            "leafHash": leaf_hash_hex,
            "root": root_hex,
            "siblings": siblings_hex
        }
    except HTTPException:
        raise
    except Exception as e:
        raise falha_interna(e)
@app.get("/api/user/{address}/balance")
async def get_user_balance(address: str):
    """Retorna o saldo agregado de $CLAIM para um usuário (merit faucet + mining rewards)."""
    conn = get_db_connection()
    c = conn.cursor()
    addr_lower = address.strip().lower()

    # Merit Faucet Claims
    claims_total = 0.0
    try:
        c.execute("SELECT SUM(amount) FROM user_claims WHERE user_address = ?", (addr_lower,))
        res_claims = c.fetchone()[0]
        claims_total = res_claims if res_claims else 0.0
    except sqlite3.OperationalError:
        pass

    # Mining Rewards
    mining_total = 0.0
    try:
        c.execute("SELECT SUM(reward_amount) FROM mining_rewards WHERE wallet_address = ?", (addr_lower,))
        res_mining = c.fetchone()[0]
        mining_total = res_mining if res_mining else 0.0
    except sqlite3.OperationalError:
        pass

    # Staking Yields
    # The yield_paid is already included in incoming_total when unstaking.
    yields_total = 0.0
    try:
        pass
    except sqlite3.OperationalError:
        pass

    # Incoming transfers
    # NOTA (fix B1 — dupla contagem): as txs com tx_type CLAIM/MINING_FEE/UPTIME/STAKE_YIELD são
    # apenas ESPELHOS on-chain dos mints já contabilizados em user_claims e
    # mining_rewards pelo /api/mining/explore. Excluí-las aqui evita contar
    # o mesmo valor duas vezes. Transfers, settlements, microclaims e staking
    # existem somente em 'transactions' e continuam contados normalmente.
    incoming_total = 0.0
    try:
        c.execute('''
            SELECT SUM(value) FROM transactions
            WHERE to_address = ?
              AND (tx_type IS NULL OR tx_type NOT IN ('CLAIM','MINING_FEE','UPTIME','STAKE_YIELD'))
        ''', (addr_lower,))
        res_in = c.fetchone()[0]
        incoming_total = res_in if res_in else 0.0
    except sqlite3.OperationalError:
        pass

    # Outgoing transfers (mesma exclusão dos espelhos de mint, por simetria)
    outgoing_total = 0.0
    try:
        c.execute('''
            SELECT SUM(value) FROM transactions
            WHERE from_address = ?
              AND (tx_type IS NULL OR tx_type NOT IN ('CLAIM','MINING_FEE','UPTIME','STAKE_YIELD'))
        ''', (addr_lower,))
        res_out = c.fetchone()[0]
        outgoing_total = res_out if res_out else 0.0
    except sqlite3.OperationalError:
        pass

    # Note: yields_total is kept at 0 because it's included in incoming_total
    total_claim = claims_total + mining_total + incoming_total - outgoing_total

    # O que foi reivindicado e ainda nao entrou em bloco. Sem isto o painel
    # mostra 0,00 a quem acabou de resolver a prova de trabalho, e a pessoa le
    # "nao registrou" -- que e o que a tela diz, e nao o que aconteceu.
    pending_amount, pending_count = 0.0, 0
    try:
        row = c.execute(
            "SELECT COALESCE(SUM(amount), 0), COUNT(*) FROM pending_claims "
            "WHERE user_address = ? AND status = 'pending'",
            (addr_lower,)).fetchone()
        pending_amount, pending_count = float(row[0] or 0), int(row[1] or 0)
    except sqlite3.OperationalError:
        pass

    # E quem poderia selar. Zero nos e a diferenca entre "espere um pouco" e
    # "isto nao vai sair sozinho": o primeiro e paciencia, o segundo e uma
    # maquina que precisa ser ligada.
    sealers = 0
    try:
        sealers = c.execute(
            "SELECT COUNT(DISTINCT wallet_address) FROM active_miners "
            "WHERE is_online = 1 AND last_heartbeat >= ?",
            (int(_time.time()) - MINING_CONFIG["heartbeat_timeout"],)).fetchone()[0] or 0
    except (sqlite3.OperationalError, KeyError, NameError):
        pass

    conn.close()
    return {
        "address": addr_lower,
        "claims_total": claims_total,
        "mining_total": mining_total,
        "yields_total": yields_total,
        "incoming_total": incoming_total,
        "outgoing_total": outgoing_total,
        "total_claim": round(total_claim, 4),
        "pending_amount": round(pending_amount, 4),
        "pending_count": pending_count,
        "sealers_online": sealers,
    }

class TransferRequest(BaseModel):
    sender: str
    receiver: str
    amount: ValorFinito
    nonce: int
    # Only a wallet can sign. An account whose key nobody holds -- which is
    # every account this product creates -- proves itself with its session.
    signature: Optional[str] = None

def normalize_address(addr: str) -> str:
    """Normalize an Ethereum address: strip whitespace, enforce 0x prefix,
    keep only hex chars after prefix, enforce 42-char length."""
    addr = addr.strip().lower()
    # Remove any whitespace embedded inside the string
    addr = ''.join(addr.split())
    # Ensure 0x prefix
    if not addr.startswith('0x'):
        addr = '0x' + addr
    # Keep only hex characters after 0x
    import re
    hex_part = re.sub(r'[^0-9a-f]', '', addr[2:])
    # Ethereum addresses are 40 hex chars (42 with 0x)
    if len(hex_part) != 40:
        raise ValueError(f"Invalid Ethereum address length after normalization: 0x{hex_part} ({len(hex_part)} hex chars, expected 40)")
    return '0x' + hex_part



@app.get("/api/user/{address}/nonce")
async def get_user_nonce(address: str):
    addr_lower = normalize_address(address)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT nonce FROM account_nonces WHERE address = ?", (addr_lower,))
    row = c.fetchone()
    conn.close()
    return {"address": addr_lower, "nonce": row[0] if row else 0}

TREASURY_ADDRESS = "0xfaucetchaintreasury00000000000000000000"

# Where the treasury's share of a partner budget is paid, on Solana. It takes
# the partner's token rather than $CLAIM, because that share is staked, not
# sold — distributing a partner's token should never mean selling it.
#
# Unset, the share still accumulates and simply waits: it is recorded as owed
# from the first drip, so configuring this later pays what was already earned.
SETTLEMENT_TREASURY_SOLANA = os.getenv("SETTLEMENT_TREASURY_SOLANA")
MINER_POOL_ADDRESS = "0xminerrewardpool00000000000000000000000"

# Hard cap (fix B4): MAX_SUPPLY (constante no topo do arquivo) espelha o
# FaucetToken_CLAIM.sol. Nenhum caminho de emissão pode ultrapassá-lo.

def current_claim_reward(c) -> float:
    """Recompensa por claim, definida só pelo servidor.

    Começa em 10 $CLAIM e decai com o número de claims já explorados (mínimo 0,5).
    O valor enviado pelo cliente é ignorado: antes, qualquer amount era aceito,
    inclusive negativo ou do tamanho da quota inteira da hora.
    """
    c.execute("SELECT COUNT(*) FROM user_claims")
    total_claims = c.fetchone()[0]
    return round(max(0.5, 10.0 - math.log1p(total_claims) * 0.8), 2)


def get_total_minted(c) -> float:
    """Total de $CLAIM já emitido (equivalente ao totalSupply() on-chain).

    Mints acontecem em user_claims (claims explorados), mining_rewards
    (exploração + uptime) e staking_rewards (rendimento das posições).

    O staking estava de fora, e a frase que o justificava dizia que ele "apenas
    move supply existente". Não movia: o unstake creditava principal + yield, e
    a metade do yield não existia em lugar nenhum antes. Com ela fora desta
    soma, MAX_SUPPLY não era um teto, era um rótulo.
    """
    c.execute("SELECT COALESCE(SUM(amount), 0) FROM user_claims")
    claims = c.fetchone()[0]
    c.execute("SELECT COALESCE(SUM(reward_amount), 0) FROM mining_rewards")
    mining = c.fetchone()[0]
    try:
        c.execute("SELECT COALESCE(SUM(reward_amount), 0) FROM staking_rewards")
        staking = c.fetchone()[0]
    except sqlite3.OperationalError:
        staking = 0.0  # banco anterior ao pool
    return claims + mining + staking


# ── Epoch horária (fix B5) — espelha o HourlyEpochManager.sol ────────────────
EPOCH_DURATION = 3600           # 1 hora (EPOCH_DURATION do contrato)
TOKENS_PER_HOUR = 2_000.0       # quota global de emissão/hora (TOKENS_PER_HOUR do contrato)


def get_hourly_epoch_state(c, now_ts: int = None):
    """Retorna (epoch_id, tokens_mined, is_depleted) da epoch horária corrente.

    epoch_id = hora unix (timestamp // 3600): determinístico e alinhado ao
    relógio — a troca de hora É o rollover, sem estado extra para manter.
    """
    if now_ts is None:
        now_ts = int(_time.time())
    epoch_id = now_ts // EPOCH_DURATION
    c.execute('''
        CREATE TABLE IF NOT EXISTS hourly_epochs (
            epoch_id INTEGER PRIMARY KEY,
            tokens_mined REAL NOT NULL DEFAULT 0,
            is_depleted INTEGER NOT NULL DEFAULT 0,
            started_at INTEGER
        )
    ''')
    c.execute("SELECT tokens_mined, is_depleted FROM hourly_epochs WHERE epoch_id = ?", (epoch_id,))
    row = c.fetchone()
    if row is None:
        return epoch_id, 0.0, False
    return epoch_id, row[0], bool(row[1])


def record_epoch_mint(c, epoch_id: int, amount: float):
    """Acumula a emissão na epoch corrente e declara o hiato ao esgotar a quota."""
    c.execute('''
        INSERT INTO hourly_epochs (epoch_id, tokens_mined, started_at)
        VALUES (?, ?, ?)
        ON CONFLICT(epoch_id) DO UPDATE SET tokens_mined = tokens_mined + excluded.tokens_mined
    ''', (epoch_id, amount, epoch_id * EPOCH_DURATION))
    c.execute('''
        UPDATE hourly_epochs SET is_depleted = 1
        WHERE epoch_id = ? AND tokens_mined >= ? - 1e-6
    ''', (epoch_id, TOKENS_PER_HOUR))


# ── Assinaturas de ação (fix B6) ─────────────────────────────────────────────
# Claim, stake e unstake movimentam saldo — exigem assinatura ECDSA do dono
# (EIP-191 personal_sign), como o /api/transfer já exigia. Contas demo/custodiais
# (google_/email_) não têm chave: o servidor é o custodiante e a assinatura é
# dispensada apenas para elas.
SIGNATURE_MAX_AGE = 300  # validade (s) de uma assinatura de ação


# --- Sessions for accounts that cannot sign -----------------------------------
# A wallet proves each action with a signature. An account whose key this
# server holds cannot, and until now it proved nothing at all: knowing a
# custodial address was enough to spend from it, and enough to repoint where
# its rewards get paid. A session is what those accounts have instead.
#
# The token is stored hashed. A leak of this table then yields no live session,
# the same reason a password table stores hashes.

SESSION_TTL = 7 * 24 * 60 * 60


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_session(address: str) -> dict:
    """A new session for an account. Returned once; only its hash is kept."""
    token = secrets.token_urlsafe(32)
    now = int(_time.time())
    expires = now + SESSION_TTL
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "INSERT INTO sessions (token_hash, address, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (_hash_token(token), address.strip().lower(), now, expires),
    )
    # Expired rows are of no use to anyone and this is the natural moment.
    c.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    conn.commit()
    conn.close()
    return {"session_token": token, "session_expires_at": expires}


def session_holder(token: Optional[str]) -> Optional[str]:
    """The address this token belongs to, or None."""
    if not token:
        return None
    conn = get_db_connection()
    row = conn.execute(
        "SELECT address, expires_at FROM sessions WHERE token_hash = ?",
        (_hash_token(token.strip()),),
    ).fetchone()
    conn.close()
    if not row or row[1] < int(_time.time()):
        return None
    return row[0]


@app.get("/api/auth/session")
async def whose_session(x_session_token: Optional[str] = Header(None)):
    """De quem e este token, se e que ainda e de alguem.

    Existe porque a aplicacao nao tinha como perguntar. Ela se declarava
    logada por achar tres strings no localStorage, e so descobria o contrario
    quando uma acao falhava -- com uma mensagem escrita para quem le log de
    seguranca, na cara de quem acabou de clicar num botao.

    Devolve o endereco e quando a sessao acaba, ou 401. Nada aqui diz se o
    token existiu um dia: token vencido e token inventado respondem igual,
    porque a diferenca so interessa a quem esta tentando adivinhar.
    """
    if not x_session_token:
        raise HTTPException(status_code=401, detail="No session")
    dono = session_holder(x_session_token)
    if not dono:
        raise HTTPException(status_code=401, detail="Session expired")
    conn = get_db_connection()
    try:
        linha = conn.execute("SELECT expires_at FROM sessions WHERE token_hash = ?",
                             (_hash_token(x_session_token),)).fetchone()
    finally:
        conn.close()
    return {"address": dono, "expires_at": linha["expires_at"] if linha else None}


def _portas_de_entrada(conn, conta: str) -> list:
    """Por onde esta conta consegue entrar, hoje.

    Serve a uma regra so, e a regra e a que importa numa tela de privacidade:
    desligar a ultima porta deixa a pessoa do lado de fora da propria conta,
    para sempre. Melhor recusar e explicar do que obedecer e trancar.
    """
    portas = []
    linha = conn.execute("SELECT password_hash FROM users WHERE wallet_address = ?",
                         (conta,)).fetchone()
    # "!" e o marcador de conta que nunca teve senha: nenhum hash o iguala.
    if linha and linha["password_hash"] and linha["password_hash"] != "!":
        portas.append("password")
    try:
        if conn.execute("SELECT 1 FROM solana_links WHERE user_address = ?",
                        (conta,)).fetchone():
            portas.append("wallet")
    except sqlite3.OperationalError:
        pass
    try:
        for r in conn.execute("SELECT provider FROM social_identities WHERE address = ?",
                              (conta,)):
            portas.append(r["provider"])
    except sqlite3.OperationalError:
        pass
    return portas


@app.get("/api/account/identities")
async def account_identities(x_session_token: Optional[str] = Header(None)):
    """O que esta ligado a esta conta, para a tela de privacidade mostrar.

    So responde sobre a propria conta de quem pergunta. Deixar consultar o
    alheio transformaria isto num diretorio de quem usa Google aqui, que e o
    oposto do que uma tela de privacidade deve construir.
    """
    conta = session_holder(x_session_token)
    if not conta:
        raise HTTPException(status_code=401, detail="Sign in to see your account settings.")

    conn = get_db_connection()
    try:
        portas = _portas_de_entrada(conn, conta)
        google = conn.execute(
            "SELECT verified_at FROM social_identities WHERE provider = 'google' AND address = ?",
            (conta,)).fetchone()
    finally:
        conn.close()

    return {
        "address": conta,
        "sign_in_methods": portas,
        "google": {
            "linked": bool(google),
            "linked_at": google["verified_at"] if google else None,
            # A pessoa precisa saber disto ANTES de desligar, nao depois.
            "can_unlink": bool(google) and len(portas) > 1,
        },
    }


@app.delete("/api/auth/google/link")
async def unlink_google(x_session_token: Optional[str] = Header(None)):
    """Desliga o Google desta conta.

    Sem assinatura nem confirmacao do Google: desligar nao da acesso a nada,
    e exigir que a pessoa prove de novo ser dona do Google para poder largar
    dele seria prende-la ao que ela esta tentando soltar.
    """
    conta = session_holder(x_session_token)
    if not conta:
        raise HTTPException(status_code=401, detail="Sign in to change your account settings.")

    conn = get_db_connection()
    try:
        portas = _portas_de_entrada(conn, conta)
        if "google" not in portas:
            raise HTTPException(status_code=404, detail="No Google account is linked here.")
        if len(portas) == 1:
            raise HTTPException(
                status_code=409,
                detail=("Google is the only way into this account. Add a password or link a "
                        "wallet first, or unlinking would lock you out for good."))
        conn.execute("DELETE FROM social_identities WHERE provider = 'google' AND address = ?",
                     (conta,))
        conn.commit()
    finally:
        conn.close()

    audit_logger.info("GOOGLE_UNLINKED: %s", conta)
    return {"status": "unlinked"}


def is_custodial_address(addr: str) -> bool:
    """True for accounts this server holds the key of, so they sign nothing.

    Anything that is not an address at all answers False, not True. It used to
    answer True, which meant a caller could skip every signature check simply by
    sending something that was not an address -- and the old "Sign in with
    Google" button did exactly that by accident, minting identities like
    `google_x7f2a@faucetchain.io` in the browser. A malformed address is not a
    trusted account; it is not an account.
    """
    addr_lower = addr.strip().lower()
    if not re.fullmatch(r'0x[0-9a-fA-F]{40}', addr_lower):
        return False
    
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT 1 FROM users WHERE wallet_address = ?", (addr_lower,))
    row = c.fetchone()
    conn.close()
    return bool(row)


def require_action_signature(address: str, message: str, signature, sig_timestamp,
                            session_token: Optional[str] = None):
    """Demands proof that the caller may act as `address`.

    For a wallet, the EIP-191 signature of that wallet:
    - Recovers the signer and requires it to be the address acting
    - A validity window (SIGNATURE_MAX_AGE) against a late replay
    - Dedup in used_signatures against an immediate one

    For an account whose key this server holds, a session token instead. It
    used to be nothing at all — the function returned here — so knowing a
    custodial address was enough to spend from it and to repoint where its
    rewards are paid. An address is public by design; it was never a secret and
    could never have served as one.

    Raises HTTPException(401) on failure.
    """
    addr_lower = address.strip().lower()
    if is_custodial_address(addr_lower):
        holder = session_holder(session_token)
        if holder == addr_lower:
            return
        raise HTTPException(
            status_code=401,
            # A frase anterior -- "knowing the address is not enough, and never
            # was" -- era uma nota de quem consertou a falha, deixada no lugar
            # onde o usuario a leria. Ela esta certa e esta no docstring acima,
            # que e para onde foi. Aqui fica o que a pessoa pode fazer.
            detail="Your session has ended. Sign in again to continue.",
        )

    if not signature or not sig_timestamp:
        # The server cannot tell a read-only session from a wallet that simply
        # sent nothing -- both arrive as a valid address with no signature -- so
        # the message has to be useful in either case.
        raise HTTPException(
            status_code=401,
            detail=(
                "This action has to be signed by the wallet that owns the address. "
                "If you signed in by pasting an address, that session is read-only: "
                "connect the wallet itself, or sign in with email, to act."
            ),
        )

    now_ts = int(_time.time())
    if abs(now_ts - int(sig_timestamp)) > SIGNATURE_MAX_AGE:
        raise HTTPException(status_code=401, detail="That signature expired. Sign again.")

    try:
        recovered = Account.recover_message(
            encode_defunct(text=message), signature=signature
        ).lower()
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"That signature is invalid or corrupted: {e}")

    if recovered != addr_lower:
        raise HTTPException(status_code=401, detail="That signature is from a different address than the one acting.")

    sig_hash = "0x" + keccak256(signature.encode()).hex()
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute('''
            CREATE TABLE IF NOT EXISTS used_signatures (
                sig_hash TEXT PRIMARY KEY,
                used_at INTEGER NOT NULL
            )
        ''')
        c.execute("SELECT 1 FROM used_signatures WHERE sig_hash = ?", (sig_hash,))
        if c.fetchone():
            raise HTTPException(status_code=401, detail="That signature was already used.")
        c.execute("INSERT INTO used_signatures (sig_hash, used_at) VALUES (?, ?)", (sig_hash, now_ts))
        # Hygiene: rows past the window cannot be replayed any more
        c.execute("DELETE FROM used_signatures WHERE used_at < ?", (now_ts - 2 * SIGNATURE_MAX_AGE,))
        conn.commit()
    finally:
        conn.close()


# ── Proof of Claim (Fase B) ──────────────────────────────────────────────────
# O clique vira uma prova criptográfica: o browser resolve um nonce tal que
#   keccak256("FaucetChain-PoC|<chain>|<epoch>|<parent_hash>|<user>|<nonce>")
# tenha CLAIM_PROOF_DIFFICULTY_BITS bits iniciais em zero.
# Amarrado ao parent_hash (tip da cadeia) → impossível pré-computar em massa;
# custo de ~0.5-2s de CPU por claim → o "trabalho" do clique (anti-bot).
CLAIM_PROOF_DIFFICULTY_BITS = 16   # ~65k hashes em média (ajustável)
CLAIM_PROOF_MAX_EXTRA_BITS = 3     # +1 bit (o dobro de trabalho) a cada 25% da quota
POC_MESSAGE_PREFIX = "FaucetChain-PoC"

# Limite de carteiras novas por IP por hora. Medido em tests/bot_quota_attack.py:
# um núcleo resolve provas de sobra para esvaziar a quota da hora sozinho, então
# a prova, isolada, não segura um bot — ela só encarece cada clique.
# Estado em memória do processo: reiniciar o servidor zera a janela. Vira tabela
# se precisar sobreviver a restart ou rodar em mais de um processo.
CLAIM_IP_HOURLY_WALLETS = int(os.getenv("CLAIM_IP_HOURLY_WALLETS", "5"))
claim_ip_wallets = defaultdict(dict)   # ip -> {endereço: timestamp}


def current_difficulty_bits(c, now_ts: int = None) -> int:
    """Dificuldade da prova do clique, que sobe conforme a quota da hora é consumida.

    Quem chega cedo na hora paga o custo base; quem tenta varrer o resto da quota
    paga o dobro a cada degrau de 25%.
    """
    _, tokens_mined, _ = get_hourly_epoch_state(c, now_ts)
    used = (tokens_mined / TOKENS_PER_HOUR) if TOKENS_PER_HOUR else 0.0
    extra = min(CLAIM_PROOF_MAX_EXTRA_BITS, max(0, int(used * 4)))
    return CLAIM_PROOF_DIFFICULTY_BITS + extra


def claim_ip_allowed(client_ip: str, addr_lower: str, now_ts: int) -> bool:
    """False quando o IP já usou carteiras demais na última hora.

    Não impede um bot com muitos IPs, mas transforma "criar carteira" num custo.
    """
    seen = claim_ip_wallets[client_ip]
    for addr, ts in list(seen.items()):
        if now_ts - ts > 3600:
            del seen[addr]
    if addr_lower not in seen and len(seen) >= CLAIM_IP_HOURLY_WALLETS:
        return False
    seen[addr_lower] = now_ts
    return True


def get_chain_tip(c):
    """Retorna (height, hash, parent_hash) do bloco mais alto da cadeia nativa."""
    c.execute("SELECT height, hash, parent_hash FROM blocks ORDER BY height DESC LIMIT 1")
    row = c.fetchone()
    if row is None:
        return 0, "0x" + "0" * 64, "0x" + "0" * 64
    return row[0], row[1], row[2]


def poc_message(epoch_id: int, parent_hash: str, user_addr: str, nonce: int) -> str:
    return f"{POC_MESSAGE_PREFIX}|{CHAIN_ID}|{epoch_id}|{parent_hash}|{user_addr}|{nonce}"


def verify_claim_proof(c, user_addr: str, poc_epoch_id, poc_parent_hash, poc_nonce, now_ts: int):
    """Valida o Claim Proof. Lança HTTPException(400) em falha.

    - epoch do proof deve ser a hora atual (ou a anterior, tolerância de rollover)
    - parent_hash deve ser o tip atual (ou o pai do tip, tolerância de corrida
      com uma selagem que aconteceu entre o desafio e o submit)
    - keccak256 da mensagem deve ter CLAIM_PROOF_DIFFICULTY_BITS bits zero
    """
    if poc_nonce is None or poc_epoch_id is None or not poc_parent_hash:
        raise HTTPException(status_code=400, detail="This claim needs a Proof of Claim. Get a challenge at /api/poc/challenge.")

    current_epoch = now_ts // EPOCH_DURATION
    if poc_epoch_id not in (current_epoch, current_epoch - 1):
        raise HTTPException(status_code=400, detail="Claim Proof de epoch expirada. Resolva um novo desafio.")

    tip_height, tip_hash, tip_parent = get_chain_tip(c)
    if poc_parent_hash not in (tip_hash, tip_parent):
        raise HTTPException(status_code=400, detail="That proof is out of date: the chain moved on. Solve a fresh challenge.")

    # 1 bit de tolerância: a dificuldade pode ter subido entre o desafio e o envio
    required_bits = max(CLAIM_PROOF_DIFFICULTY_BITS, current_difficulty_bits(c, now_ts) - 1)
    digest = keccak256(poc_message(poc_epoch_id, poc_parent_hash, user_addr, int(poc_nonce)).encode())
    if int.from_bytes(digest, 'big') >> (256 - required_bits) != 0:
        raise HTTPException(status_code=400, detail="That proof does not meet the required difficulty.")

    return "0x" + digest.hex()


# ── Selagem de blocos (Fase B) ───────────────────────────────────────────────
MAX_CLAIMS_PER_BLOCK = 10  # claims agrupados por bloco na selagem


# Stake acima disto nao compra mais nada no sorteio do selador.
#
# Sem teto, peso = 1 + stake deixa quem trava mais selar quase sempre, e isso
# nao e hipotese: dos 935.500 em stake ativo neste banco, 930.000 estavam numa
# carteira so -- o alerta da Tabela 5 de Al-awamy et al. (2025) sobre PoS,
# realizado aqui dentro.
#
# Teto absoluto em vez de fatia do total: uma fatia relativa se persegue, porque
# aparar muda o total e o teto junto. Este numero e uma escolha economica, e
# esta aqui para ser mudada quando houver nos de verdade para medir.
SEALER_STAKE_CAP = float(os.getenv("SEALER_STAKE_CAP", "10000"))


def sealer_weight(stake: float) -> float:
    """O peso de um no no sorteio.

    O "+1" garante chance minima a quem nao tem stake nenhum -- um no honesto
    sem capital continua entrando. O teto para o crescimento, sem zerar o que
    esta abaixo dele: stake ainda conta, so deixa de comprar a rodada.
    """
    return 1.0 + min(max(stake, 0.0), SEALER_STAKE_CAP)


def select_block_sealer(c, parent_hash: str, now_ts: int):
    """Sorteio determinístico do selador da rodada, ponderado por stake (PoS).

    - Elegíveis: mineradores online (heartbeat dentro do timeout)
    - Peso = 1 + min(stake ativo, SEALER_STAKE_CAP) — o "+1" garante chance
      mínima a nós sem stake, e o teto impede que quem trava mais sele sempre
    - Seed = keccak256(parent_hash): determinístico e verificável por qualquer
      nó; muda a cada bloco selado (a rodada é o próprio tip)
    Retorna o wallet sorteado, ou None se não há mineradores online
    registrados (bootstrap: qualquer chamador pode selar).
    """
    timeout = MINING_CONFIG["heartbeat_timeout"]
    c.execute('''
        SELECT DISTINCT wallet_address FROM active_miners
        WHERE is_online = 1 AND last_heartbeat >= ?
        ORDER BY wallet_address
    ''', (now_ts - timeout,))
    miners = [r[0] for r in c.fetchall()]
    if not miners:
        return None

    weights = []
    for m in miners:
        try:
            c.execute(
                "SELECT COALESCE(SUM(deposit_amount), 0) FROM staking_positions "
                "WHERE staker_address = ? AND is_spent = 0", (m,))
            stake = c.fetchone()[0]
        except sqlite3.OperationalError:
            stake = 0.0
        weights.append(sealer_weight(stake))

    total = sum(weights)
    seed = int.from_bytes(keccak256(parent_hash.encode()), 'big')
    r = (seed % 10**12) / 10**12 * total
    acc = 0.0
    for m, w in zip(miners, weights):
        acc += w
        if r < acc:
            return m
    return miners[-1]

def calculate_dynamic_fee() -> float:
    """
    Calcula a taxa de transferência dinamicamente para manter o equilíbrio econômico do $CLAIM.
    Inicialmente fixada em 0.1, mas projetada para escalar inversamente ao valor da rede.
    Se a rede cresce muito/ativo valoriza, a taxa reduz. Se desvaloriza, a taxa aumenta.
    """
    base_fee = 0.1
    # Implementação futura: buscar oracle price ou metricas de TVL on-chain
    return base_fee


@app.post("/api/transfer")
async def transfer_claim(req: TransferRequest, request: Request,
                         x_session_token: Optional[str] = Header(None)):
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    if req.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")

    try:
        sender_lower = normalize_address(req.sender)
        receiver_lower = normalize_address(req.receiver)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"That is not a valid address: {e}")

    conn = get_db_connection()
    c = conn.cursor()

    # 1. Nonce Check
    c.execute("SELECT nonce FROM account_nonces WHERE address = ?", (sender_lower,))
    row = c.fetchone()
    current_nonce = row[0] if row else 0
    
    if req.nonce != current_nonce + 1:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Invalid Nonce. Expected {current_nonce + 1}, got {req.nonce}")

    # 2. Proof that the caller may spend from this account
    payload_str = f"{CHAIN_ID}:{req.nonce}:{sender_lower}:{receiver_lower}:{req.amount}"
    if is_custodial_address(sender_lower):
        # There is no key for these accounts -- not in the browser, not here.
        # A guest address is twenty random bytes and a wallet-derived one comes
        # from a public key by keccak; no private key produces either. The
        # screen used to ask for one anyway, which meant nobody could transfer
        # and everybody was taught to paste private keys into a web page.
        #
        # Not routed through require_action_signature because this payload is
        # bound by nonce rather than by timestamp, and the nonce is the stronger
        # replay guard of the two here.
        if session_holder(x_session_token) != sender_lower:
            conn.close()
            raise HTTPException(
                status_code=401,
                detail="Sign in again to transfer: this account acts through a session.",
            )
    else:
        # Sem assinatura nenhuma nao e "assinatura corrompida": e uma sessao que
        # nao pode gastar daqui. Recuperar uma string vazia levantava IndexError,
        # e a tela mostrava "index out of range" a quem so precisava saber que
        # estava na conta errada.
        if not req.signature:
            conn.close()
            raise HTTPException(
                status_code=401,
                detail=(
                    "This address is not an account you can spend from here. If you "
                    "signed in by pasting it, that session is read-only: sign in with "
                    "the email that owns the balance, or connect the wallet itself."
                ),
            )
        try:
            message = encode_defunct(text=payload_str)
            recovered_addr = Account.recover_message(message, signature=req.signature).lower()
            if recovered_addr != sender_lower:
                raise ValueError("Signature mismatch")
        except Exception as e:
            conn.close()
            raise HTTPException(status_code=401, detail=f"That signature is invalid or corrupted: {e}")

    # 3. Check balance including dynamic fee
    fee = calculate_dynamic_fee()
    total_deduction = req.amount + fee
    
    balance_info = await get_user_balance(sender_lower)
    if balance_info["total_claim"] < total_deduction:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Not enough balance. Needed: {total_deduction}, including a fee of {fee}.")

    # 4. Generate deterministic Tx Hash including Chain ID and Nonce
    tx_hash = "0x" + keccak256(payload_str.encode()).hex()
    timestamp = int(datetime.now().timestamp())

    try:
        # Transferência principal
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (tx_hash, 0, sender_lower, receiver_lower, req.amount, fee, timestamp))
        
        # Divisão da Taxa (50% Tesouraria, 50% Pool de Mineradores)
        half_fee = round(fee / 2, 4)
        
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (tx_hash + "_treasury", 0, sender_lower, TREASURY_ADDRESS, half_fee, 0, timestamp))
        
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (tx_hash + "_minerpool", 0, sender_lower, MINER_POOL_ADDRESS, half_fee, 0, timestamp))
        
        # Increment Nonce
        if row:
            c.execute("UPDATE account_nonces SET nonce = ? WHERE address = ?", (req.nonce, sender_lower))
        else:
            c.execute("INSERT INTO account_nonces (address, nonce) VALUES (?, ?)", (sender_lower, req.nonce))
            
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise falha_interna(e)
    finally:
        conn.close()

    audit_log("TRANSFER", client_ip, {"from": sender_lower, "to": receiver_lower, "amount": req.amount, "tx_hash": tx_hash, "nonce": req.nonce})
    await manager.broadcast({"type": "TRANSFER_EXECUTED", "data": {"from": sender_lower[:10] + "...", "to": receiver_lower[:10] + "...", "amount": req.amount, "timestamp": timestamp}})

    return {"status": "success", "tx_hash": tx_hash}

# ===========================
# FASE C — VERIFICABILIDADE EXTERNA
# ===========================

@app.get("/api/chain/export")
async def export_chain():
    """Exporta a cadeia nativa completa para auditoria independente.

    Qualquer pessoa pode baixar este dump e verificar com verify_chain.py:
    encadeamento de hashes, Merkle roots dos blocos, hard cap, quota horária
    e assinaturas do notário — sem confiar no servidor.
    """
    conn = get_db_connection()
    c = conn.cursor()

    def rows(query, params=()):
        c.execute(query, params)
        return [dict(r) for r in c.fetchall()]

    export = {
        "meta": {
            "chainId": CHAIN_ID,
            "maxSupply": MAX_SUPPLY,
            "tokensPerHour": TOKENS_PER_HOUR,
            "epochDuration": EPOCH_DURATION,
            "claimProofDifficultyBits": CLAIM_PROOF_DIFFICULTY_BITS,
            "leafV2From": LEAF_V2_FROM,
            "exportedAt": int(datetime.now().timestamp()),
        },
        "blocks": rows("SELECT * FROM blocks ORDER BY height"),
        "transactions": rows("SELECT * FROM transactions ORDER BY timestamp"),
        "user_claims": rows("SELECT * FROM user_claims ORDER BY timestamp"),
        "mining_rewards": rows("SELECT epoch_id, wallet_address, reward_amount, distributed_at, tx_hash FROM mining_rewards ORDER BY distributed_at"),
        # O rendimento do staking tambem e emissao (get_total_minted o soma). Fora
        # do export, quem audita somava menos do que foi emitido.
        "staking_rewards": rows("SELECT epoch_id, token_id, staker_address, reward_amount, distributed_at, tx_hash FROM staking_rewards ORDER BY distributed_at") if _table_exists(c, "staking_rewards") else [],
        "hourly_epochs": rows("SELECT * FROM hourly_epochs ORDER BY epoch_id") if _table_exists(c, "hourly_epochs") else [],
        "epoch_roots": rows("SELECT * FROM epoch_roots ORDER BY epoch_id") if _table_exists(c, "epoch_roots") else [],
    }
    conn.close()
    export["meta"]["tipHeight"] = export["blocks"][-1]["height"] if export["blocks"] else -1
    return export


def _table_exists(c, name: str) -> bool:
    c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,))
    return c.fetchone() is not None


@app.get("/api/anchor/roots")
async def get_anchor_roots():
    """Roots de epoch notarizados (assinados pelo notário; ancorados on-chain
    quando configurado). Verificáveis por terceiros via assinatura EIP-191 da
    mensagem canônica FaucetChain-EpochRoot|chain|epoch|start|end|leaves|root."""
    conn = get_db_connection()
    c = conn.cursor()
    if not _table_exists(c, "epoch_roots"):
        conn.close()
        return {"roots": []}
    try:
        c.execute('''
            SELECT epoch_id, epoch_size, start_height, end_height, root, leaf_count,
                   updated_at, signature, signer, anchor_tx
            FROM epoch_roots ORDER BY epoch_id
        ''')
        roots = [dict(r) for r in c.fetchall()]
    except sqlite3.OperationalError:
        # colunas de notarização ainda não criadas (anchor_service nunca rodou)
        c.execute("SELECT epoch_id, epoch_size, start_height, end_height, root, leaf_count, updated_at FROM epoch_roots ORDER BY epoch_id")
        roots = [dict(r) for r in c.fetchall()]
    conn.close()
    return {
        "messageTemplate": f"FaucetChain-EpochRoot|{CHAIN_ID}|<epochId>|<startHeight>|<endHeight>|<leafCount>|<root>",
        "roots": roots
    }


# Vinte e oito chamadas de RPC ao mesmo tempo e como se toma rate limit. Oito
# por vez derruba 29 segundos para uns quatro, e o RPC nem percebe.
#
# O numero mora aqui; o semaforo nasce dentro da chamada. Semaforo criado no
# import gruda no primeiro event loop que o tocar e levanta "bound to a
# different event loop" em qualquer outro -- com uvicorn, que roda um loop so,
# isso passaria despercebido ate o dia em que nao passasse.
_PROVA_POR_VEZ = int(os.getenv("PROOF_OF_RESERVE_CONCURRENCY", "8"))

# A rota mais cara que existe aqui, e a que um visitante ou um operador abre uma vez
# para decidir se confia. Reserva nao muda de segundo em segundo; um minuto de
# cache transforma "toda visita paga a conta" em "um visitante por minuto paga".
# generatedAt continua sendo a hora do calculo, nao a da resposta: uma prova de
# reserva que mente sobre a propria idade e pior que uma lenta.
_PROVA_TTL = int(os.getenv("PROOF_OF_RESERVE_TTL", "60"))
_prova_cache = {"em": 0.0, "dados": None}


@app.get("/api/faucethub/proof-of-reserve")
async def proof_of_reserve():
    agora = _time.time()
    if _prova_cache["dados"] is not None and agora - _prova_cache["em"] < _PROVA_TTL:
        return _prova_cache["dados"]
    dados = await _calcular_prova_de_reserva()
    _prova_cache["em"] = agora
    _prova_cache["dados"] = dados
    return dados


async def _calcular_prova_de_reserva():
    """Solvency for each asset separately, because one does not pay for another.

    This used to add every faucet's $CLAIM together, compare it with the $CLAIM
    owed in micro-claims, and publish one `systemSolvent`. That number was true
    about $CLAIM and silent about everything else -- while looking like it
    covered the lot. What a campaign owes is denominated in that campaign's
    mint, sitting in that campaign's vault on Solana, and a million spare
    $CLAIM does not settle a shortfall of somebody's SPL token.

    So every row names its asset, and the verdict is per asset. `allSolvent` is
    null when any row could not be read: not knowing is its own answer, and
    rounding it to "solvent" is how a reserve report becomes a liability.
    """
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT name, wallet_address FROM faucet_registry")
    faucets = [dict(r) for r in c.fetchall()]
    c.execute("SELECT campaign_id, sponsor, mint FROM settlement_campaigns ORDER BY campaign_id")
    campaigns = [dict(r) for r in c.fetchall()]
    conn.close()

    # --- $CLAIM: the appchain's own ledger, both sides in the same unit ------
    faucet_rows, claim_reserve, claim_owed = [], 0.0, 0.0
    for f in faucets:
        wallet = f["wallet_address"].strip().lower()
        balance_info = await get_user_balance(wallet)
        reserve = balance_info["total_claim"]

        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "SELECT COALESCE(SUM(virtual_balance), 0) FROM microclaims_ledger WHERE faucet_wallet = ?",
            (wallet,))
        obligations = c.fetchone()[0]
        conn.close()

        claim_reserve += reserve
        claim_owed += obligations
        faucet_rows.append({
            "name": f["name"],
            "wallet": wallet,
            "reserve": round(reserve, 6),
            "obligations": round(obligations, 6),
            "coverageRatio": round(reserve / obligations, 4) if obligations > 0 else None,
            "solvent": reserve + 1e-9 >= obligations,
        })

    rows = [{
        "asset": "CLAIM",
        "scope": "micro-claims on the appchain",
        "verifiedOnChain": False,
        "reserve": claim_reserve,
        "obligations": claim_owed,
        "faucets": faucet_rows,
    }]

    # --- campaign assets: what the vault holds against what roots promised ---
    por_vez = asyncio.Semaphore(_PROVA_POR_VEZ)

    async def _linha_da_campanha(camp):
        row = {
            "asset": camp["mint"],
            "campaignId": camp["campaign_id"],
            "scope": "campaign rewards settled on Solana",
            "verifiedOnChain": False,
            "reserve": None,
            "obligations": None,
        }
        async with por_vez:
            try:
                # Em thread, e nao so com await: get_campaign_ledger e `async
                # def`, mas o corpo dela bloqueia -- chain.rpc usa
                # requests.post, que nao cede o loop. Com gather sozinho as 28
                # leituras rodavam em fila do mesmo jeito, e a rota continuou
                # levando 31s em producao enquanto o teste dizia que estava
                # paralela: o teste trocava a leitura por asyncio.sleep, que e
                # justamente o que a de verdade nao faz.
                chain_view = await asyncio.to_thread(_ler_ledger_bloqueante,
                                                     camp["campaign_id"])
                on_chain = chain_view.get("on_chain")
            except Exception:
                on_chain = None
        if on_chain:
            # vault_amount e o saldo; "vault" e o endereco dele.
            committed = on_chain.get("committed")
            paid = on_chain.get("paid")
            vault_amount = on_chain.get("vault_amount")
            if committed is not None and paid is not None and vault_amount is not None:
                row["verifiedOnChain"] = True
                row["vault"] = on_chain.get("vault")
                row["reserve"] = float(vault_amount)
                # O que as raizes publicadas prometeram e ninguem sacou ainda.
                row["obligations"] = float(committed) - float(paid)
        if not row["verifiedOnChain"]:
            # The promise is known from the roots this server published; what
            # backs it is not, so the reserve stays None rather than becoming a
            # number nobody checked.
            conn = get_db_connection()
            c = conn.cursor()
            c.execute("SELECT COALESCE(SUM(total_amount), 0) FROM settlement_batches WHERE campaign_id = ?",
                      (camp["campaign_id"],))
            row["obligations"] = float(c.fetchone()[0])
            conn.close()
        return row

    # Em serie, 28 campanhas custavam 29 segundos nesta rota -- cada uma le a
    # Solana. A ordem e preservada porque gather devolve na ordem da entrada, e
    # a prova de reserva e uma tabela: linha trocando de lugar a cada visita
    # faz o leitor desconfiar do documento inteiro.
    rows.extend(await asyncio.gather(*(_linha_da_campanha(c) for c in campaigns)))

    import reconcile as books
    priced, all_solvent = books.asset_solvency(rows)

    return {
        "generatedAt": int(datetime.now().timestamp()),
        "assets": priced,
        "solventPerAsset": {r["asset"]: r["solvent"] for r in priced},
        "allSolvent": all_solvent,
        # Mantidos para quem ja lia a forma antiga; sao a linha do $CLAIM, e
        # agora dizem de qual ativo falam.
        "totalReserves": round(claim_reserve, 6),
        "totalObligations": round(claim_owed, 6),
        "totalsAsset": "CLAIM",
        "faucets": faucet_rows,
    }


# ===========================
# NETWORK BLOCKS & METRICS (required by frontend NetworkContext)
# ===========================

@app.get("/api/blocks")
async def get_blocks(limit: int = 20):
    """Return recent forged blocks."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT height, hash, validator, tx_count, timestamp, reward FROM blocks ORDER BY height DESC LIMIT ?", (limit,))
    blocks = [dict(r) for r in c.fetchall()]
    conn.close()
    
    # Format for UI
    result = []
    for b in blocks:
        result.append({
            "height": b["height"],
            "hash": b["hash"],
            "validator": b["validator"][:16] + "..." if b["validator"] else "Genesis",
            "txs": b["tx_count"],
            "timestamp": b["timestamp"] * 1000,
            "reward": b["reward"]
        })
    return result

@app.get("/api/tx/{tx_hash}")
async def get_transaction(tx_hash: str):
    """Return transaction details from unified ledger."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT t.hash, t.block_height, t.from_address, t.to_address, t.value, t.timestamp, t.tx_type, t.source_platform, b.hash as block_hash, b.validator
        FROM transactions t
        LEFT JOIN blocks b ON t.block_height = b.height
        WHERE t.hash = ?
    ''', (tx_hash,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="No such transaction, or it is still pending.")
    return dict(row)


# As faixas que a tela oferece. Cada uma e (segundos cobertos, segundos por
# balde). O numero de baldes sai da divisao, e e ele que decide se o grafico
# mostra forma ou ruido: 24h em baldes de hora numa rede que produz alguns
# blocos por dia desenha uma linha de zeros com um espeto, que foi exatamente
# o que esta tela mostrou por meses.
#
# "all" nao tem janela fixa: comeca no primeiro bloco. E a unica faixa que
# responde "o que esta rede fez desde que existe", que e a pergunta de quem
# chega agora e quer saber se isto e real.
NETWORK_RANGES = {
    "4h":  (4 * 3600,       600),      # 24 baldes de 10 min
    "24h": (24 * 3600,      3600),     # 24 baldes de 1 h
    "7d":  (7 * 86400,      6 * 3600), # 28 baldes de 6 h
    "30d": (30 * 86400,     86400),    # 30 baldes de 1 dia
    "all": (None,           86400),    # desde o primeiro bloco, por dia
}

# Carimbo anterior a isto e dado corrompido, nao historia: a rede nao existia.
# Sem este piso, um unico registro com timestamp 0 estica "all" por 56 anos e
# achata todo o resto contra o eixo.
NETWORK_EPOCH_FLOOR = 1577836800   # 2020-01-01

# `range` e o nome do parametro da query -- parte do contrato publico --
# entao o builtin ganha outro nome aqui dentro em vez de a query mudar.
_faixa = range


def _rotulo_do_balde(inicio: int, segundos: int) -> str:
    """Hora para baldes curtos, data para baldes de um dia ou mais.

    Um grafico de 30 dias rotulado em horas repete "00:00" trinta vezes e nao
    diz que dia e nenhum deles -- que e a reclamacao que trouxe esta funcao.
    """
    t = _time.gmtime(inicio)
    if segundos >= 86400:
        return _time.strftime("%d/%m", t)
    if segundos >= 3600:
        return _time.strftime("%d/%m %H:00", t) if segundos >= 6 * 3600 \
            else _time.strftime("%H:00", t)
    return _time.strftime("%H:%M", t)


@app.get("/api/network/history")
async def network_history(range: str = "24h"):
    """Blocos e transacoes por balde de tempo, na faixa pedida.

    Existe porque os dois graficos desta tela nunca estiveram ligados em nada:
    o volume era um array de vinte e quatro zeros declarado no proprio
    componente, e o TPS era o mesmo array com o valor atual escrito so no
    ultimo balde -- o espeto na ponta direita. O codigo dizia isso de si
    mesmo, num comentario, desde que foi escrito.

    Balde vazio vem com zero, e nao ausente. Serie com buracos faz o grafico
    juntar dois instantes distantes como se fossem vizinhos, e aí a forma que
    ele desenha e uma mentira sobre a densidade.
    """
    faixa = NETWORK_RANGES.get(range)
    if not faixa:
        raise HTTPException(
            status_code=400,
            detail=f"range must be one of: {', '.join(NETWORK_RANGES)}")
    janela, passo = faixa
    agora = int(_time.time())

    conn = get_db_connection()
    try:
        c = conn.cursor()
        if janela is None:
            try:
                primeiro = c.execute(
                    "SELECT MIN(timestamp) FROM blocks WHERE timestamp >= ?",
                    (NETWORK_EPOCH_FLOOR,)).fetchone()[0]
            except sqlite3.OperationalError:
                primeiro = None
            inicio = int(primeiro) if primeiro else agora - 86400
            # Um dia por balde fica ilegivel depois de uns meses; a partir dai
            # o balde cresce para manter a quantidade de colunas legivel.
            dias = max(1, (agora - inicio) // 86400)
            passo = 86400 if dias <= 60 else 86400 * (dias // 60 + 1)
            inicio = (inicio // passo) * passo
            fim = ((agora // passo) + 1) * passo
        else:
            # Alinhado ao balde, senao o primeiro e o ultimo sao parciais e o
            # grafico mostra uma queda no fim que e so o balde ainda enchendo.
            # A contagem sai de fim - janela, e nao de agora - janela: assim
            # "24h" da 24 colunas e nao 25, que e o arredondamento aparecendo
            # no eixo como um dia que se repete.
            fim = ((agora // passo) + 1) * passo
            inicio = fim - janela
        baldes = {t: {"blocks": 0, "txs": 0} for t in _faixa(inicio, fim, passo)}

        try:
            linhas = c.execute(
                "SELECT (timestamp / ?) * ? AS balde, COUNT(*) AS blocos, "
                "COALESCE(SUM(tx_count), 0) AS txs FROM blocks "
                "WHERE timestamp >= ? AND timestamp < ? AND timestamp >= ? "
                "GROUP BY balde",
                (passo, passo, inicio, fim, NETWORK_EPOCH_FLOOR)).fetchall()
        except sqlite3.OperationalError:
            linhas = []
        for l in linhas:
            b = int(l["balde"])
            if b in baldes:
                baldes[b] = {"blocks": l["blocos"], "txs": l["txs"]}
    finally:
        conn.close()

    pontos = [{
        "t": t,
        "label": _rotulo_do_balde(t, passo),
        "blocks": v["blocks"],
        "txs": v["txs"],
        # Medido, nao estimado: transacoes do balde divididas pelos segundos
        # dele. A tela dizia "estimated history" sobre numeros inventados.
        "tps": round(v["txs"] / passo, 4),
    } for t, v in sorted(baldes.items())]

    return {
        "range": range,
        "bucket_seconds": passo,
        "from": inicio,
        "to": fim,
        "points": pontos,
        "total_blocks": sum(p["blocks"] for p in pontos),
        "total_txs": sum(p["txs"] for p in pontos),
    }


# Quantos blocos do fim da cadeia entram na media de intervalo e no TPS. Vinte
# cobre a hora corrente sem deixar uma pausa de ontem achatar o numero de hoje.
METRICS_RECENT_BLOCKS = 20


@app.get("/api/network-metrics")
async def get_network_metrics():
    """O que esta rede realmente mede, e nada alem disso.

    Aqui `blockHeight` era `total_claims + total_txs`, que nao e altura de bloco
    nenhuma, e `networkHashrate` era essa mesma soma vezes 12.5. O resultado
    aparecia na tela como "LATEST BLOCK #156" enquanto `/api/blocks` tinha a
    ponta no #53, e como "1950 TH/s" de uma rede que nao calcula um unico hash.
    `totalTransactions` repetia a soma, entao era sempre igual a altura, e
    `activeConnections` era `nodes_online + 1`, sempre igual a `nodeCount`.

    Isso nao e detalhe de vitrine: o README promete, em negrito, que todo numero
    aqui pode ser conferido sem pedir nada a ninguem. Um numero que a propria
    cadeia desmente custa mais do que a ausencia dele.

    A tabela `blocks` tem altura, `tx_count` e carimbo de tempo, entao tudo o que
    se segue sai de la. **O que esta rede nao mede volta `None`, nao zero e nao
    estimativa** -- zero afirma que foi medido e deu zero, e a tela escreve um
    traco para `None`, que e a resposta honesta.
    """
    conn = get_db_connection()
    c = conn.cursor()

    altura, total_txs, blocos = 0, 0, 0
    intervalo_medio, tps, taxa_media = None, None, None
    try:
        linha = c.execute(
            "SELECT COUNT(*) n, MAX(height) alt, COALESCE(SUM(tx_count), 0) txs FROM blocks"
        ).fetchone()
        blocos = linha[0] or 0
        altura = linha[1] or 0
        total_txs = linha[2] or 0

        # Intervalo e TPS saem da ponta da cadeia, nao de toda a historia: uma
        # rede parada ontem e ativa agora tem de mostrar agora.
        recentes = c.execute(
            "SELECT timestamp, COALESCE(tx_count, 0) FROM blocks "
            "ORDER BY height DESC LIMIT ?", (METRICS_RECENT_BLOCKS,)).fetchall()
        if len(recentes) >= 2:
            janela = recentes[0][0] - recentes[-1][0]
            # **Mediana, nao media.** Esta rede sela em rajadas, com pausas
            # longas entre elas: medido em 25/10, um unico intervalo de 103 dias
            # puxava a media dos vinte ultimos blocos para 7,3 dias enquanto a
            # mediana dava 24,8 horas. A media descreve o hiato, a mediana
            # descreve a rede -- e e a rede que a tela diz estar medindo.
            intervalos = sorted(
                recentes[i][0] - recentes[i + 1][0] for i in range(len(recentes) - 1))
            intervalos = [d for d in intervalos if d > 0]
            if intervalos:
                meio = len(intervalos) // 2
                intervalo_medio = float(intervalos[meio]) if len(intervalos) % 2 \
                    else round((intervalos[meio - 1] + intervalos[meio]) / 2, 2)
            if janela > 0:
                # Transacoes da janela divididas pelos segundos dela. Medido,
                # como em /api/network/history, e nao uma formula com 30 dentro.
                # Numa rede que sela por dia isso da perto de zero, e perto de
                # zero e a resposta certa.
                tps = round(sum(r[1] for r in recentes[:-1]) / janela, 8)

        # Taxa: so existe se a coluna existir e houver bloco para medir.
        try:
            g = c.execute(
                "SELECT AVG(COALESCE(gas_used, 0)) FROM (SELECT gas_used FROM blocks "
                "ORDER BY height DESC LIMIT ?)", (METRICS_RECENT_BLOCKS,)).fetchone()[0]
            if g is not None:
                taxa_media = round(float(g), 2)
        except sqlite3.OperationalError:
            pass
    except sqlite3.OperationalError:
        # Sem a tabela de blocos nao ha o que relatar, e relatar zero seria
        # afirmar uma cadeia vazia em vez de admitir que nao foi lida.
        altura, total_txs, blocos = 0, 0, 0

    current_reward = current_claim_reward(c)

    nodes_online = 0
    try:
        nodes_online = c.execute(
            "SELECT COUNT(*) FROM active_miners WHERE is_online = 1").fetchone()[0]
    except Exception:
        pass

    total_staked = 0
    try:
        res = c.execute("SELECT SUM(deposit_amount) FROM staking_positions "
                        "WHERE is_spent = 0").fetchone()[0]
        total_staked = res if res else 0
    except Exception:
        pass

    conn.close()

    return {
        "blockHeight": altura,
        "blockCount": blocos,
        "activeValidators": nodes_online,
        "totalStaked": total_staked,
        "tps": tps,
        "avgGasPrice": taxa_media,
        # Esta rede nao faz prova de trabalho: nao ha hash para contar. O campo
        # fica para a tela saber que a resposta e "nao se aplica", em vez de
        # sumir e virar `undefined` num `.toFixed`.
        "networkHashrate": None,
        "totalTransactions": total_txs,
        "activeConnections": nodes_online,
        "nodeCount": nodes_online,
        "avgBlockFinalizationTime": intervalo_medio,
        "currentReward": current_reward,
    }


# ===========================
# FAUCETCHAIN L1 V3 MOCK STATE
# ===========================
STAKED_DAPPS = [
    {"name": "Merit Faucet L1", "staked": 100000},
    {"name": "CryptoDrop L2", "staked": 25000}
]

@app.get("/api/epoch/status")
async def get_epoch_status():
    """Estado REAL da epoch horária (fix B5) — antes era um mock estático.

    Mantém o campo `isActive` consumido pelo frontend (Faucet, NetworkStatus,
    BlockViewer) e expõe os dados reais da quota/hiato.
    """
    conn = get_db_connection()
    c = conn.cursor()
    now_ts = int(datetime.now().timestamp())
    epoch_id, tokens_mined, is_depleted = get_hourly_epoch_state(c, now_ts)
    conn.commit()  # persiste o CREATE TABLE lazy, se ocorreu
    conn.close()
    return {
        "isActive": not is_depleted,
        "epochId": epoch_id,
        "currentQuota": TOKENS_PER_HOUR,
        "claimed": round(tokens_mined, 6),
        "remaining": round(max(0.0, TOKENS_PER_HOUR - tokens_mined), 6),
        "isDepleted": is_depleted,
        "timeRemaining": (epoch_id + 1) * EPOCH_DURATION - now_ts
    }

def _apy_do_cofre(c) -> float:
    """Quanto o cofre pagaria num ano, sobre o que esta travado nele hoje.

    Roda a mesma conta de `_distribute_staking_epoch` sem escrever nada: cada
    posicao leva o menor entre a fatia do pool e o seu teto, e a soma de uma
    epoch vira ano. Com o cofre pequeno quem manda e o teto por posicao; com o
    cofre grande manda o pool, e o numero cai sozinho conforme mais gente entra
    -- que e o comportamento honesto de um pool fixo, e o motivo de isto nao
    poder ser uma constante.
    """
    try:
        linhas = c.execute(
            "SELECT deposit_amount, tier FROM staking_positions WHERE is_spent = 0"
        ).fetchall()
    except sqlite3.OperationalError:
        return 0.0
    pesos = [(r["deposit_amount"], r["deposit_amount"] * TIER_CONFIG[r["tier"]]["weight"])
             for r in linhas if r["tier"] in TIER_CONFIG and r["deposit_amount"] > 0]
    total_peso = sum(w for _, w in pesos)
    deposito = sum(d for d, _ in pesos)
    if total_peso <= 0 or deposito <= 0:
        return 0.0
    por_epoch = sum(min(STAKING_EPOCH_POOL * (w / total_peso), w * STAKING_MAX_RATE)
                    for _, w in pesos)
    return por_epoch * ((365 * 24 * 3600) / EPOCH_DURATION) / deposito * 100


@app.get("/api/vault/yield")
async def get_vault_yield():
    try:
        treasury_info = await get_user_balance(TREASURY_ADDRESS)
        circulating = await get_total_circulating_supply()
        
        conn = get_db_connection()
        c = conn.cursor()
        
        # Calculate Total Staked
        total_staked = 0
        try:
            c.execute("SELECT SUM(deposit_amount) FROM staking_positions WHERE is_spent = 0")
            res = c.fetchone()[0]
            total_staked = res if res else 0
        except Exception:
            pass
            
        # Era o saldo do pool de mineradores, "como proxy": a tela chamava de
        # queimado um dinheiro que existe e esta la. A unica queima real e a
        # parte de cada booster comprado que e destruida (cyberdrip_boosters).
        try:
            total_burned = c.execute(
                "SELECT COALESCE(SUM(burned), 0) FROM cyberdrip_boosters").fetchone()[0]
        except sqlite3.OperationalError:
            total_burned = 0.0
        
        # APY do que o cofre realmente paga, e nao um numero plausivel.
        #
        # A formula anterior era min(45, max(5, (100000 / total_staked) * 10)),
        # inventada: nenhum termo dela aparecia no pagamento de ninguem. Com o
        # pool fixo o retorno virou calculavel, entao passa a ser calculado.
        #
        # None quando nao ha nada travado: ai nao existe APY, e a tela tem de
        # dizer isso em vez de mostrar um numero.
        apy = _apy_do_cofre(c) if total_staked > 0 else None

        conn.close()
        

        return {
            "totalExternalValue": treasury_info["total_claim"],
            "yieldGenerated": treasury_info["incoming_total"],
            "circulatingSupply": circulating,
            "totalBurned": total_burned,
            "stakingApy": round(apy, 1) if apy is not None else None,
            "assets": [
                {"symbol": "TREASURY_CLAIM", "amount": treasury_info["total_claim"]}
            ]
        }
    except Exception as e:
        print(f"Vault yield error: {e}")
        # Sem dado e None, que a tela escreve como "sem dados". Antes voltavam
        # zeros e um APY de 14,5% que nenhuma conta produziu.
        return {
            "totalExternalValue": None,
            "yieldGenerated": None,
            "circulatingSupply": None,
            "totalBurned": None,
            "stakingApy": None,
            "assets": []
        }

@app.get("/api/tokenomics/distribution")
async def get_tokenomics_distribution():
    conn = get_db_connection()
    c = conn.cursor()
    
    # PoC Extracted
    c.execute("SELECT SUM(amount) FROM user_claims")
    res = c.fetchone()
    poc_extracted = res[0] if res and res[0] else 0.0
    
    # PoW + PoS Extracted
    c.execute("SELECT SUM(reward_amount) FROM mining_rewards")
    res = c.fetchone()
    node_extracted = res[0] if res and res[0] else 0.0
    
    conn.close()
    
    treasury_info = await get_user_balance(TREASURY_ADDRESS)
    treasury_extracted = treasury_info["total_claim"]
    
    return {
        "poc": {
            "extracted": poc_extracted,
            "limit": 19800000,
            "label": "Proof of Claim (PoC)"
        },
        "mining": {
            "extracted": node_extracted,
            "limit": 59400000,
            "label": "Node Rewards (PoW + PoS)"
        },
        "treasury": {
            "extracted": treasury_extracted,
            "limit": 19800000,
            "label": "Ecosystem Treasury"
        }
    }

@app.get("/api/faucets/staked")
async def get_staked_dapps():
    return {"dapps": STAKED_DAPPS}

class ClaimRequest(BaseModel):
    user_address: str
    amount: Optional[ValorFinito] = None  # ignorado: o valor vem de current_claim_reward()
    block_height: int
    tx_hash: str
    source_platform: Optional[str] = 'WEB3'
    # fix B6: assinatura da ação (obrigatória para carteiras Web3)
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None
    # Fase B: Claim Proof (Proof of Claim) — obrigatório para todos
    poc_nonce: Optional[int] = None
    poc_epoch_id: Optional[int] = None
    poc_parent_hash: Optional[str] = None


@app.get("/api/poc/challenge")
async def get_poc_challenge():
    """Desafio do Proof of Claim: o browser resolve um nonce tal que
    keccak256(POC_MESSAGE) tenha `difficultyBits` bits iniciais em zero."""
    conn = get_db_connection()
    c = conn.cursor()
    now_ts = int(datetime.now().timestamp())
    tip_height, tip_hash, _ = get_chain_tip(c)
    bits = current_difficulty_bits(c, now_ts)
    conn.commit()  # persiste o CREATE TABLE lazy da epoch horária, se ocorreu
    conn.close()
    return {
        "chainId": CHAIN_ID,
        "epochId": now_ts // EPOCH_DURATION,
        "parentHash": tip_hash,
        "tipHeight": tip_height,
        "difficultyBits": bits,
        "messageTemplate": f"{POC_MESSAGE_PREFIX}|{CHAIN_ID}|<epochId>|<parentHash>|<userAddress>|<nonce>"
    }


async def get_total_circulating_supply():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT SUM(amount) FROM user_claims")
    claims = c.fetchone()[0] or 0.0
    c.execute("SELECT SUM(reward_amount) FROM mining_rewards")
    mining = c.fetchone()[0] or 0.0
    conn.close()
    return claims + mining

@app.post("/api/claim")
async def submit_claim(req: ClaimRequest, request: Request, x_session_token: Optional[str] = Header(None)):
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    addr_lower = req.user_address.strip().lower()

    # ── Autenticação da ação (fix B6) ──
    # A mensagem assinada é a mesma que o Faucet.tsx constrói no clique.
    require_action_signature(
        addr_lower,
        settlement.claim_message(addr_lower, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    conn = get_db_connection()
    c = conn.cursor()

    # ── Proof of Claim (Fase B): o clique tem que vir com trabalho provado ──
    # Vale para TODAS as contas (inclusive demo): é anti-bot, não identidade.
    try:
        poc_hash = verify_claim_proof(
            c, addr_lower, req.poc_epoch_id, req.poc_parent_hash,
            req.poc_nonce, int(datetime.now().timestamp())
        )
    except HTTPException:
        conn.close()
        raise

    # Fazenda de carteiras: a prova encarece o clique, mas não impede criar
    # endereços novos. O teto por IP é a segunda camada (tests/bot_quota_attack.py).
    if not claim_ip_allowed(client_ip, addr_lower, int(datetime.now().timestamp())):
        conn.close()
        audit_log("IP_WALLET_CAP", client_ip, {"address": addr_lower, "cap": CLAIM_IP_HOURLY_WALLETS})
        raise HTTPException(
            status_code=429,
            detail=f"This IP has already claimed for {CLAIM_IP_HOURLY_WALLETS} wallets this hour."
        )

    # Cooldown check
    c.execute('''
        SELECT MAX(timestamp) FROM (
            SELECT timestamp FROM user_claims WHERE user_address = ?
            UNION ALL
            SELECT timestamp FROM pending_claims WHERE user_address = ?
        )
    ''', (addr_lower, addr_lower))
    row = c.fetchone()
    last_claim_ts = row[0] if row else None
    
    current_ts = int(datetime.now().timestamp())
    
    if last_claim_ts is not None and current_ts - last_claim_ts < 3600:
        conn.close()
        raise HTTPException(status_code=429, detail="This wallet claimed less than an hour ago. Try again later.")

    # Fraud detection: check recent claim patterns
    if HAS_FRAUD_DETECTOR and _fraud_detector:
        c.execute("SELECT amount, timestamp FROM user_claims WHERE user_address = ? ORDER BY timestamp DESC LIMIT 20", (addr_lower,))
        recent_claims = [{"amount": r[0], "timestamp": r[1], "gasPrice": 0} for r in c.fetchall()]
        if len(recent_claims) >= 3 and _fraud_detector.has_impossible_cadence(recent_claims):
            conn.close()
            audit_log("FRAUD_DETECTED", client_ip, {"address": addr_lower, "pattern": "cadence"})
            # A mensagem diz o que foi visto. A anterior -- "Sentinel flagged
            # this pattern" -- nomeava o guarda e nao o motivo, e saia para
            # usuario legitimo nenhum entender: ate 21/10/2026 ela disparava
            # por uniformidade do PREMIO, que quem clica nao escolhe.
            raise HTTPException(
                status_code=403,
                detail=("Two of your recent claims arrived closer together than the cooldown "
                        "allows. Nothing was lost; try again after the next hour."))

    amount = current_claim_reward(c)
    c.execute('''
        INSERT INTO pending_claims (user_address, amount, timestamp, tx_hash, block_height, status, source_platform, poc_nonce, poc_hash)
        VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)
    ''', (addr_lower, amount, current_ts, req.tx_hash, req.block_height, req.source_platform, req.poc_nonce, poc_hash))
    conn.commit()
    conn.close()

    audit_log("CLAIM_SUBMITTED", client_ip, {"address": addr_lower, "amount": amount, "tx_hash": req.tx_hash})
    await manager.broadcast({"type": "CLAIM_SUBMITTED", "data": {"address": addr_lower[:10] + "...", "amount": amount, "timestamp": current_ts}})
    return {"status": "pending", "tx_hash": req.tx_hash, "amount": amount, "timestamp": current_ts}

@app.get("/api/claim/status/{tx_hash}")
async def get_claim_status(tx_hash: str):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT status FROM pending_claims WHERE tx_hash = ?", (tx_hash,))
    row = c.fetchone()
    if row:
        status = row[0]
        conn.close()
        return {"tx_hash": tx_hash, "status": status}
    
    # Check if confirmed
    c.execute("SELECT 1 FROM user_claims WHERE tx_hash = ?", (tx_hash,))
    row = c.fetchone()
    conn.close()
    if row:
         return {"tx_hash": tx_hash, "status": "confirmed"}
         
    raise HTTPException(status_code=404, detail="Claim not found")

class ExploreRequest(BaseModel):
    miner_address: str
    node_id: str = None

@app.post("/api/mining/explore")
async def mining_explore(req: ExploreRequest, request: Request,
                         x_node_token: Optional[str] = Header(None)):
    """
    Miner exploring the network. Grabs 1 pending claim to validate.
    If no pending claims, returns immediately (uptime rewarded by epoch scheduler).
    """
    require_node_token(req.node_id, x_node_token)
    if not within_rate("mining", req.node_id, MINING_HOURLY_PER_NODE):
        raise HTTPException(status_code=429, detail="Too many calls from this node this hour.")
    node_id = req.node_id or 'unknown'
    now_ts = _time.time()

    # Rate limit per node_id
    last_call = explore_last_call.get(node_id, 0)
    if now_ts - last_call < EXPLORE_MIN_INTERVAL:
        raise HTTPException(status_code=429, detail=f"Explore rate limited. Wait {EXPLORE_MIN_INTERVAL}s between calls.")
    explore_last_call[node_id] = now_ts

    conn = get_db_connection()
    c = conn.cursor()
    miner_addr = req.miner_address.strip().lower()
    current_ts = int(datetime.now().timestamp())
    
    c.execute("SELECT * FROM pending_claims WHERE status = 'pending' ORDER BY timestamp ASC LIMIT ?", (MAX_CLAIMS_PER_BLOCK,))
    pendings = [dict(r) for r in c.fetchall()]
    # Saques e transferencias tambem pedem bloco: sem isto, um movimento
    # esperava o proximo claim, e sem claim nao entrava em raiz nenhuma.
    c.execute("SELECT MIN(timestamp) FROM transactions WHERE block_height = 0")
    oldest_movement = c.fetchone()[0]

    if pendings or oldest_movement is not None:
        try:
            # ── Sorteio do selador (Fase B-3): PoS ponderado por stake ──
            # A rodada é o tip atual; a semente (keccak do parent_hash) é
            # determinística e verificável. Se o chamador não é o sorteado,
            # não sela nada nesta rodada.
            tip_height, tip_hash, _tip_parent = get_chain_tip(c)
            sealer = select_block_sealer(c, tip_hash, current_ts)
            waiting = current_ts - (pendings[0]["timestamp"] if pendings else int(oldest_movement))
            if sealer is not None and sealer != miner_addr and waiting < SEALER_GRACE_SECONDS:
                conn.close()
                return {
                    "explored": False,
                    "miner_fee": 0,
                    "sealer": sealer,
                    "grace_left": SEALER_GRACE_SECONDS - waiting,
                    "message": (
                        f"Rodada do selador {sealer[:10]}... (sorteio ponderado por stake). "
                        f"Livre para qualquer nó em {SEALER_GRACE_SECONDS - waiting}s."
                    ),
                }
            if sealer is not None and sealer != miner_addr:
                # The grace ran out. Sealing anyway is the liveness escape, and it
                # is worth an audit line: a sealer that keeps missing its turn is
                # either gone or a problem.
                audit_log("SEALER_GRACE_EXPIRED", request.client.host, {
                    "elected": sealer, "sealed_by": miner_addr, "waited": waiting,
                })

            # ── Seleção FIFO dos claims que entram no bloco ──
            # Por claim: hard cap (B4) rejeita permanentemente; quota horária
            # (B5) interrompe a seleção (hiato) preservando a ordem FIFO.
            total_minted = get_total_minted(c)
            epoch_id_hr, tokens_mined_hr, depleted_hr = get_hourly_epoch_state(c, current_ts)

            accepted = []
            accepted_sum = 0.0
            quota_blocked = False
            for p in pendings:
                if total_minted + accepted_sum + p['amount'] > MAX_SUPPLY:
                    c.execute("UPDATE pending_claims SET status = 'rejected_max_supply' WHERE id = ?", (p['id'],))
                    audit_log("MAX_SUPPLY_REACHED", request.client.host, {
                        "claim_tx": p['tx_hash'], "amount": p['amount'],
                        "total_minted": total_minted + accepted_sum, "max_supply": MAX_SUPPLY
                    })
                    continue
                if depleted_hr or tokens_mined_hr + accepted_sum + p['amount'] > TOKENS_PER_HOUR + 1e-6:
                    quota_blocked = True
                    break  # FIFO: não pula claims; o restante espera a próxima hora
                accepted.append(p)
                accepted_sum += p['amount']

            if not accepted and oldest_movement is None:
                if quota_blocked:
                    # HIATO (fix B5): nada mintado, claims continuam pendentes
                    if not depleted_hr:
                        c.execute("UPDATE hourly_epochs SET is_depleted = 1 WHERE epoch_id = ?", (epoch_id_hr,))
                        audit_log("EPOCH_DEPLETED", request.client.host, {
                            "epoch_id": epoch_id_hr, "tokens_mined": tokens_mined_hr,
                            "quota": TOKENS_PER_HOUR
                        })
                        await manager.broadcast({"type": "EPOCH_DEPLETED", "data": {
                            "epochId": epoch_id_hr, "claimed": round(tokens_mined_hr, 4)
                        }})
                    conn.commit()
                    conn.close()
                    next_epoch_in = (epoch_id_hr + 1) * EPOCH_DURATION - current_ts
                    return {
                        "explored": False,
                        "miner_fee": 0,
                        "message": (
                            f"Bloco horario esgotado ({tokens_mined_hr:.2f}/{TOKENS_PER_HOUR:.0f} $CLAIM). "
                            f"Hiato ativo — proxima epoch em {next_epoch_in}s."
                        )
                    }
                # todos rejeitados pelo hard cap
                conn.commit()
                conn.close()
                return {
                    "explored": False,
                    "miner_fee": 0,
                    "message": f"Max supply de {MAX_SUPPLY:,.0f} $CLAIM atingido. Claims rejeitados."
                }

            # ── Selagem do bloco (Fase B-2): header com Merkle root dos claims ──
            import hashlib

            new_block_height = tip_height + 1
            parent_hash = tip_hash
            # Movimentos esperando bloco, os mais antigos primeiro. A altura 0 e
            # o genesis, que nao tem transacao propria, entao block_height = 0
            # so marca o que ainda nao foi selado.
            c.execute("SELECT hash, from_address, to_address, value, tx_type FROM transactions "
                      "WHERE block_height = 0 ORDER BY timestamp, hash LIMIT ?",
                      (MAX_MOVEMENTS_PER_BLOCK,))
            movements = c.fetchall()
            fee_hash = lambda p: "0x" + hashlib.sha256(f"{p['tx_hash']}_miner_{miner_addr}".encode()).hexdigest()
            if LEAF_V2_FROM and new_block_height >= LEAF_V2_FROM:
                import reconcile as books
                zero = '0x0000000000000000000000000000000000000000'
                leaves = [books.leaf_v2(m[4], m[0], m[1], m[2], m[3]) for m in movements]
                for p in accepted:
                    leaves.append(books.leaf_v2("CLAIM", p['tx_hash'], zero, p['user_address'], p['amount'] * 0.80))
                    leaves.append(books.leaf_v2("MINING_FEE", fee_hash(p), zero, miner_addr, p['amount'] * 0.20))
                if new_block_height == LEAF_V2_FROM:
                    c.execute("SELECT tx_hash, user_address, amount, block_height FROM user_claims")
                    old_claims = [tuple(r) for r in c.fetchall()]
                    c.execute("SELECT epoch_id, wallet_address, reward_amount, tx_hash FROM mining_rewards")
                    old_mining = [tuple(r) for r in c.fetchall()]
                    try:
                        c.execute("SELECT epoch_id, staker_address, reward_amount, tx_hash FROM staking_rewards")
                        old_staking = [tuple(r) for r in c.fetchall()]
                    except sqlite3.OperationalError:
                        old_staking = []
                    leaves.append("CHECKPOINT|" + claims_merkle_root(books.checkpoint_leaves(
                        old_claims, old_mining, old_staking, LEAF_V2_FROM)))
                merkle_root = claims_merkle_root(leaves)
            else:
                merkle_root = claims_merkle_root(
                    [p['tx_hash'] for p in accepted]
                    + [movement_leaf(m[0], m[1], m[2], m[3]) for m in movements])

            block_data = f"{new_block_height}{parent_hash}{miner_addr}{current_ts}{merkle_root}".encode()
            block_hash = "0x" + hashlib.sha256(block_data).hexdigest()

            total_miner_fee = 0.0

            c.execute('''
                INSERT INTO blocks (height, hash, parent_hash, validator, tx_count, timestamp, gas_used, gas_limit, reward, merkle_root)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (new_block_height, block_hash, parent_hash, miner_addr, 2 * len(accepted) + len(movements),
                  current_ts, 21000 * len(accepted), 30000000, 0.0, merkle_root))
            if movements:
                c.executemany("UPDATE transactions SET block_height = ? WHERE hash = ? AND block_height = 0",
                              [(new_block_height, m[0]) for m in movements])

            # Sequential epoch_id (um por bloco selado)
            c.execute("SELECT COALESCE(MAX(epoch_id), 0) + 1 FROM mining_rewards")
            epoch_id = c.fetchone()[0]

            for p in accepted:
                # Split reward: 80% to user, 20% to miner
                user_reward = p['amount'] * 0.80
                miner_fee = p['amount'] * 0.20
                total_miner_fee += miner_fee

                # The claim's own timestamp, not the moment it was sealed. A block
                # carries up to MAX_CLAIMS_PER_BLOCK of them, so sealing time gave
                # every claim in a block the same instant -- and the Sybil detector
                # reads these intervals to decide whether somebody is claiming too
                # fast. Two claims in one block looked like two claims in zero
                # seconds, which is a pattern no honest user can avoid producing.
                # When the claim landed is already recorded, in block_height.
                c.execute('''
                    INSERT INTO user_claims (user_address, amount, timestamp, tx_hash, block_height, source_platform)
                    VALUES (?, ?, ?, ?, ?, ?)
                ''', (p['user_address'], user_reward, p['timestamp'], p['tx_hash'], new_block_height, p.get('source_platform', 'WEB3')))

                c.execute('''
                    INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type, source_platform)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (p['tx_hash'], new_block_height, '0x0000000000000000000000000000000000000000', p['user_address'], user_reward, 0, current_ts, 'CLAIM', p.get('source_platform', 'WEB3')))

                miner_tx_hash = fee_hash(p)
                c.execute('''
                    INSERT INTO mining_rewards (epoch_id, wallet_address, node_id, reward_amount, uptime_share, distributed_at, tx_hash)
                    VALUES (?, ?, ?, ?, 0.0, ?, ?)
                ''', (epoch_id, miner_addr, node_id, miner_fee, current_ts, miner_tx_hash))

                c.execute('''
                    INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type, source_platform)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (miner_tx_hash, new_block_height, '0x0000000000000000000000000000000000000000', miner_addr, miner_fee, 0, current_ts, 'MINING_FEE', 'WEB3'))

                c.execute("DELETE FROM pending_claims WHERE id = ?", (p['id'],))

            # Recompensa do bloco = soma das taxas do selador
            c.execute("UPDATE blocks SET reward = ? WHERE height = ?", (total_miner_fee, new_block_height))
            c.execute("UPDATE active_miners SET total_earned = total_earned + ? WHERE node_id = ?", (total_miner_fee, node_id))

            # Contabiliza a emissão na quota da epoch horária (fix B5)
            record_epoch_mint(c, epoch_id_hr, accepted_sum)

            conn.commit()
            conn.close()
            audit_log("BLOCK_SEALED", request.client.host, {
                "miner": miner_addr, "height": new_block_height, "claims": len(accepted),
                "movements": len(movements),
                "merkle_root": merkle_root, "total_fee": total_miner_fee
            })
            await manager.broadcast({"type": "BLOCK_MINED", "data": {
                "height": new_block_height, "miner": miner_addr[:10] + "...",
                "fee": total_miner_fee, "claims": len(accepted),
                "merkleRoot": merkle_root, "timestamp": current_ts
            }})
            return {
                "explored": True,
                "block_height": new_block_height,
                "merkle_root": merkle_root,
                "claims_processed": [p['tx_hash'] for p in accepted],
                "claim_processed": accepted[0]['tx_hash'] if accepted else None,  # compat com clientes antigos
                "miner_fee": total_miner_fee,
                "movements_sealed": len(movements),
                "message": f"Bloco #{new_block_height} selado com {len(accepted)} claim(s) e {len(movements)} movimento(s)."
            }
        except Exception as e:
            conn.close()
            raise HTTPException(status_code=400, detail=str(e))
    else:
        # No pending claims — uptime is rewarded by epoch scheduler, not here
        conn.close()
        return {
            "explored": False,
            "miner_fee": 0,
            "message": "No pending claims. Uptime tracked via heartbeat."
        }

@app.get("/api/user/{address}/claims")
def get_user_claims(address: str):
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT * FROM user_claims WHERE user_address = ? ORDER BY timestamp DESC", (address.strip().lower(),))
        rows = c.fetchall()
        conn.close()
        return [dict(row) for row in rows]
    except Exception as e:
        raise falha_interna(e)


# ===========================
# UTXO STAKING VAULT (Mock)
# ===========================

# Pool de rendimento por epoch, repartido entre as posicoes abertas.
#
# 200 e o que cabe: a quota da rede e de TOKENS_PER_HOUR (2.000), a mineracao
# leva ate 1.695 e os claims dos usuarios disputam o resto. Um pool maior aqui
# sairia do bolso de quem reivindica na torneira, que e a razao da rede existir.
STAKING_EPOCH_POOL = 200.0

# Teto por posicao, por epoch, por unidade de peso.
#
# O pool sozinho resolve a baleia e cria o problema inverso: com o cofre quase
# vazio, uma posicao de 3.000 levaria os 200 inteiros -- 6,67% por hora. Isso e
# limitado, e portanto nao esvazia o supply, mas continua sendo transferencia
# grande por deposito pequeno, e na tela parece pior que a taxa que estamos
# tirando. O que o pool nao paga simplesmente nao e emitido.
#
# 1,25 bp por unidade de peso poe o tier de 7 dias (peso 8) em 0,1%/hora e o de
# 1 hora (peso 1) em 0,0125%/hora, preservando a ordem dos tiers. O pool volta a
# ser o limite que aperta quando o cofre passa de ~400.000 presos.
STAKING_MAX_RATE = 0.000125

# `weight` e a fatia do pool por $CLAIM preso; `yield_bp` fica so para ler
# posicoes abertas antes do pool existir.
#
# Os pesos sobem com o tempo de lock porque antes eles desciam: 0,5% em 1h sao
# 0,5000%/h, 2% em 24h sao 0,0825%/h e 10% em 7 dias sao 0,0567%/h. O tier mais
# curto pagava 8,8x mais por hora de dinheiro preso que o mais longo, e travar
# por uma semana era a pior escolha possivel em qualquer cenario.
TIER_CONFIG = {
    0: {"duration_seconds": 3600,    "yield_bp": 50,   "weight": 1, "label": "1 Hora"},
    1: {"duration_seconds": 86400,   "yield_bp": 200,  "weight": 3, "label": "24 Horas"},
    2: {"duration_seconds": 604800,  "yield_bp": 1000, "weight": 8, "label": "7 Dias"},
}


def _peso_aberto(c) -> float:
    """Soma de deposito x peso de tudo que esta aberto agora."""
    try:
        linhas = c.execute(
            "SELECT deposit_amount, tier FROM staking_positions WHERE is_spent = 0"
        ).fetchall()
    except sqlite3.OperationalError:
        return 0.0
    return sum(r["deposit_amount"] * TIER_CONFIG[r["tier"]]["weight"]
               for r in linhas if r["tier"] in TIER_CONFIG)


def _estimativa(c, amount: float, tier_id: int):
    """(por epoch, ao longo do lock) que `amount` renderia entrando agora.

    Estimativa, e a tela tem de chamar assim. Com pool fixo o retorno depende
    de quem mais esta dentro; prometer taxa seria voltar ao que isto conserta.
    """
    tier = TIER_CONFIG[tier_id]
    peso = amount * tier["weight"]
    total = _peso_aberto(c) + peso
    if total <= 0 or peso <= 0:
        return 0.0, 0.0
    por_epoch = min(STAKING_EPOCH_POOL * (peso / total), peso * STAKING_MAX_RATE)
    epochs = max(1, tier["duration_seconds"] // EPOCH_DURATION)
    return round(por_epoch, 6), round(por_epoch * epochs, 6)

def init_staking_positions_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS staking_positions (
            token_id INTEGER PRIMARY KEY AUTOINCREMENT,
            staker_address TEXT NOT NULL,
            deposit_amount REAL NOT NULL,
            deposit_timestamp INTEGER NOT NULL,
            lock_duration INTEGER NOT NULL,
            yield_basis_points INTEGER NOT NULL,
            tier INTEGER NOT NULL,
            is_spent INTEGER DEFAULT 0,
            spent_timestamp INTEGER DEFAULT NULL,
            yield_paid REAL DEFAULT 0,
            accrued_yield REAL DEFAULT 0
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS staking_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            epoch_id INTEGER NOT NULL,
            token_id INTEGER NOT NULL,
            staker_address TEXT NOT NULL,
            reward_amount REAL NOT NULL,
            weight_share REAL NOT NULL,
            distributed_at INTEGER NOT NULL,
            tx_hash TEXT
        )
    ''')
    conn.commit()
    conn.close()


def _migrar_staking():
    """accrued_yield em bancos que nasceram antes do pool."""
    conn = get_db_connection()
    try:
        colunas = {r[1] for r in conn.execute("PRAGMA table_info(staking_positions)")}
        if colunas and "accrued_yield" not in colunas:
            conn.execute("ALTER TABLE staking_positions ADD COLUMN accrued_yield REAL DEFAULT 0")
            conn.commit()
        # O hash da linha STAKE_YIELD que sela cada rendimento.
        colunas = {r[1] for r in conn.execute("PRAGMA table_info(staking_rewards)")}
        if colunas and "tx_hash" not in colunas:
            conn.execute("ALTER TABLE staking_rewards ADD COLUMN tx_hash TEXT")
            conn.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()

# Ensure table is created on startup
@app.on_event("startup")
async def startup_staking():
    try:
        init_staking_positions_table()
        _migrar_staking()
    except Exception as e:
        print(f"⚠️ Failed to init staking_positions table: {e}")

# Pseudo-address that holds staked $CLAIM in the transactions ledger.
STAKING_VAULT_ADDRESS = "0x537461b696e675661756c740000000000000000"

class StakeRequest(BaseModel):
    staker_address: str
    amount: ValorFinito
    tier: int
    # fix B6: assinatura da ação (obrigatória para carteiras Web3)
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

class UnstakeRequest(BaseModel):
    staker_address: str
    token_id: int
    # fix B6: assinatura da ação (obrigatória para carteiras Web3)
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

@app.get("/api/staking/positions/{address}")
async def get_staking_positions(address: str):
    """Get all UTXO staking positions for a user."""
    try:
        conn = get_db_connection()
        c = conn.cursor()
        c.execute(
            "SELECT * FROM staking_positions WHERE staker_address = ? ORDER BY deposit_timestamp DESC",
            (address.strip().lower(),)
        )
        rows = c.fetchall()
        conn.close()

        import time as _time
        now = int(_time.time())
        positions = []
        for row in rows:
            r = dict(row)
            unlock_time = r["deposit_timestamp"] + r["lock_duration"]
            r["unlock_time"] = unlock_time
            r["is_unlocked"] = now >= unlock_time
            # O que as epochs ja renderam a esta posicao. E fato, nao estimativa:
            # foi rateado, esta gravado em staking_rewards e ja conta no supply.
            # Antes era deposito x taxa do tier, que prometia o que o cofre
            # nao tinha obrigacao nenhuma de pagar.
            r["accrued_yield"] = round(r.get("accrued_yield") or 0.0, 6)
            r["time_remaining"] = max(0, unlock_time - now)
            r["progress_pct"] = min(100, round((now - r["deposit_timestamp"]) / max(1, r["lock_duration"]) * 100, 1))
            positions.append(r)
        return positions
    except Exception as e:
        raise falha_interna(e)


@app.post("/api/staking/stake")
async def create_stake(req: StakeRequest, request: Request, x_session_token: Optional[str] = Header(None)):
    """Create a new UTXO staking position.

    CRITICAL: This operation MUST debit the staker's balance atomically.
    Failure to do so allows infinite staking without consuming $CLAIM,
    which would break the consensus economy and the total supply integrity.
    """
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    if req.tier not in TIER_CONFIG:
        raise HTTPException(status_code=400, detail="Unknown tier. Use 0, 1 or 2.")
    if req.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount deve ser > 0")

    # A position larger than the whole token is nonsense, and saying so here is
    # free. The balance check below already covers it — but that check did not
    # always exist, and while it did not, this table took 777,877,877 $CLAIM
    # from an account that had ever earned 6.26. Two independent reasons to
    # refuse cost one line and would have stopped it at the door.
    if req.amount > MAX_SUPPLY:
        raise HTTPException(
            status_code=400,
            detail=f"Amount acima do supply total ({MAX_SUPPLY:,.0f} $CLAIM).",
        )

    staker_lower = req.staker_address.strip().lower()

    # ── STEP 0: Autenticação da ação (fix B6) ──────────────────────────────
    # Mensagem canônica: amount com 6 casas (toFixed(6) no frontend).
    require_action_signature(
        staker_lower,
        settlement.stake_message(staker_lower, req.amount, req.tier, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    # ── STEP 1: Verify the user has sufficient balance BEFORE staking ──────
    balance_info = await get_user_balance(staker_lower)
    available = balance_info["total_claim"]
    if available < req.amount:
        raise HTTPException(
            status_code=400,
            detail=f"Not enough balance. Available: {available:.4f} $CLAIM, asked for: {req.amount:.4f} $CLAIM."
        )

    tier = TIER_CONFIG[req.tier]
    current_ts = int(datetime.now().timestamp())

    # ── STEP 2: Atomically debit balance + create staking position ─────────
    conn = get_db_connection()
    c = conn.cursor()
    estimativa_epoch, estimativa_lock = _estimativa(c, req.amount, req.tier)
    try:
        # Debit: record as an outgoing transaction from staker to a
        # virtual "STAKING_VAULT" address so the balance formula
        # (claims + mining + yield + incoming - outgoing) reflects the lock.
        stake_tx_hash = "0x" + keccak256(
            (staker_lower + "stake" + str(req.amount) + str(current_ts)).encode()
        ).hex()

        # Typed so the wallet can say "stake" instead of "send". The balance
        # filters only exclude the mint mirrors (CLAIM, MINING_FEE, UPTIME,
        # STAKE_YIELD), so this still counts.
        c.execute('''
            INSERT INTO transactions
                (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type)
            VALUES (?, 0, ?, ?, ?, 0, ?, 'STAKE')
        ''', (stake_tx_hash, staker_lower, STAKING_VAULT_ADDRESS, req.amount, current_ts))

        # Create the staking UTXO position
        c.execute('''
            INSERT INTO staking_positions
                (staker_address, deposit_amount, deposit_timestamp, lock_duration,
                 yield_basis_points, tier)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            staker_lower,
            req.amount,
            current_ts,
            tier["duration_seconds"],
            tier["yield_bp"],
            req.tier
        ))
        token_id = c.lastrowid
        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise falha_interna(e)
    finally:
        conn.close()

    audit_log("STAKE_CREATED", client_ip, {
        "address": staker_lower, "amount": req.amount,
        "tier": req.tier, "token_id": token_id,
        "tx_hash": stake_tx_hash, "balance_before": available
    })
    await manager.broadcast({"type": "STAKE_ACTION", "data": {"action": "stake", "address": staker_lower[:10] + "...", "amount": req.amount, "tier": req.tier, "timestamp": current_ts}})
    return {
        "status": "success",
        "token_id": token_id,
        "tier_label": tier["label"],
        "unlock_time": current_ts + tier["duration_seconds"],
        # Estimativa pelo cofre de agora, nao taxa garantida: o rendimento
        # sai de um pool fixo e cai quando mais gente entra.
        "estimated_yield": estimativa_lock,
        "estimated_per_epoch": estimativa_epoch,
        "balance_debited": req.amount,
        "tx_hash": stake_tx_hash
    }


@app.post("/api/staking/unstake")
async def unstake_position(req: UnstakeRequest, x_session_token: Optional[str] = Header(None)):
    """Spend (burn) a UTXO staking position and credit principal + yield back.

    CRITICAL: After spending the UTXO, the principal AND yield MUST be credited
    back as an incoming transfer so the user's balance is restored correctly.
    Without this, tokens would be permanently lost on unstake.
    """
    staker_lower = req.staker_address.strip().lower()

    # ── Autenticação da ação (fix B6) ──
    require_action_signature(
        staker_lower,
        settlement.unstake_message(staker_lower, req.token_id, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT * FROM staking_positions WHERE token_id = ? AND staker_address = ?",
        (req.token_id, staker_lower)
    )
    row = c.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="No such position.")

    pos = dict(row)
    if pos["is_spent"]:
        conn.close()
        raise HTTPException(status_code=400, detail="That position was already spent.")

    current_ts = int(datetime.now().timestamp())
    unlock_time = pos["deposit_timestamp"] + pos["lock_duration"]
    if current_ts < unlock_time:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Still locked. It unlocks in {unlock_time - current_ts}s.")

    # O que as epochs renderam a esta posicao, e nada alem disso.
    #
    # Antes era deposito x taxa do tier, calculado aqui e emitido na hora. Isso
    # nao e recompensa, e emissao proporcional ao deposito: quem tivesse 400.000
    # $CLAIM presos emitia 2.000/hora sozinho -- a emissao programada da rede
    # inteira -- e nenhum teto olhava, porque este caminho nunca chamou
    # record_epoch_mint nem entrava em get_total_minted.
    yield_paid = round(pos.get("accrued_yield") or 0.0, 6)
    payout = round(pos["deposit_amount"] + yield_paid, 6)

    # A position written before the balance check existed can be larger than the
    # token. Paying it out would mint past MAX_SUPPLY from a row nobody audited,
    # so the payout is refused and the position is left for a human to look at.
    if payout > MAX_SUPPLY:
        conn.close()
        audit_log("UNSTAKE_ABOVE_SUPPLY", "-", {
            "token_id": req.token_id, "staker": staker_lower, "payout": payout,
        })
        raise HTTPException(
            status_code=400,
            detail="This position is larger than the total supply and cannot be paid.",
        )

    # ── STEP 1: Mark UTXO as spent ──────────────────────────────────────────
    try:
        c.execute('''
            UPDATE staking_positions
            SET is_spent = 1, spent_timestamp = ?, yield_paid = ?
            WHERE token_id = ?
        ''', (current_ts, yield_paid, req.token_id))

        # ── STEP 2: Credit principal + yield back as incoming transaction ────
        # The vault sends back to the staker: this restores balance via
        # the (incoming - outgoing) calculation in get_user_balance.
        unstake_tx_hash = "0x" + keccak256(
            (staker_lower + "unstake" + str(req.token_id) + str(current_ts)).encode()
        ).hex()

        c.execute('''
            INSERT INTO transactions
                (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type)
            VALUES (?, 0, ?, ?, ?, 0, ?, 'UNSTAKE')
        ''', (unstake_tx_hash, STAKING_VAULT_ADDRESS, staker_lower, payout, current_ts))

        conn.commit()
    except Exception as e:
        conn.rollback()
        conn.close()
        raise HTTPException(status_code=500, detail=f"Could not close the stake: {e}")
    finally:
        conn.close()

    audit_log("STAKE_WITHDRAWN", "system", {
        "address": staker_lower, "token_id": req.token_id,
        "principal": pos["deposit_amount"], "yield_paid": yield_paid,
        "total_payout": payout, "tx_hash": unstake_tx_hash
    })

    return {
        "status": "success",
        "token_id": req.token_id,
        "principal": pos["deposit_amount"],
        "yield_paid": yield_paid,
        "total_payout": payout,
        "tx_hash": unstake_tx_hash
    }


@app.get("/api/staking/stats")
async def get_staking_stats():
    """Global staking vault statistics."""
    try:
        conn = get_db_connection()
        c = conn.cursor()

        c.execute("SELECT COALESCE(SUM(deposit_amount), 0) FROM staking_positions WHERE is_spent = 0")
        total_locked = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM staking_positions WHERE is_spent = 0")
        active_count = c.fetchone()[0]

        c.execute("SELECT COALESCE(SUM(yield_paid), 0) FROM staking_positions WHERE is_spent = 1")
        total_yield = c.fetchone()[0]

        peso_total = _peso_aberto(c)
        # Por 1.000 $CLAIM entrando agora: e o que a tela pode dizer sem mentir.
        por_mil = {str(k): _estimativa(c, 1000.0, k)[0] for k in TIER_CONFIG}

        c.execute("SELECT COUNT(*) FROM staking_positions WHERE is_spent = 1")
        spent_count = c.fetchone()[0]

        conn.close()

        return {
            "totalLocked": round(total_locked, 4),
            "activePositions": active_count,
            "totalYieldPaid": round(total_yield, 4),
            "spentPositions": spent_count,
            "epochPool": STAKING_EPOCH_POOL,
            "maxRatePerWeight": STAKING_MAX_RATE,
            "totalWeight": round(peso_total, 4),
            "estimatedPerEpochPer1000": por_mil,
            "tiers": {str(k): v for k, v in TIER_CONFIG.items()}
        }
    except Exception as e:
        raise falha_interna(e)

# [REMOVIDA] /api/vault/yield duplicada. O FastAPI serve a primeira rota que
# casa, entao esta nunca rodou -- e devolvia `"apy": 12.5`, marcado no proprio
# codigo como "Mock simulated APY". Uma rota morta com numero inventado e pior
# que qualquer das duas sozinha: quem a lesse acreditaria estar lendo producao.

# ===========================
# COMMUNITY BOUNTY BOARD
# ===========================

def init_bounties_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS bounties (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator_address TEXT NOT NULL,
            hunter_address TEXT DEFAULT NULL,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            reward REAL NOT NULL,
            created_at INTEGER NOT NULL,
            deadline INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'OPEN',
            completed_at INTEGER DEFAULT NULL
        )
    ''')
    # Ate 06/11/2026 a criacao nao debitava nada (SEC-013). locked=1 marca as
    # que travaram saldo de verdade; so essas pagam ao aprovar e devolvem ao
    # cancelar. As antigas ficam com 0 e nao viram dinheiro do nada.
    cols = {r[1] for r in c.execute("PRAGMA table_info(bounties)")}
    if "locked" not in cols:
        c.execute("ALTER TABLE bounties ADD COLUMN locked INTEGER NOT NULL DEFAULT 0")
    conn.commit()
    conn.close()


# O saldo gastavel do usuario: o mesmo livro que a loja de boosters debita.
FAUCET_INTERNAL_WALLET = "0x84da71247cbfb0737a9112de1f10dae9823fc298"


def _debitar_interno(c, wallet: str, valor: float) -> bool:
    """Debita so se houver saldo; o teste e a escrita sao um UPDATE so."""
    c.execute(
        "UPDATE microclaims_ledger SET virtual_balance = virtual_balance - ? "
        "WHERE faucet_wallet = ? AND user_wallet = ? AND virtual_balance >= ?",
        (valor, FAUCET_INTERNAL_WALLET, wallet, valor))
    return c.rowcount == 1


def _creditar_interno(c, wallet: str, valor: float, ts: int):
    c.execute(
        "INSERT INTO microclaims_ledger (faucet_wallet, user_wallet, virtual_balance, created_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(faucet_wallet, user_wallet) "
        "DO UPDATE SET virtual_balance = virtual_balance + excluded.virtual_balance",
        (FAUCET_INTERNAL_WALLET, wallet, valor, ts))

# A cada 5s a fila e drenada; a reserva e conferida a cada 60s, porque ela
# custa uma leitura de saldo e nao muda de segundo em segundo.
WEBHOOK_TICK = int(os.getenv("WEBHOOK_TICK_SECONDS", "5"))
WEBHOOK_RESERVA_A_CADA = 12


async def _laco_webhooks():
    """Entrega o que esta na fila e observa a reserva da parceira.

    Vive separado dos handlers de proposito: o envio tem timeout de 10s e
    reentregas de ate 12 horas, e nada disso pode acontecer dentro de um
    request de saque.
    """
    import httpx

    voltas = 0
    async with httpx.AsyncClient() as cliente:
        while True:
            await asyncio.sleep(WEBHOOK_TICK)
            if not webhooks.configurado():
                continue
            try:
                conn = get_db_connection()
                try:
                    await webhooks.drenar(conn, cliente)
                finally:
                    conn.close()
                voltas += 1
                if voltas % WEBHOOK_RESERVA_A_CADA == 0:
                    await _conferir_reserva_da_parceira()
            except Exception as e:
                audit_logger.warning("Laco de webhooks tropecou: %r", e)


# Saldo de relayer muda devagar; cinco minutos chega e sobra. O alarme roda
# sempre, inclusive sem webhook configurado: ficar sem SOL e problema nosso,
# nao da parceira.
RELAYER_CHECK_SECONDS = int(os.getenv("RELAYER_CHECK_SECONDS", "300"))


async def _laco_relayer():
    while True:
        await asyncio.sleep(RELAYER_CHECK_SECONDS)
        try:
            # A leitura toca a rede, entao sai da thread do loop de eventos.
            await asyncio.to_thread(conferir_saldo_do_relayer)
        except Exception as e:
            audit_logger.warning("Alarme do relayer tropecou: %r", e)


@app.on_event("startup")
async def startup_spend_columns():
    try:
        _migrar_historico_para_compras()
    except Exception as e:
        print(f"\u26a0\ufe0f Failed to migrate microclaims_history: {e}")


@app.on_event("startup")
async def startup_relayer_alarm():
    try:
        conn = get_db_connection()
        # Um estado por alarme, e so o ULTIMO avisado. E o que separa alarme de
        # ruido: sem isto a mesma linha sai a cada verificacao, e quem le
        # aprende a ignorar justamente a linha que importa.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS alert_state (
                alert_key  TEXT PRIMARY KEY,
                state      TEXT NOT NULL,
                changed_at INTEGER NOT NULL
            )
        ''')
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"\u26a0\ufe0f Failed to init alert tables: {e}")
        return
    asyncio.create_task(_laco_relayer())


@app.on_event("startup")
async def startup_webhooks():
    try:
        conn = get_db_connection()
        webhooks.criar_tabelas(conn)
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"\u26a0\ufe0f Failed to init webhook tables: {e}")
        return
    if webhooks.configurado():
        asyncio.create_task(_laco_webhooks())
        print(f"\U0001f4ec Webhooks para {webhooks.torneira() or '(torneira nao definida)'} "
              f"-> {webhooks.url()}")


@app.on_event("startup")
async def startup_bounties():
    try:
        init_bounties_table()
    except Exception as e:
        print(f"⚠️ Failed to init bounties table: {e}")


class CreateBountyRequest(BaseModel):
    creator_address: str
    title: str
    description: str = ""
    reward: ValorFinito
    duration_hours: int = 24
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

class ClaimBountyRequest(BaseModel):
    hunter_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

class ApproveBountyRequest(BaseModel):
    creator_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


@app.post("/api/bounties/create")
async def create_bounty(req: CreateBountyRequest, request: Request,
                        x_session_token: Optional[str] = Header(None)):
    """Create a new bounty, locking CLAIM as reward."""
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    if req.reward <= 0:
        raise HTTPException(status_code=400, detail="Recompensa deve ser > 0")
    if not req.title.strip():
        raise HTTPException(status_code=400, detail="A title is required.")
    if req.duration_hours < 1:
        raise HTTPException(status_code=400, detail="The shortest duration is one hour.")

    # Depois das validacoes porque o titulo e a recompensa entram na frase
    # assinada: quem assina ve o que esta comprometendo.
    creator_lower = req.creator_address.strip().lower()
    require_action_signature(
        creator_lower,
        settlement.bounty_create_message(creator_lower, req.title.strip(), req.reward,
                                         CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    current_ts = int(datetime.now().timestamp())
    deadline = current_ts + (req.duration_hours * 3600)

    conn = get_db_connection()
    c = conn.cursor()
    if not _debitar_interno(c, creator_lower, req.reward):
        conn.close()
        raise HTTPException(status_code=400,
                            detail=f"Not enough balance to lock {req.reward} CLAIM.")
    c.execute('''
        INSERT INTO bounties (creator_address, title, description, reward, created_at, deadline, status, locked)
        VALUES (?, ?, ?, ?, ?, ?, 'OPEN', 1)
    ''', (
        creator_lower,
        sanitize_input(req.title),
        sanitize_input(req.description),
        req.reward,
        current_ts,
        deadline
    ))
    bounty_id = c.lastrowid
    conn.commit()
    conn.close()

    return {
        "status": "success",
        "bounty_id": bounty_id,
        "deadline": deadline,
        "reward": req.reward
    }


@app.get("/api/bounties/list")
def list_bounties(status: Optional[str] = None, limit: int = 50):
    """List bounties, optionally filtered by status."""
    conn = get_db_connection()
    c = conn.cursor()

    if status:
        c.execute("SELECT * FROM bounties WHERE status = ? ORDER BY created_at DESC LIMIT ?", (status.upper(), limit))
    else:
        c.execute("SELECT * FROM bounties ORDER BY created_at DESC LIMIT ?", (limit,))

    rows = c.fetchall()
    conn.close()

    current_ts = int(datetime.now().timestamp())
    result = []
    for row in rows:
        r = dict(row)
        r["is_expired"] = current_ts > r["deadline"]
        r["time_remaining"] = max(0, r["deadline"] - current_ts)
        result.append(r)

    return result


@app.post("/api/bounties/{bounty_id}/claim")
async def claim_bounty(bounty_id: int, req: ClaimBountyRequest,
                       x_session_token: Optional[str] = Header(None)):
    """Hunter claims (accepts) a bounty.

    The hunter address came from the body and was written down unchecked, so
    anybody could put anybody's name on a bounty.
    """
    hunter_lower = req.hunter_address.strip().lower()
    require_action_signature(
        hunter_lower,
        settlement.bounty_claim_message(hunter_lower, bounty_id, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM bounties WHERE id = ?", (bounty_id,))
    row = c.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="No such bounty.")

    bounty = dict(row)
    if bounty["status"] != "OPEN":
        conn.close()
        raise HTTPException(status_code=400, detail="That bounty is not open.")

    current_ts = int(datetime.now().timestamp())
    if current_ts > bounty["deadline"]:
        conn.close()
        raise HTTPException(status_code=400, detail="Bounty expirada")

    if req.hunter_address.strip().lower() == bounty["creator_address"]:
        conn.close()
        raise HTTPException(status_code=400, detail="The creator cannot apply to their own bounty.")

    c.execute(
        "UPDATE bounties SET hunter_address = ?, status = 'CLAIMED' WHERE id = ?",
        (req.hunter_address.strip().lower(), bounty_id)
    )
    conn.commit()
    conn.close()

    return {"status": "success", "bounty_id": bounty_id, "hunter": req.hunter_address}


@app.post("/api/bounties/{bounty_id}/approve")
async def approve_bounty(bounty_id: int, req: ApproveBountyRequest,
                         x_session_token: Optional[str] = Header(None)):
    """Creator approves the hunter's work and releases the reward.

    The check below compares the creator address in the request against the one
    on the bounty -- which proved nothing, because both came from the caller
    once they knew the address. The signature is what makes that comparison
    mean something.
    """
    creator_lower = req.creator_address.strip().lower()
    require_action_signature(
        creator_lower,
        settlement.bounty_approve_message(creator_lower, bounty_id, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM bounties WHERE id = ?", (bounty_id,))
    row = c.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="No such bounty.")

    bounty = dict(row)
    if req.creator_address.strip().lower() != bounty["creator_address"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Apenas o criador pode aprovar")
    if bounty["status"] != "CLAIMED":
        conn.close()
        raise HTTPException(status_code=400, detail="That bounty is not under review.")

    current_ts = int(datetime.now().timestamp())
    # O status na condicao faz a troca valer uma vez so, mesmo com dois
    # pedidos ao mesmo tempo.
    c.execute(
        "UPDATE bounties SET status = 'COMPLETED', completed_at = ? WHERE id = ? AND status = 'CLAIMED'",
        (current_ts, bounty_id)
    )
    if c.rowcount != 1:
        conn.close()
        raise HTTPException(status_code=400, detail="That bounty is not under review.")
    pago = bounty["reward"] if bounty.get("locked") else 0
    if pago:
        _creditar_interno(c, bounty["hunter_address"], pago, current_ts)
    conn.commit()
    conn.close()

    return {
        "status": "success",
        "bounty_id": bounty_id,
        "reward_paid": pago,
        "hunter": bounty["hunter_address"]
    }


@app.post("/api/bounties/{bounty_id}/cancel")
async def cancel_bounty(bounty_id: int, req: ApproveBountyRequest,
                        x_session_token: Optional[str] = Header(None)):
    """Creator cancels an expired bounty and reclaims the reward."""
    creator_lower = req.creator_address.strip().lower()
    require_action_signature(
        creator_lower,
        settlement.bounty_cancel_message(creator_lower, bounty_id, CHAIN_ID,
                                         req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM bounties WHERE id = ?", (bounty_id,))
    row = c.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="No such bounty.")

    bounty = dict(row)
    if req.creator_address.strip().lower() != bounty["creator_address"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Apenas o criador pode cancelar")

    current_ts = int(datetime.now().timestamp())
    is_open = bounty["status"] == "OPEN"
    is_claimed_expired = bounty["status"] == "CLAIMED" and current_ts > bounty["deadline"]

    if not (is_open or is_claimed_expired):
        conn.close()
        raise HTTPException(status_code=400, detail="A bounty in this state cannot be cancelled.")

    c.execute(
        "UPDATE bounties SET status = 'CANCELLED', completed_at = ? WHERE id = ? AND status = ?",
        (current_ts, bounty_id, bounty["status"])
    )
    if c.rowcount != 1:
        conn.close()
        raise HTTPException(status_code=400, detail="A bounty in this state cannot be cancelled.")
    devolvido = bounty["reward"] if bounty.get("locked") else 0
    if devolvido:
        _creditar_interno(c, bounty["creator_address"], devolvido, current_ts)
    conn.commit()
    conn.close()

    return {
        "status": "success",
        "bounty_id": bounty_id,
        "refund": devolvido
    }


@app.get("/api/bounties/user/{address}")
async def get_user_bounties(address: str):
    """Get all bounties created by or assigned to a user."""
    conn = get_db_connection()
    c = conn.cursor()
    addr = address.strip().lower()
    c.execute(
        "SELECT * FROM bounties WHERE creator_address = ? OR hunter_address = ? ORDER BY created_at DESC",
        (addr, addr)
    )
    rows = c.fetchall()
    conn.close()

    current_ts = int(datetime.now().timestamp())
    result = []
    for row in rows:
        r = dict(row)
        r["is_expired"] = current_ts > r["deadline"]
        r["time_remaining"] = max(0, r["deadline"] - current_ts)
        r["role"] = "creator" if r["creator_address"] == addr else "hunter"
        result.append(r)

    return result


@app.get("/api/bounties/stats")
async def get_bounty_stats():
    """Global bounty board statistics."""
    try:
        conn = get_db_connection()
        c = conn.cursor()

        c.execute("SELECT COUNT(*) FROM bounties")
        total = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM bounties WHERE status = 'OPEN'")
        open_count = c.fetchone()[0]

        c.execute("SELECT COUNT(*) FROM bounties WHERE status = 'COMPLETED'")
        completed = c.fetchone()[0]

        c.execute("SELECT COALESCE(SUM(reward), 0) FROM bounties WHERE status IN ('OPEN', 'CLAIMED') AND locked = 1")
        locked_rewards = c.fetchone()[0]

        c.execute("SELECT COALESCE(SUM(reward), 0) FROM bounties WHERE status = 'COMPLETED' AND locked = 1")
        paid_rewards = c.fetchone()[0]

        conn.close()

        return {
            "totalBounties": total,
            "openBounties": open_count,
            "completedBounties": completed,
            "lockedRewards": round(locked_rewards, 4),
            "paidRewards": round(paid_rewards, 4)
        }
    except Exception as e:
        raise falha_interna(e)


# ===========================
# MINING NETWORK — AUTO-CLAIM
# ===========================

MINING_CONFIG = {
    "heartbeat_interval": 30,       # seconds between heartbeats
    "heartbeat_timeout": 90,        # seconds before node is considered offline
    "min_heartbeat_gap": 10,        # rate limit: min seconds between heartbeats
    "max_nodes_per_wallet": 3,      # anti-Sybil: max nodes per wallet
    "epoch_reward": 1695.0,         # CLAIM distributed per epoch (28.25/min * 60)
    "epoch_duration": 3600,         # 1 hour in seconds
}

def init_mining_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS active_miners (
            node_id TEXT PRIMARY KEY,
            wallet_address TEXT NOT NULL,
            node_name TEXT DEFAULT 'unnamed',
            registered_at INTEGER NOT NULL,
            last_heartbeat INTEGER NOT NULL,
            total_uptime_seconds INTEGER DEFAULT 0,
            epoch_uptime_seconds INTEGER DEFAULT 0,
            total_earned REAL DEFAULT 0,
            epochs_active INTEGER DEFAULT 0,
            is_online INTEGER DEFAULT 1,
            cpu_load REAL DEFAULT 0,
            memory_free REAL DEFAULT 0,
            version TEXT DEFAULT '1.0.0',
            -- Issued at registration, returned once. Without it, heartbeat,
            -- disconnect and explore accepted any node_id at all: anyone could
            -- inflate or zero another miner's uptime share, and that share is
            -- what divides the epoch's reward.
            node_token TEXT
        )
    ''')
    # node_token entrou no CREATE acima e ninguem escreveu esta migracao, entao
    # todo banco que ja existia continuou sem a coluna -- e o no morria em
    # "no such column: node_token" no proprio registro. Passou despercebido
    # porque nenhum no rodou entre a mudanca e agora.
    try:
        c.execute("ALTER TABLE active_miners ADD COLUMN node_token TEXT")
    except sqlite3.OperationalError:
        pass  # coluna ja existe
    c.execute('''
        CREATE TABLE IF NOT EXISTS mining_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            epoch_id INTEGER NOT NULL,
            wallet_address TEXT NOT NULL,
            node_id TEXT NOT NULL,
            reward_amount REAL NOT NULL,
            uptime_share REAL NOT NULL,
            distributed_at INTEGER NOT NULL
        )
    ''')
    # A linha de transactions que sela esta recompensa. Sem ela, a conferencia
    # A so pareava a taxa do selador por carteira e valor, e uma recompensa de
    # uptime do mesmo tamanho podia ocupar o lugar dela. Linhas antigas ficam
    # NULL e seguem pareadas do jeito antigo.
    try:
        c.execute("ALTER TABLE mining_rewards ADD COLUMN tx_hash TEXT")
    except sqlite3.OperationalError:
        pass  # coluna ja existe
    conn.commit()
    conn.close()

@app.on_event("startup")
async def startup_mining():
    try:
        init_mining_table()
    except Exception as e:
        print(f"⚠️ Failed to init mining tables: {e}")
    # Launch automatic epoch reward distribution scheduler
    asyncio.create_task(epoch_scheduler())
    print(f"⏰ Epoch scheduler started — auto-distribute every {MINING_CONFIG['epoch_duration']}s")


class MiningRegisterRequest(BaseModel):
    wallet_address: str
    node_id: str
    node_name: str = "unnamed"
    version: str = "1.0.0"

class HeartbeatRequest(BaseModel):
    node_id: str
    wallet_address: str
    uptime_seconds: int = 0
    cpu_load: float = 0.0
    memory_free: float = 0.0

class DisconnectRequest(BaseModel):
    node_id: str
    wallet_address: str


def require_node_token(node_id: str, token: Optional[str]) -> str:
    """The wallet behind a node, proved by the token it got at registration.

    A node_id is not a secret: it rides in every heartbeat and shows up in the
    public miner list. The token is what separates the node itself from anybody
    who has seen one.
    """
    if not token:
        raise HTTPException(
            status_code=401,
            detail=("This node has to send the token it was given when it "
                    "registered, in X-Node-Token."),
        )
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT wallet_address, node_token FROM active_miners WHERE node_id = ?",
              (node_id,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Unknown node")
    if not row["node_token"]:
        raise HTTPException(
            status_code=401,
            detail=("This node registered before tokens existed. Register again "
                    "to get one."),
        )
    if not hmac.compare_digest(_hash_token(token), row["node_token"]):
        raise HTTPException(status_code=401, detail="That token is not this node's.")
    return row["wallet_address"]


def miner_payout_address(given: str) -> str:
    """Onde a recompensa de um no cai.

    Um endereco Solana passa pela mesma resolucao da torneira parceira: em
    minusculas, base58 vira uma conta que nenhuma carteira alcanca, e a
    recompensa ficava presa la. Qualquer outra coisa segue como sempre foi.
    """
    s = (given or "").strip()
    try:
        settlement.decode_pubkey(s)
    except ValueError:
        return s.lower()
    return faucet_user_address(s)


@app.post("/api/mining/register")
async def register_miner(req: MiningRegisterRequest, request: Request,
                        x_node_token: Optional[str] = Header(None)):
    """Register a new mining node on the network."""
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    wallet = miner_payout_address(req.wallet_address)
    conn = get_db_connection()
    c = conn.cursor()

    # Check max nodes per wallet
    c.execute(
        "SELECT COUNT(*) FROM active_miners WHERE wallet_address = ?",
        (wallet,)
    )
    node_count = c.fetchone()[0]
    if node_count >= MINING_CONFIG["max_nodes_per_wallet"]:
        conn.close()
        raise HTTPException(status_code=400, detail=f"A wallet may run at most {MINING_CONFIG['max_nodes_per_wallet']} nodes.")

    # Check if node_id already exists
    c.execute("SELECT node_id FROM active_miners WHERE node_id = ?", (req.node_id,))
    row = c.fetchone()
    if row:
        # Reconnect existing node.
        #
        # The wallet is updated here, and it was not before. A node id lives in a
        # file next to the miner, so a machine that changes its payout address
        # reconnects under the same id — and used to keep paying whoever was
        # registered first. It said "reconnected" and mined for a stranger.
        current_ts = int(datetime.now().timestamp())
        c.execute("SELECT wallet_address, node_token FROM active_miners WHERE node_id = ?",
                  (req.node_id,))
        prev_row = c.fetchone()
        previous, existing_token = prev_row[0], prev_row[1]

        # A node id is not a secret, and this branch repoints where the node is
        # paid. Without the token, knowing somebody's node id was enough to
        # take over their miner's earnings.
        if existing_token:
            if not x_node_token or not hmac.compare_digest(_hash_token(x_node_token), existing_token):
                conn.close()
                raise HTTPException(
                    status_code=401,
                    detail=("That node id is taken. Reconnecting to it needs the "
                            "token it was issued (X-Node-Token)."),
                )
            issued_token = x_node_token
        else:
            # Registered before tokens existed: issue one now rather than lock
            # the miner out of its own node.
            issued_token = generate_api_key()
            c.execute("UPDATE active_miners SET node_token = ? WHERE node_id = ?",
                      (_hash_token(issued_token), req.node_id))

        if previous != wallet:
            # Uptime earned for the old address does not follow the node to the
            # new one: the epoch pays for presence, and that presence was theirs.
            audit_log("MINER_WALLET_CHANGED", "-", {
                "node_id": req.node_id, "from": previous, "to": wallet,
            })
            c.execute(
                "UPDATE active_miners SET wallet_address = ?, epoch_uptime_seconds = 0 "
                "WHERE node_id = ?",
                (wallet, req.node_id),
            )
        c.execute(
            "UPDATE active_miners SET is_online = 1, last_heartbeat = ?, version = ? WHERE node_id = ?",
            (current_ts, req.version, req.node_id)
        )
        conn.commit()
        conn.close()
        return {"status": "reconnected", "node_id": req.node_id,
                "wallet_address": wallet, "node_token": issued_token}

    # Daqui para baixo cria no NOVO, e so este caminho tem teto por IP.
    #
    # O registro nao prova posse da carteira: nao ha assinatura, e o teto de nos
    # por carteira nao impede gerar carteiras. Assinar tambem nao resolveria o
    # Sybil -- quem inventa as carteiras assina por todas elas -- entao o que
    # serve e encarecer o volume, que e o que um teto por IP faz.
    #
    # A reconexao fica de fora de proposito: o no chama /register a cada start,
    # com cinco tentativas, e um teto aqui trancaria o dono reiniciando o
    # proprio minerador. Aquele caminho ja exige o node_token.
    #
    # Nao fecha quem tem muitos IPs. Fecha o registro em massa de um ponto so,
    # que e o ataque barato. O resto pede barreira economica -- stake ou convite
    # -- e isso e decisao de produto, nao correcao.
    if not within_rate("mining_register", client_ip, MINING_REGISTER_HOURLY_PER_IP):
        conn.close()
        raise HTTPException(
            status_code=429,
            detail=("Too many new nodes registered from this address. Reconnecting "
                    "an existing node is not affected; wait before creating another."),
        )

    current_ts = int(datetime.now().timestamp())
    # Returned once, here. Every later call from this node carries it.
    issued_token = generate_api_key()
    c.execute('''
        INSERT INTO active_miners (node_id, wallet_address, node_name, registered_at, last_heartbeat, is_online, version, node_token)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
    ''', (req.node_id, wallet, req.node_name, current_ts, current_ts, req.version, _hash_token(issued_token)))
    conn.commit()
    conn.close()

    return {
        "status": "registered",
        "node_id": req.node_id,
        "wallet": wallet,
        "node_token": issued_token,
        "config": {
            "heartbeat_interval": MINING_CONFIG["heartbeat_interval"],
            "epoch_duration": MINING_CONFIG["epoch_duration"],
            "epoch_reward": MINING_CONFIG["epoch_reward"]
        }
    }


@app.post("/api/mining/heartbeat")
async def mining_heartbeat(req: HeartbeatRequest,
                           x_node_token: Optional[str] = Header(None)):
    """Process a heartbeat from a mining node — proof of presence."""
    require_node_token(req.node_id, x_node_token)
    if not within_rate("mining", req.node_id, MINING_HOURLY_PER_NODE):
        raise HTTPException(status_code=429, detail="Too many calls from this node this hour.")
    conn = get_db_connection()
    c = conn.cursor()

    c.execute("SELECT * FROM active_miners WHERE node_id = ?", (req.node_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="This node is not registered. Call /api/mining/register first.")

    node = dict(row)
    current_ts = int(datetime.now().timestamp())

    # Rate limit: min gap between heartbeats
    time_since_last = current_ts - node["last_heartbeat"]
    if time_since_last < MINING_CONFIG["min_heartbeat_gap"]:
        conn.close()
        raise HTTPException(status_code=429, detail=f"Too fast: leave {MINING_CONFIG['min_heartbeat_gap']}s between heartbeats.")

    # Calculate uptime gained since last heartbeat (capped at timeout)
    uptime_gained = min(time_since_last, MINING_CONFIG["heartbeat_timeout"])

    c.execute('''
        UPDATE active_miners SET
            last_heartbeat = ?,
            is_online = 1,
            total_uptime_seconds = total_uptime_seconds + ?,
            epoch_uptime_seconds = epoch_uptime_seconds + ?,
            cpu_load = ?,
            memory_free = ?
        WHERE node_id = ?
    ''', (current_ts, uptime_gained, uptime_gained, req.cpu_load, req.memory_free, req.node_id))
    conn.commit()

    # Fetch updated data
    c.execute("SELECT total_uptime_seconds, epoch_uptime_seconds, total_earned, epochs_active FROM active_miners WHERE node_id = ?", (req.node_id,))
    updated = dict(c.fetchone())
    conn.close()

    await manager.broadcast({"type": "MINER_HEARTBEAT", "data": {"node_id": req.node_id[:12], "uptime_gained": uptime_gained, "timestamp": current_ts}})
    return {
        "status": "alive",
        "node_id": req.node_id,
        "uptime_gained": uptime_gained,
        "total_uptime": updated["total_uptime_seconds"],
        "epoch_uptime": updated["epoch_uptime_seconds"],
        "total_earned": updated["total_earned"],
        "epochs_active": updated["epochs_active"],
        "next_heartbeat_in": MINING_CONFIG["heartbeat_interval"]
    }


@app.post("/api/mining/disconnect")
async def disconnect_miner(req: DisconnectRequest,
                           x_node_token: Optional[str] = Header(None)):
    """Gracefully disconnect a mining node."""
    require_node_token(req.node_id, x_node_token)
    if not within_rate("mining", req.node_id, MINING_HOURLY_PER_NODE):
        raise HTTPException(status_code=429, detail="Too many calls from this node this hour.")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("UPDATE active_miners SET is_online = 0 WHERE node_id = ? AND wallet_address = ?",
              (req.node_id, miner_payout_address(req.wallet_address)))
    conn.commit()
    conn.close()
    return {"status": "disconnected", "node_id": req.node_id}


@app.get("/api/mining/sealer")
async def sealer_state():
    """Quem sela o proximo bloco, com que peso, e o que ha para selar.

    Existe porque a tela nao devia adivinhar nada disto. O sorteio e uma funcao
    do hash do pai e do stake ativo; quem quiser conferir refaz a conta com
    estes mesmos numeros. E a fila -- `pending` -- e a pergunta que ninguem
    fazia: eleger um selador para uma fila vazia e cerimonia, e a tela precisa
    poder dizer isso.
    """
    conn = get_db_connection()
    c = conn.cursor()
    now = int(_time.time())
    try:
        height, tip, _parent = get_chain_tip(c)
        c.execute("SELECT timestamp FROM blocks WHERE height = ?", (height,))
        row = c.fetchone()
        last_block_at = row[0] if row else None

        timeout = MINING_CONFIG["heartbeat_timeout"]
        c.execute(
            "SELECT DISTINCT wallet_address FROM active_miners "
            "WHERE is_online = 1 AND last_heartbeat >= ? ORDER BY wallet_address",
            (now - timeout,),
        )
        wallets = [r[0] for r in c.fetchall()]

        nodes = []
        for w in wallets:
            try:
                c.execute(
                    "SELECT COALESCE(SUM(deposit_amount), 0) FROM staking_positions "
                    "WHERE staker_address = ? AND is_spent = 0", (w,))
                stake = float(c.fetchone()[0] or 0)
            except sqlite3.OperationalError:
                stake = 0.0
            nodes.append({"wallet": w, "stake": stake, "weight": sealer_weight(stake)})

        total = sum(n["weight"] for n in nodes) or 1.0
        for n in nodes:
            n["share"] = n["weight"] / total
        nodes.sort(key=lambda n: -n["weight"])

        try:
            c.execute("SELECT COUNT(*) FROM pending_claims WHERE status = 'pending'")
            pending = c.fetchone()[0]
        except sqlite3.OperationalError:
            pending = 0

        elected = select_block_sealer(c, tip, now)
    finally:
        conn.close()

    return {
        "tip": {"height": height, "hash": tip, "sealed_at": last_block_at},
        "pending_claims": pending,
        "elected": elected,
        "nodes": nodes,
        "stake_cap": SEALER_STAKE_CAP,
        # Sem nenhum no online o sorteio devolve None e qualquer chamador sela.
        # E o modo de arranque, e a tela nao deve chama-lo de consenso.
        "bootstrap": elected is None,
    }


@app.get("/api/mining/stats")
async def get_mining_stats():
    """Global mining network statistics."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())
    timeout = MINING_CONFIG["heartbeat_timeout"]

    # Mark stale nodes as offline
    c.execute("UPDATE active_miners SET is_online = 0 WHERE last_heartbeat < ?", (current_ts - timeout,))
    conn.commit()

    c.execute("SELECT COUNT(*) FROM active_miners WHERE is_online = 1")
    online = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM active_miners")
    total_registered = c.fetchone()[0]

    c.execute("SELECT COALESCE(SUM(total_earned), 0) FROM active_miners")
    total_distributed = c.fetchone()[0]

    c.execute("SELECT COALESCE(SUM(epoch_uptime_seconds), 0) FROM active_miners WHERE is_online = 1")
    total_epoch_uptime = c.fetchone()[0]

    c.execute("SELECT COALESCE(AVG(cpu_load), 0) FROM active_miners WHERE is_online = 1")
    avg_cpu = c.fetchone()[0]

    # Epoch info
    c.execute("SELECT MAX(epoch_id) FROM mining_rewards")
    row = c.fetchone()
    last_epoch = row[0] if row[0] else 0

    conn.close()

    # Estimated reward per node per hour
    reward_per_node = round(MINING_CONFIG["epoch_reward"] / max(online, 1), 4)

    return {
        "nodesOnline": online,
        "totalRegistered": total_registered,
        "totalDistributed": round(total_distributed, 4),
        "epochReward": MINING_CONFIG["epoch_reward"],
        "estimatedRewardPerNode": reward_per_node,
        "lastEpochId": last_epoch,
        "avgCpuLoad": round(avg_cpu, 2),
        "heartbeatInterval": MINING_CONFIG["heartbeat_interval"],
        "epochDuration": MINING_CONFIG["epoch_duration"]
    }


@app.get("/api/mining/leaderboard")
async def get_mining_leaderboard(limit: int = 20):
    """Top miners by total earned CLAIM."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())
    timeout = MINING_CONFIG["heartbeat_timeout"]

    c.execute('''
        SELECT wallet_address, node_name, total_uptime_seconds, total_earned, epochs_active,
               is_online, last_heartbeat, registered_at
        FROM active_miners
        ORDER BY total_earned DESC
        LIMIT ?
    ''', (limit,))
    rows = c.fetchall()
    conn.close()

    result = []
    for i, row in enumerate(rows):
        r = dict(row)
        r["rank"] = i + 1
        r["is_online"] = bool(r["is_online"] and (current_ts - r["last_heartbeat"]) < timeout)
        r["uptime_hours"] = round(r["total_uptime_seconds"] / 3600, 2)
        result.append(r)

    return result


@app.get("/api/mining/node/{address}")
async def get_node_info(address: str):
    """Get all nodes for a specific wallet address."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())
    timeout = MINING_CONFIG["heartbeat_timeout"]

    # Lista explicita, e nao SELECT *, porque active_miners carrega node_token.
    #
    # Esta rota e publica e devolvia a linha inteira: qualquer um que soubesse um
    # endereco de carteira recebia o token do no dela. Esse token e o que
    # require_node_token compara em /api/mining/heartbeat, /explore e /disconnect,
    # entao vazar equivale a entregar o no -- da para inflar uptime alheio, minerar
    # no lugar do dono e derrubar o no dele.
    #
    # Uma coluna nova em active_miners NAO entra aqui sozinha, que e o ponto: o
    # SELECT * fazia o contrario, adotava qualquer segredo que aparecesse depois.
    c.execute(
        """SELECT node_id, wallet_address, node_name, registered_at, last_heartbeat,
                  total_uptime_seconds, epoch_uptime_seconds, total_earned,
                  epochs_active, is_online, cpu_load, memory_free, version
             FROM active_miners WHERE wallet_address = ? ORDER BY registered_at DESC""",
        (miner_payout_address(address),)
    )
    rows = c.fetchall()
    conn.close()

    if not rows:
        raise HTTPException(status_code=404, detail="No node found for this wallet.")

    result = []
    for row in rows:
        r = dict(row)
        r["is_online"] = bool(r["is_online"] and (current_ts - r["last_heartbeat"]) < timeout)
        r["uptime_hours"] = round(r["total_uptime_seconds"] / 3600, 2)
        r["epoch_uptime_minutes"] = round(r["epoch_uptime_seconds"] / 60, 2)
        result.append(r)

    return result


async def _distribute_epoch():
    """Core epoch distribution logic — reusable by scheduler and manual endpoint."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())
    timeout = MINING_CONFIG["heartbeat_timeout"]

    # Get all nodes with epoch uptime > 0
    c.execute('''
        SELECT node_id, wallet_address, epoch_uptime_seconds
        FROM active_miners
        WHERE epoch_uptime_seconds > 0 AND is_online = 1 AND last_heartbeat >= ?
    ''', (current_ts - timeout,))
    active_nodes = [dict(r) for r in c.fetchall()]

    if not active_nodes:
        conn.close()
        return {"status": "no_active_miners", "distributed": 0}

    # ── Hard cap (fix B4): o pool da epoch nunca ultrapassa o supply restante ──
    # Epsilon de 1e-6 absorve resíduos de ponto flutuante das somas de mint,
    # evitando epochs fantasma que "distribuem" 0.0.
    remaining_supply = MAX_SUPPLY - get_total_minted(c)
    if remaining_supply <= 1e-6:
        conn.close()
        return {"status": "max_supply_reached", "distributed": 0}

    # A recompensa de uptime também é emissão: entra na quota global da hora,
    # como os claims. Antes ela era somada por fora e a emissão real passava
    # de TOKENS_PER_HOUR.
    epoch_id_hr, tokens_mined_hr, depleted_hr = get_hourly_epoch_state(c, current_ts)
    remaining_hour = TOKENS_PER_HOUR - tokens_mined_hr
    if depleted_hr or remaining_hour <= 1e-6:
        conn.commit()
        conn.close()
        return {"status": "hourly_quota_depleted", "distributed": 0}
    epoch_pool = min(MINING_CONFIG["epoch_reward"], remaining_supply, remaining_hour)

    # Calculate total epoch uptime
    total_epoch_uptime = sum(n["epoch_uptime_seconds"] for n in active_nodes)

    # Get new epoch ID
    c.execute("SELECT COALESCE(MAX(epoch_id), 0) + 1 FROM mining_rewards")
    epoch_id = c.fetchone()[0]

    total_paid = 0.0
    rewards = []

    for node in active_nodes:
        share = node["epoch_uptime_seconds"] / total_epoch_uptime
        # arredonda para baixo: a soma nunca passa do pool (e da quota)
        reward = math.floor(epoch_pool * share * 1e6) / 1e6
        total_paid += reward

        # Record reward. A linha UPTIME espera o proximo bloco (block_height 0)
        # e entra na raiz como movimento; no saldo ela e espelho, como a
        # MINING_FEE: quem credita e mining_rewards.
        uptime_tx_hash = "0x" + hashlib.sha256(
            f"uptime_{epoch_id}_{node['node_id']}_{node['wallet_address']}".encode()).hexdigest()
        c.execute('''
            INSERT INTO mining_rewards (epoch_id, wallet_address, node_id, reward_amount, uptime_share, distributed_at, tx_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (epoch_id, node["wallet_address"], node["node_id"], reward, round(share * 100, 2), current_ts, uptime_tx_hash))
        c.execute('''
            INSERT INTO transactions (hash, block_height, from_address, to_address, value, gas_price, timestamp, tx_type, source_platform)
            VALUES (?, 0, '0x0000000000000000000000000000000000000000', ?, ?, 0, ?, 'UPTIME', 'WEB3')
        ''', (uptime_tx_hash, node["wallet_address"], reward, current_ts))

        # Update miner stats
        c.execute('''
            UPDATE active_miners SET
                total_earned = total_earned + ?,
                epochs_active = epochs_active + 1,
                epoch_uptime_seconds = 0
            WHERE node_id = ?
        ''', (reward, node["node_id"]))

        rewards.append({
            "wallet": node["wallet_address"],
            "node_id": node["node_id"],
            "reward": reward,
            "share_pct": round(share * 100, 2)
        })

    record_epoch_mint(c, epoch_id_hr, total_paid)
    conn.commit()
    conn.close()

    return {
        "status": "distributed",
        "epoch_id": epoch_id,
        "total_distributed": round(total_paid, 4),
        "active_miners": len(active_nodes),
        "rewards": rewards
    }


async def _distribute_staking_epoch():
    """Reparte STAKING_EPOCH_POOL entre as posicoes abertas, por peso.

    Mesma forma da mineracao, pela mesma razao: com pool fixo, depositar mais
    nao emite mais, dilui os outros. O teto deixa de ser promessa e vira
    aritmetica -- `min(pool, supply restante, quota da hora)`, os mesmos tres
    freios que a mineracao ja usa, mais o record_epoch_mint que faltava.

    Roda depois da mineracao de proposito: o pool daqui e o menor e deve ser o
    primeiro a ceder quando a hora aperta.
    """
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())

    c.execute("SELECT token_id, staker_address, deposit_amount, tier "
              "FROM staking_positions WHERE is_spent = 0")
    abertas = [dict(r) for r in c.fetchall()]
    pesos = [(pos, pos["deposit_amount"] * TIER_CONFIG[pos["tier"]]["weight"])
             for pos in abertas
             if pos["tier"] in TIER_CONFIG and pos["deposit_amount"] > 0]
    total_peso = sum(w for _, w in pesos)
    if total_peso <= 0:
        conn.close()
        return {"status": "no_open_positions", "distributed": 0}

    remaining_supply = MAX_SUPPLY - get_total_minted(c)
    if remaining_supply <= 1e-6:
        conn.close()
        return {"status": "max_supply_reached", "distributed": 0}

    epoch_id_hr, tokens_mined_hr, depleted_hr = get_hourly_epoch_state(c, current_ts)
    remaining_hour = TOKENS_PER_HOUR - tokens_mined_hr
    if depleted_hr or remaining_hour <= 1e-6:
        conn.commit()
        conn.close()
        return {"status": "hourly_quota_depleted", "distributed": 0}

    pool = min(STAKING_EPOCH_POOL, remaining_supply, remaining_hour)
    c.execute("SELECT COALESCE(MAX(epoch_id), 0) + 1 FROM staking_rewards")
    epoch_id = c.fetchone()[0]

    total_pago = 0.0
    for pos, peso in pesos:
        share = peso / total_peso
        # arredonda para baixo: a soma nunca passa do pool, nem da quota
        premio = math.floor(pool * share * 1e6) / 1e6
        # Cofre quase vazio nao imprime: o que o pool nao paga nao e emitido.
        premio = min(premio, math.floor(peso * STAKING_MAX_RATE * 1e6) / 1e6)
        if premio <= 0:
            continue
        total_pago += premio
        c.execute("UPDATE staking_positions SET accrued_yield = "
                  "COALESCE(accrued_yield, 0) + ? WHERE token_id = ?",
                  (premio, pos["token_id"]))
        # A linha STAKE_YIELD espera o proximo bloco e prende o rendimento numa
        # raiz. No saldo ela e espelho: o staker so recebe no UNSTAKE.
        yield_tx_hash = "0x" + hashlib.sha256(
            f"stake_yield_{epoch_id}_{pos['token_id']}_{pos['staker_address']}".encode()).hexdigest()
        c.execute(
            "INSERT INTO staking_rewards (epoch_id, token_id, staker_address, "
            "reward_amount, weight_share, distributed_at, tx_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (epoch_id, pos["token_id"], pos["staker_address"], premio,
             round(share * 100, 4), current_ts, yield_tx_hash))
        c.execute(
            "INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
            "gas_price, timestamp, tx_type, source_platform) "
            "VALUES (?, 0, '0x0000000000000000000000000000000000000000', ?, ?, 0, ?, 'STAKE_YIELD', 'WEB3')",
            (yield_tx_hash, pos["staker_address"], premio, current_ts))

    record_epoch_mint(c, epoch_id_hr, total_pago)
    conn.commit()
    conn.close()
    return {"status": "distributed", "epoch_id": epoch_id,
            "total_distributed": round(total_pago, 6),
            "positions": len(pesos), "pool": round(pool, 6)}


async def epoch_scheduler():
    """Background task: auto-distribute epoch rewards every epoch_duration seconds."""
    epoch_duration = MINING_CONFIG["epoch_duration"]
    logging.info(f"⏰ Epoch scheduler waiting {epoch_duration}s for first epoch...")
    await asyncio.sleep(epoch_duration)
    while True:
        try:
            result = await _distribute_epoch()
            if result["status"] == "distributed":
                logging.info(
                    f"⛏️ Epoch #{result['epoch_id']} distributed: "
                    f"{result['total_distributed']} CLAIM to {result['active_miners']} miners"
                )
            else:
                logging.info(f"⛏️ Epoch skipped: {result['status']}")
        except Exception as e:
            logging.error(f"❌ Epoch distribution error: {e}")
        try:
            s = await _distribute_staking_epoch()
            if s["status"] == "distributed":
                logging.info(
                    f"🔒 Staking epoch #{s['epoch_id']}: {s['total_distributed']} CLAIM "
                    f"to {s['positions']} positions (pool {s['pool']})"
                )
            else:
                logging.info(f"🔒 Staking epoch skipped: {s['status']}")
        except Exception as e:
            logging.error(f"❌ Staking distribution error: {e}")
        await asyncio.sleep(epoch_duration)


@app.post("/api/mining/distribute-epoch")
async def distribute_epoch_rewards(x_operator_token: Optional[str] = Header(None)):
    """Manually trigger epoch distribution (also runs automatically every hour).

    An operator action, not a user one: it mints the epoch's rewards for every
    online miner. Open, it let anyone force distributions back to back and pull
    the schedule forward as far as they liked.
    """
    require_operator(x_operator_token)
    return await _distribute_epoch()


@app.get("/api/mining/rewards/{address}")
def get_mining_rewards(address: str, limit: int = 50):
    """Get reward history for a wallet."""
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        SELECT epoch_id, node_id, reward_amount, uptime_share, distributed_at
        FROM mining_rewards
        WHERE wallet_address = ?
        ORDER BY distributed_at DESC
        LIMIT ?
    ''', (miner_payout_address(address), limit))
    rows = [dict(r) for r in c.fetchall()]
    conn.close()
    return rows

# [REMOVED] Duplicate /api/mining/stats — kept the version with stale-node marking at line ~1600
# [REMOVED] Duplicate /api/mining/leaderboard — kept the version with timeout checking at line ~1650


# ===========================
# ADDRESS TRACKER / WATCHLIST
# ===========================

def init_tracked_addresses_table():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS account_nonces (
            address TEXT PRIMARY KEY,
            nonce INTEGER DEFAULT 0
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS tracked_addresses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            address TEXT NOT NULL UNIQUE,
            label TEXT DEFAULT '',
            category TEXT NOT NULL DEFAULT 'custom',
            notes TEXT DEFAULT '',
            added_at INTEGER NOT NULL,
            last_checked INTEGER DEFAULT 0,
            tx_count INTEGER DEFAULT 0,
            last_balance REAL DEFAULT 0
        )
    ''')
    conn.commit()
    conn.close()

@app.on_event("startup")
async def startup_tracker():
    try:
        init_tracked_addresses_table()
    except Exception as e:
        print(f"⚠️ Failed to init tracked_addresses table: {e}")


class AddTrackedAddressRequest(BaseModel):
    address: str
    label: str = ""
    category: str = "custom"
    notes: str = ""


@app.get("/api/tracker/addresses")
def list_tracked_addresses(category: Optional[str] = None):
    """List all tracked addresses, optionally filtered by category."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())

    if category:
        c.execute(
            "SELECT * FROM tracked_addresses WHERE category = ? ORDER BY added_at DESC",
            (category.lower(),)
        )
    else:
        c.execute("SELECT * FROM tracked_addresses ORDER BY added_at DESC")

    rows = [dict(r) for r in c.fetchall()]

    # Enrich with miner status
    for row in rows:
        addr = row["address"].lower()
        c.execute(
            "SELECT is_online, total_earned, total_uptime_seconds, node_name FROM active_miners WHERE wallet_address = ? LIMIT 1",
            (addr,)
        )
        miner = c.fetchone()
        if miner:
            m = dict(miner)
            row["is_miner"] = True
            row["miner_online"] = bool(m["is_online"])
            row["miner_earned"] = m["total_earned"]
            row["miner_uptime"] = m["total_uptime_seconds"]
            row["miner_name"] = m["node_name"]
        else:
            row["is_miner"] = False

        # Get tx count from transactions table
        c.execute(
            "SELECT COUNT(*) FROM transactions WHERE from_address = ? OR to_address = ?",
            (addr, addr)
        )
        row["tx_count"] = c.fetchone()[0]

    conn.close()
    return rows


@app.post("/api/tracker/addresses")
async def add_tracked_address(req: AddTrackedAddressRequest, request: Request):
    """Add an address to the watchlist."""
    client_ip = request.client.host
    if not check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")
    addr = req.address.strip().lower()
    if not addr.startswith("0x") or len(addr) < 10:
        raise HTTPException(status_code=400, detail="That is not a valid address.")

    category = req.category.lower().strip()
    if category not in ("user", "miner", "hub", "custom"):
        category = "custom"

    # Auto-detect miner
    conn = get_db_connection()
    c = conn.cursor()

    c.execute("SELECT node_id FROM active_miners WHERE wallet_address = ?", (addr,))
    if c.fetchone() and category == "custom":
        category = "miner"

    current_ts = int(datetime.now().timestamp())

    try:
        c.execute('''
            INSERT INTO tracked_addresses (address, label, category, notes, added_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (addr, req.label, category, req.notes, current_ts))
        conn.commit()
        new_id = c.lastrowid
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="That address is already being tracked.")

    conn.close()

    return {
        "status": "added",
        "id": new_id,
        "address": addr,
        "category": category,
        "label": req.label
    }


@app.delete("/api/tracker/addresses/{address}")
async def remove_tracked_address(address: str, request: Request):
    """Remove an address from the watchlist."""
    if not within_rate("tracker", request.client.host, TRACKER_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many watchlist changes from here this hour.")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("DELETE FROM tracked_addresses WHERE address = ?", (address.strip().lower(),))
    deleted = c.rowcount
    conn.commit()
    conn.close()

    if deleted == 0:
        raise HTTPException(status_code=404, detail="That address is not on the watchlist.")

    return {"status": "removed", "address": address.strip().lower()}


@app.get("/api/tracker/addresses/{address}/activity")
async def get_tracked_address_activity(address: str, limit: int = 30):
    """Get aggregated activity for a tracked address."""
    addr = address.strip().lower()
    conn = get_db_connection()
    c = conn.cursor()

    # Transactions
    c.execute('''
        SELECT hash, block_height, from_address, to_address, value, timestamp
        FROM transactions
        WHERE from_address = ? OR to_address = ?
        ORDER BY timestamp DESC LIMIT ?
    ''', (addr, addr, limit))
    txs = [dict(r) for r in c.fetchall()]

    # Claims
    c.execute('''
        SELECT tx_hash, amount, timestamp, block_height
        FROM user_claims
        WHERE user_address = ?
        ORDER BY timestamp DESC LIMIT ?
    ''', (addr, limit))
    claims = [dict(r) for r in c.fetchall()]

    # Mining rewards
    c.execute('''
        SELECT epoch_id, reward_amount, uptime_share, distributed_at
        FROM mining_rewards
        WHERE wallet_address = ?
        ORDER BY distributed_at DESC LIMIT ?
    ''', (addr, limit))
    rewards = [dict(r) for r in c.fetchall()]

    # Staking positions
    c.execute('''
        SELECT token_id, deposit_amount, deposit_timestamp, tier, is_spent, yield_paid
        FROM staking_positions
        WHERE staker_address = ?
        ORDER BY deposit_timestamp DESC LIMIT ?
    ''', (addr, limit))
    stakes = [dict(r) for r in c.fetchall()]

    conn.close()

    return {
        "address": addr,
        "transactions": txs,
        "claims": claims,
        "mining_rewards": rewards,
        "staking_positions": stakes,
        "total_txs": len(txs),
        "total_claims": len(claims),
        "total_mining_rewards": len(rewards)
    }


@app.get("/api/tracker/summary")
async def get_tracker_summary():
    """Category summary for all tracked addresses."""
    conn = get_db_connection()
    c = conn.cursor()

    c.execute("SELECT COUNT(*) FROM tracked_addresses")
    total = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM tracked_addresses WHERE category = 'user'")
    users = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM tracked_addresses WHERE category = 'miner'")
    miners = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM tracked_addresses WHERE category = 'hub'")
    hubs = c.fetchone()[0]

    c.execute("SELECT COUNT(*) FROM tracked_addresses WHERE category = 'custom'")
    custom = c.fetchone()[0]

    # Last activity across all tracked
    c.execute("""
        SELECT t.address, MAX(tx.timestamp) as last_ts
        FROM tracked_addresses t
        LEFT JOIN transactions tx ON tx.from_address = t.address OR tx.to_address = t.address
        GROUP BY t.address
        ORDER BY last_ts DESC LIMIT 1
    """)
    row = c.fetchone()
    last_activity = dict(row) if row else None

    conn.close()

    return {
        "total": total,
        "users": users,
        "miners": miners,
        "hubs": hubs,
        "custom": custom,
        "last_activity": last_activity
    }


_server_start_time = _time.time()

@app.get("/api/infrastructure/status")
async def get_infrastructure_status():
    """Consolidated infrastructure health endpoint for the live monitor dashboard."""
    conn = get_db_connection()
    c = conn.cursor()
    current_ts = int(datetime.now().timestamp())
    result = {}

    # --- API ---
    result["api"] = {
        "status": "online",
        "uptime_seconds": int(_time.time() - _server_start_time),
        "websocket_connections": len(manager.active_connections),
        "vector_db": "active" if kb else "inactive",
        "fraud_detector": "active" if HAS_FRAUD_DETECTOR else "inactive",
    }

    # --- Mining ---
    try:
        timeout = MINING_CONFIG.get("heartbeat_timeout", 120)
        c.execute("UPDATE active_miners SET is_online = 0 WHERE last_heartbeat < ?", (current_ts - timeout,))
        conn.commit()
        c.execute("SELECT COUNT(*) FROM active_miners WHERE is_online = 1")
        nodes_online = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM active_miners")
        nodes_total = c.fetchone()[0]
        c.execute("SELECT COALESCE(SUM(total_earned), 0) FROM active_miners")
        total_mined = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM pending_claims WHERE status = 'pending'")
        pending = c.fetchone()[0]
        c.execute("SELECT MAX(last_heartbeat) FROM active_miners WHERE is_online = 1")
        last_hb = c.fetchone()[0]
        result["mining"] = {
            "status": "online" if nodes_online > 0 else "idle",
            "nodes_online": nodes_online,
            "nodes_total": nodes_total,
            "total_mined": round(total_mined, 4),
            "pending_claims": pending,
            "last_heartbeat": last_hb or 0,
        }
    except Exception:
        result["mining"] = {"status": "error", "nodes_online": 0, "nodes_total": 0, "total_mined": 0, "pending_claims": 0, "last_heartbeat": 0}

    # --- Staking ---
    try:
        c.execute("SELECT COUNT(*), COALESCE(SUM(deposit_amount), 0) FROM staking_positions WHERE is_spent = 0")
        row = c.fetchone()
        active_positions = row[0]
        total_locked = row[1] or 0
        c.execute("SELECT MAX(deposit_timestamp) FROM staking_positions")
        last_stake = c.fetchone()[0]
        result["staking"] = {
            "status": "online" if active_positions > 0 else "idle",
            "active_positions": active_positions,
            "total_locked": round(total_locked, 4),
            "last_action": last_stake or 0,
        }
    except Exception:
        result["staking"] = {"status": "error", "active_positions": 0, "total_locked": 0, "last_action": 0}

    # --- Bounty ---
    try:
        c.execute("SELECT COUNT(*) FROM bounties WHERE status = 'OPEN'")
        open_bounties = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM bounties WHERE status = 'CLAIMED'")
        claimed = c.fetchone()[0]
        c.execute("SELECT COALESCE(SUM(reward), 0) FROM bounties WHERE status = 'COMPLETED' AND locked = 1")
        distributed = c.fetchone()[0]
        result["bounty"] = {
            "status": "online",
            "open_bounties": open_bounties,
            "claimed_pending": claimed,
            "total_distributed": round(distributed or 0, 4),
        }
    except Exception:
        result["bounty"] = {"status": "idle", "open_bounties": 0, "claimed_pending": 0, "total_distributed": 0}

    # --- Sentinel AI ---
    result["sentinel"] = {
        "status": "active" if HAS_FRAUD_DETECTOR else "disabled",
        "vector_db_docs": 0,
    }
    if kb:
        try:
            stats = kb.get_stats()
            result["sentinel"]["vector_db_docs"] = stats.get("total_documents", 0)
        except Exception:
            pass

    # --- Database ---
    try:
        c.execute("SELECT COUNT(*) FROM blocks")
        block_count = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM transactions")
        tx_count = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM user_claims")
        claims_count = c.fetchone()[0]
        db_size_bytes = os.path.getsize("blockchain.db") if os.path.exists("blockchain.db") else 0
        result["database"] = {
            "status": "online",
            "blocks": block_count,
            "transactions": tx_count,
            "claims": claims_count,
            "size_mb": round(db_size_bytes / (1024 * 1024), 1),
        }
    except Exception:
        result["database"] = {"status": "error", "blocks": 0, "transactions": 0, "claims": 0, "size_mb": 0}

    # --- WebSocket ---
    result["websocket"] = {
        "status": "online",
        "active_connections": len(manager.active_connections),
    }

    conn.close()
    result["timestamp"] = current_ts
    return result


# ===========================
# CYBERDRIP TERMINAL — GAMIFIED FAUCET ENGINE
# ===========================

def init_cyberdrip_tables():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_profiles (
            wallet TEXT PRIMARY KEY,
            total_claims INTEGER NOT NULL DEFAULT 0,
            total_earned REAL NOT NULL DEFAULT 0.0,
            streak_days INTEGER NOT NULL DEFAULT 0,
            last_claim_date TEXT,
            rank_tier INTEGER NOT NULL DEFAULT 0,
            exp REAL NOT NULL DEFAULT 0.0,
            created_at INTEGER NOT NULL
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_nfts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            nft_id TEXT NOT NULL,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            description TEXT,
            acquired_at INTEGER NOT NULL,
            UNIQUE(wallet, nft_id)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_missions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            mission_id TEXT NOT NULL,
            completed_at INTEGER NOT NULL,
            reward REAL NOT NULL,
            UNIQUE(wallet, mission_id, completed_at)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_daily_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            claim_date TEXT NOT NULL,
            claims_today INTEGER NOT NULL DEFAULT 0,
            bonus_earned REAL NOT NULL DEFAULT 0.0,
            UNIQUE(wallet, claim_date)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_boosters (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            booster_type TEXT NOT NULL,
            multiplier REAL NOT NULL DEFAULT 1.0,
            activated_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            cost REAL NOT NULL DEFAULT 0.0,
            burned REAL NOT NULL DEFAULT 0.0,
            treasury REAL NOT NULL DEFAULT 0.0
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS cyberdrip_hackgrid_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            wallet TEXT NOT NULL,
            solved INTEGER NOT NULL DEFAULT 0,
            bonus REAL NOT NULL DEFAULT 0.0,
            timestamp INTEGER NOT NULL
        )
    ''')
    conn.commit()
    conn.close()

# Init on startup
@app.on_event("startup")
async def startup_cyberdrip():
    try:
        init_cyberdrip_tables()
        print("✅ CyberDrip Terminal tables initialized")
    except Exception as e:
        print(f"⚠️ Failed to init CyberDrip tables: {e}")

RANK_TIERS = [
    {"tier": 0, "name": "ROOKIE",            "min_claims": 0,    "bonus_pct": 0},
    {"tier": 1, "name": "NETRUNNER",          "min_claims": 10,   "bonus_pct": 5},
    {"tier": 2, "name": "CIPHER",             "min_claims": 50,   "bonus_pct": 10},
    {"tier": 3, "name": "PHANTOM",            "min_claims": 150,  "bonus_pct": 15},
    {"tier": 4, "name": "ZERO_DAY",           "min_claims": 500,  "bonus_pct": 20},
    {"tier": 5, "name": "SHADOW_ARCHITECT",   "min_claims": 1000, "bonus_pct": 25},
]

MISSION_DEFS = {
    "FIRST_DRIP":   {"label": "Primeiro Drip do Dia",       "reward": 0.25, "desc": "Faça seu primeiro claim hoje"},
    "TRIPLE_TAP":   {"label": "Triple Tap",                 "reward": 0.50, "desc": "Faça 3 claims em um dia"},
    "STREAK_3":     {"label": "Streak de 3 Dias",           "reward": 1.00, "desc": "Mantenha 3 dias consecutivos"},
    "STREAK_7":     {"label": "Streak Semanal",             "reward": 3.00, "desc": "Mantenha 7 dias consecutivos"},
    "STREAK_30":    {"label": "Streak Lendário",            "reward": 15.00,"desc": "Mantenha 30 dias consecutivos"},
}

BOOSTER_CATALOG = {
    "OVERCLOCK":    {"cost": 5.0,   "duration_h": 1,   "multiplier": 2.0, "burn_pct": 0.30, "treasury_pct": 0.70, "label": "Overclock",      "desc": "Claims 2x por 1 hora"},
    "NEURAL_LINK":  {"cost": 15.0,  "duration_h": 6,   "multiplier": 2.0, "burn_pct": 0.40, "treasury_pct": 0.60, "label": "Neural Link",    "desc": "Claims 2x + Cooldown -50% por 6h"},
    "QUANTUM_SURGE":{"cost": 50.0,  "duration_h": 24,  "multiplier": 3.0, "burn_pct": 0.50, "treasury_pct": 0.50, "label": "Quantum Surge",  "desc": "Claims 3x + Mini-game 2x por 24h"},
    "DARK_PROTOCOL": {"cost": 200.0, "duration_h": 168, "multiplier": 5.0, "burn_pct": 0.50, "treasury_pct": 0.50, "label": "Dark Protocol",  "desc": "Claims 5x + Rank XP 2x por 7 dias"},
}

def _calc_rank_tier(total_claims: int) -> int:
    tier = 0
    for r in RANK_TIERS:
        if total_claims >= r["min_claims"]:
            tier = r["tier"]
    return tier

def _today_str():
    return datetime.now().strftime("%Y-%m-%d")

# --- Profile Endpoint ---

@app.get("/api/cyberdrip/profile/{wallet}")
async def get_cyberdrip_profile(wallet: str):
    wallet_lower = wallet.strip().lower()
    # Sem isso, cada tecla digitada no campo de endereço criava um perfil ("0", "0x", "0x7"...)
    if not re.fullmatch(r"0x[0-9a-f]{40}", wallet_lower):
        raise HTTPException(status_code=400, detail="Invalid wallet address")
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM cyberdrip_profiles WHERE wallet = ?", (wallet_lower,))
    row = c.fetchone()

    if not row:
        # Um GET nao grava.
        #
        # Esta rota criava o perfil e cunhava o NFT de quem ainda nao existia, e
        # e publica: gerar enderecos validos ao acaso fazia o SQLite crescer sem
        # teto, uma linha de perfil e uma de NFT por endereco inventado. O teste
        # que procura rota perigosa olha POST, PUT, PATCH e DELETE, entao nao via
        # esta. Achado do DoniJR em 10/10/2026.
        #
        # A resposta nao muda: o perfil zerado abaixo e identico ao que a linha
        # recem-criada produzia. So deixou de ser persistido. Quem reivindica de
        # verdade passa por record_cyberdrip_claim, que cria o perfil e cunha o
        # FIRST_CONTACT -- e la ha um claim por tras, nao uma visita.
        now_ts = int(_time.time())
        profile = {
            "wallet": wallet_lower,
            "total_claims": 0, "total_earned": 0.0,
            "streak_days": 0, "last_claim_date": None,
            "rank_tier": 0, "exp": 0.0, "created_at": now_ts
        }
    else:
        profile = dict(row)

    # Compute rank & exp info
    tier = _calc_rank_tier(profile["total_claims"])
    rank_info = RANK_TIERS[tier]
    exp = profile.get("exp", 0.0)
    level = int(exp // 100) + 1

    # Today's daily log
    today = _today_str()
    c.execute("SELECT claims_today, bonus_earned FROM cyberdrip_daily_log WHERE wallet = ? AND claim_date = ?",
              (wallet_lower, today))
    daily_row = c.fetchone()
    claims_today = daily_row["claims_today"] if daily_row else 0
    bonus_today = daily_row["bonus_earned"] if daily_row else 0.0

    # Completed missions today
    day_start = int(datetime.strptime(today, "%Y-%m-%d").timestamp())
    day_end = day_start + 86400
    c.execute("SELECT mission_id FROM cyberdrip_missions WHERE wallet = ? AND completed_at >= ? AND completed_at < ?",
              (wallet_lower, day_start, day_end))
    completed_missions = [r["mission_id"] for r in c.fetchall()]

    # Available missions
    missions = []
    for mid, mdef in MISSION_DEFS.items():
        completed = mid in completed_missions
        available = True
        if mid == "FIRST_DRIP" and claims_today >= 1 and not completed:
            available = True  # can complete when first claim happens
        if mid == "TRIPLE_TAP" and claims_today < 3:
            available = True
        if mid.startswith("STREAK_"):
            needed = int(mid.split("_")[1])
            available = profile["streak_days"] >= needed or completed
        missions.append({
            "id": mid,
            "label": mdef["label"],
            "desc": mdef["desc"],
            "reward": mdef["reward"],
            "completed": completed,
            "available": available
        })

    # Active boosters
    now_ts = int(_time.time())
    c.execute("SELECT * FROM cyberdrip_boosters WHERE wallet = ? AND expires_at > ?", (wallet_lower, now_ts))
    active_boosters = []
    total_multiplier = 1.0
    for b in c.fetchall():
        remaining = b["expires_at"] - now_ts
        binfo = BOOSTER_CATALOG.get(b["booster_type"], {})
        active_boosters.append({
            "type": b["booster_type"],
            "label": binfo.get("label", b["booster_type"]),
            "multiplier": b["multiplier"],
            "remaining_seconds": remaining,
            "expires_at": b["expires_at"]
        })
        total_multiplier = max(total_multiplier, b["multiplier"])

    # Next rank progress
    next_tier = min(tier + 1, len(RANK_TIERS) - 1)
    next_rank = RANK_TIERS[next_tier]
    progress_pct = 100 if tier == next_tier else round(
        (profile["total_claims"] - rank_info["min_claims"]) /
        max(1, (next_rank["min_claims"] - rank_info["min_claims"])) * 100, 1
    )

    conn.close()
    return {
        **profile,
        "level": level,
        "exp": exp,
        "next_level_exp": level * 100,
        "rank_name": rank_info["name"],
        "rank_bonus_pct": rank_info["bonus_pct"],
        "rank_progress_pct": min(progress_pct, 100),
        "next_rank_name": next_rank["name"],
        "next_rank_claims": next_rank["min_claims"],
        "claims_today": claims_today,
        "bonus_today": bonus_today,
        "missions": missions,
        "completed_missions_today": completed_missions,
        "active_boosters": active_boosters,
        "total_multiplier": total_multiplier
    }


# --- Record a claim and auto-complete missions ---

class CyberDripClaimEvent(BaseModel):
    wallet: str
    amount: float

async def record_cyberdrip_claim(req: CyberDripClaimEvent):
    """Atualiza perfil, streak e missões após cada micro-claim da faucet interna.

    Chamado só pelo servidor (/api/faucethub/internal/microclaim). Antes era uma
    rota pública que aceitava qualquer amount vindo do navegador.
    """
    wallet_lower = req.wallet.strip().lower()
    now_ts = int(_time.time())
    today = _today_str()

    conn = get_db_connection()
    c = conn.cursor()

    # Ensure profile exists
    c.execute("SELECT * FROM cyberdrip_profiles WHERE wallet = ?", (wallet_lower,))
    profile_row = c.fetchone()
    if not profile_row:
        c.execute("INSERT INTO cyberdrip_profiles (wallet, created_at) VALUES (?, ?)", (wallet_lower, now_ts))
        # O "Primeiro Contato" nasce aqui, e nao na leitura do perfil, que era
        # onde ficava: ali bastava visitar com um endereco inventado para cunhar
        # um NFT. Aqui ha um micro-claim por tras, que e o que o nome promete.
        c.execute(
            """INSERT OR IGNORE INTO cyberdrip_nfts
                   (wallet, nft_id, name, type, description, acquired_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (wallet_lower, "FIRST_CONTACT", "Primeiro Contato L2", "HOLDER",
             "O registro inicial na sub-rede gamificada.", now_ts),
        )
        conn.commit()
        c.execute("SELECT * FROM cyberdrip_profiles WHERE wallet = ?", (wallet_lower,))
        profile_row = c.fetchone()
    profile = dict(profile_row)

    # Update daily log
    c.execute("SELECT * FROM cyberdrip_daily_log WHERE wallet = ? AND claim_date = ?", (wallet_lower, today))
    daily = c.fetchone()
    if daily:
        new_count = daily["claims_today"] + 1
        c.execute("UPDATE cyberdrip_daily_log SET claims_today = ? WHERE wallet = ? AND claim_date = ?",
                  (new_count, wallet_lower, today))
    else:
        new_count = 1
        c.execute("INSERT INTO cyberdrip_daily_log (wallet, claim_date, claims_today, bonus_earned) VALUES (?, ?, 1, 0.0)",
                  (wallet_lower, today))

    # Update streak
    last_claim_date = profile["last_claim_date"]
    streak = profile["streak_days"]
    if last_claim_date:
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        if last_claim_date == yesterday:
            streak += 1  # consecutive day
        elif last_claim_date == today:
            pass  # same day, no change
        else:
            streak = 1  # streak broken, restart
    else:
        streak = 1

    new_total = profile["total_claims"] + 1
    new_earned = profile["total_earned"] + req.amount
    new_tier = _calc_rank_tier(new_total)
    new_exp = profile.get("exp", 0.0) + 10.0  # 10 EXP per claim

    c.execute("""
        UPDATE cyberdrip_profiles
        SET total_claims = ?, total_earned = ?, streak_days = ?, last_claim_date = ?, rank_tier = ?, exp = ?
        WHERE wallet = ?
    """, (new_total, new_earned, streak, today, new_tier, new_exp, wallet_lower))

    # Auto-complete missions
    completed_rewards = []
    day_start = int(datetime.strptime(today, "%Y-%m-%d").timestamp())
    day_end = day_start + 86400

    def already_completed(mid):
        c.execute("SELECT id FROM cyberdrip_missions WHERE wallet = ? AND mission_id = ? AND completed_at >= ? AND completed_at < ?",
                  (wallet_lower, mid, day_start, day_end))
        return c.fetchone() is not None

    # FIRST_DRIP: first claim today
    if new_count == 1 and not already_completed("FIRST_DRIP"):
        reward = MISSION_DEFS["FIRST_DRIP"]["reward"]
        c.execute("INSERT INTO cyberdrip_missions (wallet, mission_id, completed_at, reward) VALUES (?, ?, ?, ?)",
                  (wallet_lower, "FIRST_DRIP", now_ts, reward))
        completed_rewards.append({"mission": "FIRST_DRIP", "reward": reward})

    # TRIPLE_TAP: 3 claims today
    if new_count >= 3 and not already_completed("TRIPLE_TAP"):
        reward = MISSION_DEFS["TRIPLE_TAP"]["reward"]
        c.execute("INSERT INTO cyberdrip_missions (wallet, mission_id, completed_at, reward) VALUES (?, ?, ?, ?)",
                  (wallet_lower, "TRIPLE_TAP", now_ts, reward))
        completed_rewards.append({"mission": "TRIPLE_TAP", "reward": reward})

    # Streak missions
    for streak_key in ["STREAK_3", "STREAK_7", "STREAK_30"]:
        needed = int(streak_key.split("_")[1])
        if streak >= needed and not already_completed(streak_key):
            reward = MISSION_DEFS[streak_key]["reward"]
            c.execute("INSERT INTO cyberdrip_missions (wallet, mission_id, completed_at, reward) VALUES (?, ?, ?, ?)",
                      (wallet_lower, streak_key, now_ts, reward))
            completed_rewards.append({"mission": streak_key, "reward": reward})

    # Credit mission bonus to daily log
    total_bonus = sum(r["reward"] for r in completed_rewards)
    if total_bonus > 0:
        c.execute("UPDATE cyberdrip_daily_log SET bonus_earned = bonus_earned + ? WHERE wallet = ? AND claim_date = ?",
                  (total_bonus, wallet_lower, today))

    conn.commit()
    conn.close()

    return {
        "status": "ok",
        "total_claims": new_total,
        "streak_days": streak,
        "rank_tier": new_tier,
        "exp_earned": 10.0,
        "rank_name": RANK_TIERS[new_tier]["name"],
        "missions_completed": completed_rewards,
        "bonus_earned": total_bonus
    }


# --- Leaderboard ---

@app.get("/api/cyberdrip/leaderboard")
async def get_cyberdrip_leaderboard(limit: int = 10):
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("""
        SELECT wallet, total_claims, total_earned, streak_days, rank_tier
        FROM cyberdrip_profiles
        ORDER BY total_earned DESC
        LIMIT ?
    """, (min(limit, 50),))
    rows = c.fetchall()
    conn.close()

    result = []
    for i, row in enumerate(rows):
        tier = row["rank_tier"]
        result.append({
            "position": i + 1,
            "wallet": row["wallet"],
            "total_claims": row["total_claims"],
            "total_earned": round(row["total_earned"], 2),
            "streak_days": row["streak_days"],
            "rank_tier": tier,
            "rank_name": RANK_TIERS[tier]["name"] if tier < len(RANK_TIERS) else "UNKNOWN"
        })
    return result


# --- Data Intercept mini-game verification ---

class MinigameVerify(BaseModel):
    wallet: str
    score: int
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

@app.post("/api/cyberdrip/minigame/verify")
async def verify_minigame(req: MinigameVerify,
                          x_session_token: Optional[str] = Header(None)):
    """
    Verify Data Intercept (Whack-a-mole) solution.
    The frontend calculates the score (valid hits - corrupted hits).
    We award bonus based on the score. Max score ~ 15.
    """
    if not CYBERDRIP_OPEN:
        raise HTTPException(status_code=503, detail="CyberDrip is offline")
    wallet_lower = req.wallet.strip().lower()

    # The score is still the browser's word -- see Known gaps. What this ends
    # is crediting the bonus to a wallet that never played, which anybody could
    # do to anybody.
    require_action_signature(
        wallet_lower,
        settlement.minigame_message(wallet_lower, req.score, CHAIN_ID,
                                    req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    now_ts = int(_time.time())

    # Rate limit: max 1 game per 60 seconds
    conn = get_db_connection()
    c = conn.cursor()
    # We still use the cyberdrip_hackgrid_log table to keep it simple, just storing score in 'solved'
    c.execute("SELECT timestamp FROM cyberdrip_hackgrid_log WHERE wallet = ? ORDER BY timestamp DESC LIMIT 1",
              (wallet_lower,))
    last = c.fetchone()
    if last and (now_ts - last["timestamp"]) < 60:
        conn.close()
        raise HTTPException(status_code=429, detail="Minigame cooldown: 60s between attempts.")

    score = max(0, req.score)
    
    # Calculate bonus: 0.05 CLAIM per point, max 0.75 CLAIM
    bonus = min(0.75, round(score * 0.05, 2))

    # Check for active booster multiplier on minigame
    c.execute("SELECT multiplier, booster_type FROM cyberdrip_boosters WHERE wallet = ? AND expires_at > ?",
              (wallet_lower, now_ts))
    for b in c.fetchall():
        if b["booster_type"] == "QUANTUM_SURGE":
            bonus = round(bonus * 2.0, 2)
            break

    c.execute("INSERT INTO cyberdrip_hackgrid_log (wallet, solved, bonus, timestamp) VALUES (?, ?, ?, ?)",
              (wallet_lower, score, bonus, now_ts))
              
    exp_earned = score * 2.0
    if exp_earned > 0:
        c.execute("UPDATE cyberdrip_profiles SET exp = exp + ? WHERE wallet = ?", (exp_earned, wallet_lower))
        
    conn.commit()
    conn.close()

    return {
        "score": score,
        "bonus": bonus,
        "exp_earned": exp_earned,
        "message": f"+{bonus} CLAIM interceptado!" if bonus > 0 else "Nenhum dado capturado. Tente novamente após o cooldown."
    }

# --- Profile Stats (Histogram and NFTs) ---

@app.get("/api/cyberdrip/profile/{wallet}/stats")
async def get_cyberdrip_stats(wallet: str):
    wallet_lower = wallet.strip().lower()
    conn = get_db_connection()
    c = conn.cursor()
    
    # Histogram (last 30 days)
    thirty_days_ago = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
    c.execute("SELECT claim_date, claims_today, bonus_earned FROM cyberdrip_daily_log WHERE wallet = ? AND claim_date >= ? ORDER BY claim_date ASC",
              (wallet_lower, thirty_days_ago))
    daily_logs = [dict(row) for row in c.fetchall()]
    
    # NFTs
    c.execute("SELECT * FROM cyberdrip_nfts WHERE wallet = ? ORDER BY acquired_at DESC", (wallet_lower,))
    nfts = [dict(row) for row in c.fetchall()]
    
    conn.close()
    
    return {
        "daily_logs": daily_logs,
        "nfts": nfts
    }



# --- Booster Shop ---

class BoosterBuyRequest(BaseModel):
    wallet: str
    booster_type: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None

@app.post("/api/cyberdrip/booster/buy")
async def buy_booster(req: BoosterBuyRequest, x_session_token: Optional[str] = Header(None)):
    """Buy a booster — debit CLAIM from L2 virtual balance, apply burn + treasury split.

    The wallet arrives in the body and gets debited, so it has to be proved.
    Unproved, any caller could name any wallet and spend somebody else's
    balance on a booster that then belonged to that somebody.
    """
    if not CYBERDRIP_OPEN:
        raise HTTPException(status_code=503, detail="CyberDrip is offline")
    wallet_lower = req.wallet.strip().lower()
    btype = req.booster_type.upper()

    if btype not in BOOSTER_CATALOG:
        raise HTTPException(status_code=400, detail=f"Booster desconhecido: {btype}")

    catalog = BOOSTER_CATALOG[btype]
    cost = catalog["cost"]

    # Depois do catalogo porque o preco entra na frase assinada: quem assina ve
    # quanto vai sair, e a assinatura nao serve para um booster mais caro.
    require_action_signature(
        wallet_lower,
        settlement.booster_message(wallet_lower, btype, cost, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )
    now_ts = int(_time.time())

    conn = get_db_connection()
    c = conn.cursor()

    # Check if already has active booster of this type
    c.execute("SELECT id FROM cyberdrip_boosters WHERE wallet = ? AND booster_type = ? AND expires_at > ?",
              (wallet_lower, btype, now_ts))
    if c.fetchone():
        conn.close()
        raise HTTPException(status_code=400, detail="That booster is already active.")

    # Check user's L2 virtual balance from microclaims_ledger (FaucetInternal)
    FAUCET_WALLET = FAUCET_INTERNAL_WALLET
    c.execute("SELECT virtual_balance FROM microclaims_ledger WHERE faucet_wallet = ? AND user_wallet = ?",
              (FAUCET_WALLET, wallet_lower))
    ledger_row = c.fetchone()
    current_balance = ledger_row["virtual_balance"] if ledger_row else 0.0

    if current_balance < cost:
        conn.close()
        raise HTTPException(status_code=400, detail=f"Not enough balance. Needed: {cost} CLAIM, available: {current_balance:.2f} CLAIM.")

    # Debit balance
    new_balance = current_balance - cost
    c.execute("UPDATE microclaims_ledger SET virtual_balance = ? WHERE faucet_wallet = ? AND user_wallet = ?",
              (new_balance, FAUCET_WALLET, wallet_lower))

    # Calculate burn and treasury split
    burned = round(cost * catalog["burn_pct"], 4)
    treasury = round(cost * catalog["treasury_pct"], 4)

    # Insert booster
    expires_at = now_ts + (catalog["duration_h"] * 3600)
    c.execute("""
        INSERT INTO cyberdrip_boosters (wallet, booster_type, multiplier, activated_at, expires_at, cost, burned, treasury)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (wallet_lower, btype, catalog["multiplier"], now_ts, expires_at, cost, burned, treasury))

    conn.commit()
    conn.close()

    return {
        "status": "success",
        "booster": btype,
        "label": catalog["label"],
        "multiplier": catalog["multiplier"],
        "duration_hours": catalog["duration_h"],
        "expires_at": expires_at,
        "cost_paid": cost,
        "burned": burned,
        "treasury_funded": treasury,
        "new_balance": round(new_balance, 2)
    }

# --- Booster Catalog (public) ---

@app.get("/api/cyberdrip/boosters/catalog")
async def get_booster_catalog():
    return [{"type": k, **v} for k, v in BOOSTER_CATALOG.items()]


# --- EMAIL AUTHENTICATION SYSTEM ---
import hashlib
import secrets
import hmac

class RegisterRequest(BaseModel):
    email: str
    password: str

class LoginRequest(BaseModel):
    email: str
    password: str


# ==========================================
# CROSS-CHAIN DEFI YIELD HUB
# ==========================================

# O segundo sistema de staking foi removido em 2026-09-20. Ele nunca debitou
# saldo nenhum: /api/defi/stake somava a uma tabela propria, invisivel ao
# reconcile.py, e devolvia "Successfully staked". O catalogo que a tela lia
# chamava-se MOCK_DEFI_STRATEGIES e apresentava, sem ressalva, alocacoes da
# tesouraria em Lido, Aave e Curve -- numeros inventados atribuidos a
# protocolos reais. Assinar isso teria produzido um numero falso autenticado,
# que e pior. A tabela estava vazia, entao nada se perdeu.
#
# O staking de verdade e /api/staking/stake e /api/staking/unstake: debita,
# exige assinatura, grava posicao em staking_positions e o reconcile ve.
@app.on_event("startup")
def startup_users():
    init_users_table()

def _bcrypt_input(password: str) -> bytes:
    """O que vai para o bcrypt: 44 caracteres, sempre.

    bcrypt nao aceita senha acima de 72 bytes. O 5.0 levanta ValueError; as
    versoes antigas truncavam em silencio, e ai duas senhas que compartilhavam
    os primeiros 72 bytes abriam uma a conta da outra.

    Sem esta linha, a versao instalada aqui transforma uma senha longa num 500
    no registro e no login. O digest em base64 tem 44 caracteres e nunca chega
    perto do limite, nas duas versoes.
    """
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


def _legacy_hash(password: str) -> Optional[str]:
    """O esquema antigo, mantido so para reconhecer quem ainda nao reentrou."""
    salt = os.getenv("PASSWORD_SALT")
    if not salt:
        return None
    return hmac.new(salt.encode(), password.encode(), hashlib.sha256).hexdigest()


def hash_password(password: str) -> str:
    """bcrypt, com salt por usuario que a propria biblioteca gera e embute.

    Era HMAC-SHA256 com o salt global de PASSWORD_SALT. Dois defeitos, e o
    primeiro e o que importa: SHA-256 e rapido de proposito, entao uma GPU
    comum testa bilhoes de candidatos por segundo e um vazamento do banco vira
    uma lista de senhas. Uma funcao de senha precisa ser lenta de proposito.

    O segundo: com um salt so para todos, duas contas com a mesma senha
    guardavam exatamente o mesmo hash. Dava para ver quem compartilha senha sem
    quebrar nada, e um ataque pre-computado servia para a base inteira.

    Chave de API vazada se rotaciona. Senha vazada e a senha que a pessoa usa
    em outro lugar, e por isso este era o unico achado da auditoria cujo dano
    nao tem volta.
    """
    return bcrypt.hashpw(_bcrypt_input(password), bcrypt.gensalt()).decode()


def verify_password(password: str, stored: str) -> tuple:
    """(confere, precisa_reescrever).

    O segundo valor e verdadeiro quando a linha ainda esta no esquema antigo.
    A migracao acontece no login, com a senha em maos -- nao da para converter
    um hash antigo em bcrypt sem ela, entao nao existe migracao em lote.
    """
    if stored.startswith("$2"):
        return bcrypt.checkpw(_bcrypt_input(password), stored.encode()), False
    legado = _legacy_hash(password)
    if legado and hmac.compare_digest(legado, stored):
        return True, True
    return False, False

@app.post("/api/auth/register")
async def register_user(req: RegisterRequest, request: Request):
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")
    email = req.email.strip().lower()
    password = req.password
    
    if not email or not password:
        raise HTTPException(status_code=400, detail="Email and password are both required.")
    if len(password) < PASSWORD_MIN_LENGTH:
        raise HTTPException(status_code=400, detail=f"The password needs at least {PASSWORD_MIN_LENGTH} characters.")
        
    password_hash = hash_password(password)
    # Generate custodial wallet address
    wallet_address = "0x" + secrets.token_hex(20)
    current_ts = int(datetime.now().timestamp())
    
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users (email, password_hash, wallet_address, created_at) VALUES (?, ?, ?, ?)",
                  (email, password_hash, wallet_address, current_ts))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=400, detail="That email is already registered.")
        
    conn.close()
    return {"status": "success", "wallet_address": wallet_address, "email": email,
            **issue_session(wallet_address)}

@app.post("/api/auth/guest")
async def create_guest_account(request: Request):
    """A one-click account whose key this server holds.

    This replaces a button labelled "Sign in with Google" that spoke neither to
    Google nor to this server: it minted an identity in the browser. Since that
    identity was not an 0x address, is_custodial_address waved it through and
    every signature check was skipped. A guest is now a real row here, with a
    real custodial address, trusted exactly as much as an email account is.
    """
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")
    wallet_address = "0x" + secrets.token_hex(20)
    email = f"guest_{secrets.token_hex(8)}@guest.faucetchain.local"
    # The column cannot be null and no one should be able to sign in to a guest
    # account later, so it holds the hash of a secret nobody was told.
    password_hash = hash_password(secrets.token_hex(32))

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            "INSERT INTO users (email, password_hash, wallet_address, created_at) VALUES (?, ?, ?, ?)",
            (email, password_hash, wallet_address, int(datetime.now().timestamp())),
        )
        conn.commit()
    finally:
        conn.close()
    return {"status": "success", "wallet_address": wallet_address, "guest": True,
            **issue_session(wallet_address)}


@app.post("/api/auth/login")
async def login_user(req: LoginRequest, request: Request):
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")
    email = req.email.strip().lower()
    password = req.password

    # Era `WHERE email = ? AND password_hash = ?`, que so funciona enquanto a
    # mesma senha produz sempre o mesmo hash -- ou seja, enquanto nao ha salt
    # por usuario. Com bcrypt a linha vem primeiro e a conferencia e feita
    # depois, contra o salt que esta embutido nela.
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT wallet_address, password_hash FROM users WHERE email = ?", (email,))
    row = c.fetchone()

    if not row:
        conn.close()
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")

    confere, precisa_reescrever = verify_password(password, row[1])
    if not confere:
        conn.close()
        raise HTTPException(status_code=401, detail="E-mail ou senha incorretos.")

    if precisa_reescrever:
        # A unica hora em que a senha em claro passa por aqui. Quem nunca mais
        # entrar fica no esquema antigo, e e por isso que o caminho legado
        # continua existindo em vez de ser apagado numa data.
        c.execute("UPDATE users SET password_hash = ? WHERE email = ?",
                  (hash_password(password), email))
        conn.commit()

    conn.close()

    return {"status": "success", "wallet_address": row[0], "email": email,
            **issue_session(row[0])}

# -----------------------------------
# SENTINEL AI - CEREBRO CENTRALIZADO L1
# -----------------------------------
# The AI assistant answers from this project's own knowledge base and vector
# index only. An endpoint here used to forward the user's question, plus their
# ledger data, to Google Gemini; it was removed along with the key it needed.

# --- Settlement on Solana ---------------------------------------------------
# The appchain keeps distributing; the partner's budget sits in a vault on
# Solana and only leaves it against a Merkle root published by this sequencer
# (the program lives in faucetchain/programs/faucetchain). Here we close the
# batch and serve the proof a user presents to the program to withdraw.


SETTLEMENT_OPERATOR_TOKEN = os.getenv("SETTLEMENT_OPERATOR_TOKEN")


def init_settlement_tables():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            address    TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        )
    ''')
    c.execute('CREATE INDEX IF NOT EXISTS idx_sessions_address ON sessions(address)')
    c.execute('''
        CREATE TABLE IF NOT EXISTS solana_links (
            user_address TEXT PRIMARY KEY,
            solana_address TEXT NOT NULL,
            linked_at INTEGER NOT NULL
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS settlement_campaigns (
            campaign_id INTEGER PRIMARY KEY,
            sponsor TEXT NOT NULL,
            mint TEXT NOT NULL,
            registered_at INTEGER NOT NULL
        )
    ''')
    # A consulta de holdings faz LEFT JOIN em token_registry, e essa tabela era
    # criada por init_faucet_api_keys_table -- uma funcao cujo nome nao tem
    # relacao nenhuma com registro de token. Num banco que nunca chamou aquela
    # funcao, a rota de holdings falhava com "no such table" e devolvia
    # {"tokens": []} com HTTP 200: quem TINHA a receber via o mesmo que quem
    # nao tinha nada. A liquidacao passa a garantir a tabela de que depende, em
    # vez de herdar de quem a criou primeiro. IF NOT EXISTS, entao as duas
    # criacoes convivem.
    c.execute("""
        CREATE TABLE IF NOT EXISTS token_registry (
            mint TEXT PRIMARY KEY,
            cluster TEXT NOT NULL,
            name TEXT,
            symbol TEXT,
            decimals INTEGER NOT NULL,
            token_program TEXT NOT NULL,
            settleable INTEGER NOT NULL,
            note TEXT,
            added_at INTEGER NOT NULL
        )
    """)

    # Quando e por que uma campanha saiu da lista. Nulo e o estado normal.
    # Aposentar nao apaga: a campanha continua respondendo por id direto, e
    # some das listas. Apagar uma campanha que ja pagou alguem arrancaria o
    # contexto de uma recompensa que continua existindo.
    # liquidity_*: pausa do filtro de liquidez (ver conferir_liquidez). Diferente
    # de aposentar, volta sozinha quando o token tiver mercado de novo.
    for coluna in ("retired_at INTEGER", "retired_reason TEXT",
                   "liquidity_paused_at INTEGER", "liquidity_reason TEXT"):
        try:
            c.execute(f"ALTER TABLE settlement_campaigns ADD COLUMN {coluna}")
        except sqlite3.OperationalError:
            pass  # ja existe

    # O nome proprio da campanha. Nulo e o comportamento historico: ela se
    # identifica pelo numero e herda o nome do token que paga.
    try:
        c.execute("ALTER TABLE settlement_campaigns ADD COLUMN name TEXT")
    except sqlite3.OperationalError:
        pass  # ja existe

    # Quanto uma pessoa precisa ter acumulado nesta campanha antes de entrar num
    # lote. Zero e o comportamento historico: sem minimo, qualquer valor sai.
    try:
        c.execute("ALTER TABLE settlement_campaigns ADD COLUMN min_withdraw INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass  # ja existe
    c.execute('''
        CREATE TABLE IF NOT EXISTS settlement_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL,
            root_index INTEGER NOT NULL,
            root TEXT NOT NULL,
            total_amount INTEGER NOT NULL,
            leaf_count INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            published_signature TEXT,
            UNIQUE (campaign_id, root_index)
        )
    ''')
    c.execute('''
        CREATE TABLE IF NOT EXISTS settlement_rewards (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL,
            user_address TEXT NOT NULL,
            amount INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            batch_id INTEGER REFERENCES settlement_batches(id),
            solana_address TEXT,
            -- A torneira que originou o credito. NULL quando nao houve uma:
            -- credito direto do operador, parcela da tesouraria, ou linha
            -- anterior a 23/10/2026, quando a coluna passou a existir.
            -- Tambem esta em `_migrar_proveniencia_da_recompensa`, porque
            -- banco novo nasce daqui e banco antigo e alterado la.
            faucet_wallet TEXT
        )
    ''')
    # Cada saque visto na cadeia, inclusive os que nao passaram pelo relayer.
    #
    # `_collected_from_chain` ja monta essa lista ao vivo a cada leitura do
    # ledger, e continua sendo a fonte. Esta tabela existe por uma coisa que a
    # leitura ao vivo nao tem como saber: QUANDO. Um bit ligado nao carrega
    # data, entao sem alguem olhando periodicamente nao ha linha do tempo
    # nenhuma para quem sacou pagando a propria taxa.
    #
    # `first_seen_at` e quando ESTE servidor notou, nao quando a Solana
    # executou. A diferenca e o intervalo da varredura, e o nome do campo diz
    # isso de proposito -- chamar de `claimed_at` seria dar precisao que nao
    # existe.
    conn.execute('''
        CREATE TABLE IF NOT EXISTS settlement_collections (
            campaign_id   INTEGER NOT NULL,
            root_index    INTEGER NOT NULL,
            leaf_index    INTEGER NOT NULL,
            batch_id      INTEGER,
            recipient     TEXT NOT NULL,
            amount        INTEGER NOT NULL,
            first_seen_at INTEGER NOT NULL,
            signature     TEXT,
            PRIMARY KEY (campaign_id, root_index, leaf_index)
        )
    ''')
    # A position voided because it was created by a defect is not the same as one
    # the owner spent. is_spent takes it out of every weight and sum; this says
    # why, so nobody later reads it as a withdrawal that happened.
    try:
        c.execute("ALTER TABLE staking_positions ADD COLUMN voided_reason TEXT")
    except sqlite3.OperationalError:
        pass

    # The sealing path writes these two, and the table is created in
    # indexer_service.py without them. A database made before they were added
    # accepts claims and then fails to seal, which reads as the chain simply
    # not moving.
    for column, decl in (("tx_type", "TEXT"), ("source_platform", "TEXT")):
        try:
            c.execute(f"ALTER TABLE transactions ADD COLUMN {column} {decl}")
        except sqlite3.OperationalError:
            pass  # already there, or the indexer has not made the table yet

    # Stakes and unstakes were written untyped until 21/11/2026, so the wallet
    # showed them as plain sends and receives. Only the vault moves these rows,
    # and only NULL rows are touched, so running this again changes nothing.
    try:
        c.execute("UPDATE transactions SET tx_type = 'STAKE' "
                  "WHERE tx_type IS NULL AND to_address = ?", (STAKING_VAULT_ADDRESS,))
        c.execute("UPDATE transactions SET tx_type = 'UNSTAKE' "
                  "WHERE tx_type IS NULL AND from_address = ?", (STAKING_VAULT_ADDRESS,))
    except sqlite3.OperationalError:
        pass  # the indexer has not made the table yet

    try:
        c.execute("ALTER TABLE settlement_rewards ADD COLUMN solana_address TEXT")
    except sqlite3.OperationalError:
        pass  # column already there

    # What a campaign committed and how fast it may be spent. The budget is a
    # ceiling checked when a reward is credited: publishing a root the vault
    # cannot cover is refused on-chain, and a refused root pays nobody.
    c.execute('''
        CREATE TABLE IF NOT EXISTS campaign_budget (
            campaign_id  INTEGER PRIMARY KEY,
            total_budget INTEGER NOT NULL,
            monthly_cap  INTEGER NOT NULL,
            spent_total  INTEGER NOT NULL DEFAULT 0,
            spent_month  INTEGER NOT NULL DEFAULT 0,
            month_key    TEXT,
            rolled_over  INTEGER NOT NULL DEFAULT 0,
            funding      TEXT NOT NULL DEFAULT 'vault',
            ends_at      INTEGER,
            -- The treasury's share of every drip, waiting for a batch. It used to
            -- be computed, returned in the response and credited to nobody, which
            -- meant withdraw_surplus handed it back to the partner.
            treasury_owed INTEGER NOT NULL DEFAULT 0
        )
    ''')
    try:
        c.execute("ALTER TABLE campaign_budget ADD COLUMN treasury_owed INTEGER NOT NULL DEFAULT 0")
    except sqlite3.OperationalError:
        pass  # column already there

    # The campaign declares which faucets it wants to appear in. A faucet does
    # not opt itself into somebody else's budget.
    c.execute('''
        CREATE TABLE IF NOT EXISTS campaign_faucets (
            campaign_id   INTEGER NOT NULL,
            faucet_wallet TEXT NOT NULL,
            enrolled_at   INTEGER NOT NULL,
            PRIMARY KEY (campaign_id, faucet_wallet)
        )
    ''')

    # Cooldown proprio do claim por campanha, separado do cooldown do $CLAIM.
    # Uma torneira que da um claim por token tem claims diferentes acontecendo
    # no mesmo minuto; se dividissem um relogio so, o claim de moeda bloquearia
    # o claim de token -- que e exatamente o que a separacao existe para evitar.
    c.execute('''
        CREATE TABLE IF NOT EXISTS microclaim_spends (
            idempotency_key TEXT PRIMARY KEY,
            faucet_wallet   TEXT NOT NULL,
            user_wallet     TEXT NOT NULL,
            item            TEXT NOT NULL,
            amount          REAL NOT NULL,
            balance_after   REAL NOT NULL,
            created_at      INTEGER NOT NULL,
            refunded_at     INTEGER,
            refund_reason   TEXT
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS campaign_claim_cooldown (
            campaign_id   INTEGER NOT NULL,
            faucet_wallet TEXT NOT NULL,
            user_wallet   TEXT NOT NULL,
            last_claim_at INTEGER NOT NULL,
            PRIMARY KEY (campaign_id, faucet_wallet, user_wallet)
        )
    ''')

    # One row per day per campaign, so participation is measured from real
    # traffic instead of assumed. The first day runs on the default and
    # corrects itself from the second.
    c.execute('''
        CREATE TABLE IF NOT EXISTS campaign_traffic (
            campaign_id INTEGER NOT NULL,
            day         TEXT NOT NULL,
            claims      INTEGER NOT NULL DEFAULT 0,
            users       INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (campaign_id, day)
        )
    ''')
    conn.commit()
    conn.close()


def _migrar_proveniencia_da_recompensa():
    """`faucet_wallet` em bancos que nasceram antes dela.

    A torneira que originou cada recompensa sempre esteve em escopo em
    `_campaign_drip` -- a tabela de cooldown ao lado ja a gravava -- e a linha
    da recompensa a descartava. O resultado e que o usuario via quanto ganhou
    por campanha e nunca de qual torneira, que e a pergunta que ele faz
    primeiro quando reconhece um valor e nao reconhece a origem.

    Fica NULL nas linhas antigas e nas que nao tem torneira de verdade: o
    credito direto do operador por `/api/solana/reward` e a parcela da
    tesouraria. NULL aqui significa "nao registrado", nunca "sem origem", e a
    tela precisa dizer essa diferenca em vez de inventar um nome.

    Backfill nao e possivel com honestidade: `campaign_claim_cooldown` guarda
    so o ULTIMO claim de cada (campanha, torneira, usuario), entao atribuir o
    historico por ela seria chute com cara de registro.
    """
    conn = get_db_connection()
    try:
        colunas = {r[1] for r in conn.execute("PRAGMA table_info(settlement_rewards)")}
        if colunas and "faucet_wallet" not in colunas:
            conn.execute("ALTER TABLE settlement_rewards ADD COLUMN faucet_wallet TEXT")
            conn.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()


@app.on_event("startup")
def startup_settlement():
    init_settlement_tables()
    _migrar_proveniencia_da_recompensa()


def require_operator(token: Optional[str]) -> None:
    """Crediting a reward and closing a batch are the sequencer's, not a user's."""
    if not SETTLEMENT_OPERATOR_TOKEN:
        raise HTTPException(status_code=503, detail="SETTLEMENT_OPERATOR_TOKEN is not configured")
    if not token or not hmac.compare_digest(token, SETTLEMENT_OPERATOR_TOKEN):
        raise HTTPException(status_code=401, detail="Invalid operator token")


def _batch_rewards(c, batch_id: int) -> Dict[str, int]:
    """A batch's rewards, summed per Solana wallet.

    Reads the address written onto the row when the batch closed, never the
    user's current link. A root on Solana pays the wallet it was built for, so
    someone who relinks afterwards must still be able to withdraw the reward
    that root already promised.
    """
    c.execute(
        """SELECT solana_address, SUM(amount)
             FROM settlement_rewards
            WHERE batch_id = ? AND solana_address IS NOT NULL
            GROUP BY solana_address""",
        (batch_id,),
    )
    return {row[0]: int(row[1]) for row in c.fetchall()}


# Rebuilding a tree costs real CPU — about 0.7s for ten thousand leaves — and
# every proof request pays it. A closed batch never changes, so the rebuilt
# tree is cached; only a tree that matched its published root is ever stored.
_batch_trees: Dict[int, dict] = {}


def _batch_tree(c, batch_id: int, published_root: str):
    cached = _batch_trees.get(batch_id)
    if cached is not None:
        return cached
    rebuilt = settlement.build_batch(_batch_rewards(c, batch_id))
    if rebuilt["root"] != published_root:
        return None
    if len(_batch_trees) >= 256:
        _batch_trees.clear()
    _batch_trees[batch_id] = rebuilt
    return rebuilt


# Comprimento de rotulo, nao de texto livre: cabe num cartao e num titulo de
# tela sem truncar. Quem precisa de mais que isso quer uma descricao, que e
# outro campo e ainda nao existe.
CAMPAIGN_NAME_MAX = 48


def campaign_label(name, token_name, token_symbol, campaign_id) -> str:
    """O que uma tela escreve quando precisa dizer de que campanha se trata.

    A ordem e deliberada: o nome que o patrocinador deu vence o nome do token,
    porque duas campanhas podem pagar no mesmo token e o token nao as distingue.
    O ultimo degrau e o numero com cerquilha -- `#652608` -- em vez de "Campanha
    652608", porque assim o rotulo nao precisa de traducao e as telas em tres
    idiomas nao divergem.

    Existe aqui, e nao no frontend, por um motivo: cinco telas montando a mesma
    cadeia de fallback e cinco chances de ela ficar diferente.
    """
    for candidato in (name, token_name, token_symbol):
        if candidato and str(candidato).strip():
            return str(candidato).strip()
    return f"#{campaign_id}"


def clean_campaign_name(bruto):
    """Devolve o nome higienizado, ou None quando nao ha nome.

    String vazia e so espaco viram None em vez de um nome em branco, que
    passaria pelo fallback como se fosse um nome e deixaria a tela sem rotulo.
    """
    if bruto is None:
        return None
    nome = " ".join(str(bruto).split())      # colapsa espaco e tira controle
    if not nome:
        return None
    if len(nome) > CAMPAIGN_NAME_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"A campaign name is a label: {CAMPAIGN_NAME_MAX} characters at most, got {len(nome)}",
        )
    return nome


class CampaignRegisterRequest(BaseModel):
    campaign_id: int
    sponsor: str
    mint: str
    # Opcional, e omitir numa re-chamada preserva o nome que ja existe em vez
    # de apaga-lo -- ver o COALESCE no upsert.
    name: Optional[str] = None


def conferir_mint_na_cadeia(mint: str) -> dict:
    """Recusa um mint que a cadeia não reconhece, antes de ele virar dívida.

    Esta checagem não existia, e o custo foi medido: das 28 campanhas
    registradas, 23 foram aposentadas por terem mint que não é mint -- 14
    endereços sem conta nenhuma e um que é o sysvar Clock. Como o registro só
    conferia se o endereço decodifica em base58, elas entraram, acumularam
    recompensa e tiveram lote fechado em cima.

    O resultado é que 3.400.210.048 unidades estão creditadas contra campanhas
    que nunca existiram na cadeia. Não é valor congelado à espera de uma
    decisão: `publish_root` exige conta Campaign e cofre que cubra, e não há
    nenhum dos dois. **É impagável**, e nenhuma rota deste servidor conserta,
    porque o erro foi aceitar o registro.

    Três recusas, e a terceira é a que o programa imporia de qualquer jeito:

      - endereço sem conta na cadeia;
      - conta que existe mas não é um mint (foi o caso do sysvar Clock);
      - mint de Token-2022, que `create_campaign` recusa pelo `token_program`
        travado -- registrar aqui seria registrar algo que nunca paga.

    **Cadeia muda recusa com 503.** Silêncio não é ausência, e deixar passar
    "porque não deu para conferir" é exatamente como as 23 entraram.
    """
    import solana_settlement as chain

    try:
        rpc_url = chain.default_rpc_url()
        info = chain.rpc(rpc_url, "getAccountInfo",
                         [mint, {"encoding": "jsonParsed"}])["value"]
    except Exception as e:
        raise HTTPException(
            status_code=503,
            detail=f"Could not read the chain to verify the mint: {e}. "
                   "Registering without checking is what left 23 campaigns unpayable.")

    if not info:
        raise HTTPException(
            status_code=400,
            detail=f"No account at {mint} on this cluster. A campaign whose mint "
                   "does not exist can accrue rewards and never pay them.")

    if not isinstance(info, dict):
        raise HTTPException(
            status_code=503,
            detail="The chain answered in a shape this server does not understand; "
                   "refusing rather than registering on a guess.")

    # `data` vem como DICIONARIO so quando a Solana sabe interpretar a conta.
    # Quando nao sabe, devolve LISTA -- `[base64, "base64"]` -- e e exatamente
    # esse o caso que interessa aqui: uma conta que nao e de um programa de
    # token conhecido. Tratar a lista como dicionario estoura com 500 em vez de
    # recusar, e um 500 nao impede ninguem de registrar de novo.
    dados = info.get("data")
    parsed = dados.get("parsed") if isinstance(dados, dict) else None
    if not isinstance(parsed, dict) or parsed.get("type") != "mint":
        raise HTTPException(
            status_code=400,
            detail=f"{mint} is an account but not a token mint "
                   f"(owned by {info.get('owner')}).")

    dono = info.get("owner")
    if dono != str(chain.TOKEN_PROGRAM):
        raise HTTPException(
            status_code=400,
            detail=f"{mint} belongs to {dono}, not the classic SPL Token program. "
                   "create_campaign pins token_program to classic SPL, because a "
                   "Token-2022 transfer fee would debit the vault more than the "
                   "leaf promised. This mint could never pay a reward.")

    # Quem tem a autoridade de congelamento pode travar o token na carteira de
    # quem sacou: o usuario recebe e nao consegue mover nem vender. E um golpe
    # que nenhuma outra checagem pega, porque o token existe e o cofre cobre.
    congela = parsed.get("info", {}).get("freezeAuthority")
    if congela:
        raise HTTPException(
            status_code=400,
            detail=f"{mint} has a freeze authority ({congela}). Whoever holds it can "
                   "freeze the tokens in a user's wallet after they withdraw. Revoke "
                   "it (spl-token authorize <mint> freeze --disable) and register again.")

    # Um token que se chama USDC sem ser o USDC engana quem recebe: a carteira
    # mostra o nome dos metadados, nao o endereco. Sem metadados nao e imitacao.
    try:
        from solders.pubkey import Pubkey
        meta = chain.mint_metadata(rpc_url, Pubkey.from_string(mint))
    except Exception:
        meta = None
    imitado = token_imitado(mint, meta)
    if imitado:
        raise HTTPException(
            status_code=400,
            detail=f"{mint} calls itself {imitado} but is not the {imitado} mint. "
                   "A wallet shows the name, not the address, so users would think "
                   "they earned the real token.")

    # Passo 3: na mainnet, o token tem de ter onde ser vendido. Na devnet a
    # Jupiter nao tem nada, e o aviso "Test token" ja diz que nao vale.
    if "mainnet" in rpc_url:
        try:
            motivo = conferir_liquidez(mint)
        except Exception as e:
            raise HTTPException(
                status_code=503,
                detail=f"Could not reach Jupiter to check liquidity: {e}. Try again later.")
        if motivo:
            raise HTTPException(
                status_code=400,
                detail=f"{mint}: {motivo}. A reward nobody can sell only wastes the user's time.")

    return {"decimals": parsed["info"].get("decimals"), "owner": dono}


# ─── Passos 3 e 4 do filtro: liquidez pela Jupiter, so na mainnet ────────────
# Decidido em 11/12/2026: vender o equivalente a US$ 100 nao pode render menos
# de US$ 95 em USDC (5% de impacto). Sem preco, sem rota ou acima disso, a
# campanha nao registra. Se uma campanha aprovada cair depois, a checagem diaria
# a pausa: para de creditar, o ja ganho continua sacavel, e ela volta sozinha
# quando passar de novo.
#
# O impacto e calculado aqui (US$ 100 contra os USDC da cotacao), e nao lido do
# priceImpactPct, cuja unidade a documentacao nao deixa clara. Inclui as taxas
# das pools, o que erra para o lado da recusa.
JUPITER_URL = os.getenv("JUPITER_API_URL", "https://api.jup.ag")
USDC_MAINNET = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
LIQUIDEZ_VENDA_USD = 100.0
LIQUIDEZ_IMPACTO_MAX = 0.05
LIQUIDEZ_CHECK_SECONDS = 24 * 3600
_PRECO_USD: Dict[str, tuple] = {}


def _jupiter(caminho: str, params: dict) -> dict:
    import httpx
    # Sem chave a Jupiter aceita 30 pedidos por minuto; JUPITER_API_KEY sobe isso.
    chave = os.getenv("JUPITER_API_KEY")
    r = httpx.get(f"{JUPITER_URL}{caminho}", params=params, timeout=10,
                  headers={"x-api-key": chave} if chave else {})
    r.raise_for_status()
    return r.json()


def preco_usd(mint: str) -> Optional[tuple]:
    """(preco em dolar, decimais) pela Jupiter, 5 min em cache.

    None quando a Jupiter nao conhece o token: ela simplesmente omite o mint da
    resposta. Excecao quando ela nao responde -- quem chama decide o que fazer.
    """
    agora = _time.time()
    guardado = _PRECO_USD.get(mint)
    if guardado and agora - guardado[1] < 300:
        return guardado[0]
    dado = _jupiter("/price/v3", {"ids": mint}).get(mint)
    valor = (float(dado["usdPrice"]), int(dado.get("decimals") or 0)) \
        if dado and dado.get("usdPrice") else None
    _PRECO_USD[mint] = (valor, agora)
    return valor


def conferir_liquidez(mint: str) -> Optional[str]:
    """None se dá para vender US$ 100 deste token por USDC perdendo até 5%;
    senão, o motivo. Exceção se a Jupiter não respondeu."""
    if mint == USDC_MAINNET:
        return None
    preco = preco_usd(mint)
    if not preco:
        return "Jupiter has no price for this token, so there is no market to sell it into"
    usd, decimais = preco
    quantia = max(1, int(LIQUIDEZ_VENDA_USD / usd * 10 ** decimais))
    try:
        cotacao = _jupiter("/swap/v2/order", {
            "inputMint": mint, "outputMint": USDC_MAINNET, "amount": str(quantia)})
    except Exception as e:
        codigo = getattr(getattr(e, "response", None), "status_code", None)
        if codigo and 400 <= codigo < 500 and codigo != 429:
            cotacao = {}          # a Jupiter recusou a rota: e o mesmo que nao ter
        else:
            raise
    recebe = int(cotacao.get("outAmount") or 0) / 1e6
    if recebe <= 0:
        return f"Jupiter finds no route to sell {LIQUIDEZ_VENDA_USD:.0f} USD of this token for USDC"
    impacto = 1 - recebe / LIQUIDEZ_VENDA_USD
    if impacto > LIQUIDEZ_IMPACTO_MAX:
        return (f"Selling {LIQUIDEZ_VENDA_USD:.0f} USD of this token returns {recebe:.2f} USDC, "
                f"a {impacto:.0%} loss (the limit is {LIQUIDEZ_IMPACTO_MAX:.0%})")
    return None


def checar_liquidez_das_campanhas(pausa: float = 2.5) -> dict:
    """A checagem diaria. Devolve {campaign_id: "paused" | "resumed"}.

    Jupiter fora do ar NAO pausa ninguem: a falha e nossa, nao do token.
    """
    import solana_settlement as chain
    if "mainnet" not in chain.default_rpc_url():
        return {}
    conn = get_db_connection()
    mudou = {}
    try:
        linhas = conn.execute(
            "SELECT campaign_id, mint, liquidity_paused_at FROM settlement_campaigns "
            "WHERE retired_at IS NULL").fetchall()
        for i, r in enumerate(linhas):
            if i and pausa:
                _time.sleep(pausa)   # 2 pedidos por campanha, 30 por minuto sem chave
            try:
                motivo = conferir_liquidez(r["mint"])
            except Exception as e:
                audit_logger.warning("liquidity check skipped for campaign %s: %r",
                                     r["campaign_id"], e)
                continue
            if motivo:
                if not r["liquidity_paused_at"]:
                    mudou[r["campaign_id"]] = "paused"
                    audit_logger.warning("LIQUIDITY PAUSE campaign %s: %s",
                                         r["campaign_id"], motivo)
                conn.execute(
                    "UPDATE settlement_campaigns SET liquidity_reason = ?, "
                    "liquidity_paused_at = COALESCE(liquidity_paused_at, ?) "
                    "WHERE campaign_id = ?",
                    (motivo, int(_time.time()), r["campaign_id"]))
            elif r["liquidity_paused_at"]:
                mudou[r["campaign_id"]] = "resumed"
                audit_logger.warning("liquidity back, campaign %s resumed", r["campaign_id"])
                conn.execute(
                    "UPDATE settlement_campaigns SET liquidity_paused_at = NULL, "
                    "liquidity_reason = NULL WHERE campaign_id = ?", (r["campaign_id"],))
        conn.commit()
    finally:
        conn.close()
    return mudou


async def _laco_liquidez():
    while True:
        try:
            await asyncio.to_thread(checar_liquidez_das_campanhas)
        except Exception as e:
            audit_logger.warning("liquidity check failed: %r", e)
        await asyncio.sleep(LIQUIDEZ_CHECK_SECONDS)


@app.on_event("startup")
async def startup_liquidity_check():
    asyncio.create_task(_laco_liquidez())


def usd_por_clique(mint: Optional[str], unidades: int) -> Optional[float]:
    """Passo 4: quanto vale um clique em dolar. None na devnet ou sem preco."""
    if not mint or not unidades:
        return None
    try:
        preco = preco_usd(mint)
    except Exception:
        return None
    if not preco:
        return None
    return round(unidades / 10 ** preco[1] * preco[0], 6)


# Os mints verdadeiros dos tokens que um golpe imitaria, mainnet e devnet.
# ponytail: lista fixa e comparacao exata do simbolo/nome normalizado; "USDC.e"
# ou "U5DC" passam. Ampliar a lista ou comparar por semelhanca se aparecer caso.
TOKENS_CONHECIDOS = {
    "USDC": {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
             "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"},
    "USDT": {"Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"},
    "SOL": {"So11111111111111111111111111111111111111112"},
    "JUP": {"JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"},
    "BONK": {"DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"},
    "CLAIM": {"9yWq9XiWh5Ct29VcviAsT4WoGPEVwKc4jeJVNrdMZVzg"},
}
# nomes por extenso que apontam para o mesmo simbolo
_NOMES_CONHECIDOS = {"USDCOIN": "USDC", "TETHERUSD": "USDT", "TETHER": "USDT",
                     "WRAPPEDSOL": "SOL", "WSOL": "SOL", "SOLANA": "SOL", "JUPITER": "JUP"}


def token_imitado(mint: str, meta: Optional[dict]) -> Optional[str]:
    """O simbolo conhecido que este mint imita, ou None."""
    if not meta:
        return None
    for campo in (meta.get("symbol"), meta.get("name")):
        chave = "".join(ch for ch in (campo or "").upper() if ch.isalnum())
        chave = _NOMES_CONHECIDOS.get(chave, chave)
        if chave in TOKENS_CONHECIDOS and mint not in TOKENS_CONHECIDOS[chave]:
            return chave
    return None


@app.post("/api/solana/campaign")
async def register_campaign(
    req: CampaignRegisterRequest, x_operator_token: Optional[str] = Header(None)
):
    """Records the campaign that was opened on Solana.

    The sponsor and the mint are what a withdrawal needs to be built: the
    campaign address is derived from the sponsor, and the tokens come from that
    mint. Keeping them here is what lets one sequencer serve more than one
    partner.

    The mint is verified against the chain before the row is written -- see
    `conferir_mint_na_cadeia` for what that costs when it is not.
    """
    require_operator(x_operator_token)
    for name, value in (("sponsor", req.sponsor), ("mint", req.mint)):
        try:
            settlement.decode_pubkey(value.strip())
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{name}: {e}")

    # O patrocinador NAO e conferido na cadeia de proposito: uma carteira nova
    # nao tem conta ate receber o primeiro lamport, e exigir que ela exista
    # impediria abrir campanha antes de financiar o cofre. O mint e diferente --
    # ele tem de existir para o cofre existir.
    conferir_mint_na_cadeia(req.mint.strip())

    conn = get_db_connection()
    nome = clean_campaign_name(req.name)
    _gravar_campanha(conn, req.campaign_id, req.sponsor.strip(), req.mint.strip(), nome)
    conn.commit()
    conn.close()
    return {"status": "registered", "campaign_id": req.campaign_id, "name": nome}


def _gravar_campanha(conn, campaign_id, sponsor, mint, nome):
    # COALESCE e o que separa "nao mandei nome" de "quero apagar o nome": uma
    # re-chamada para corrigir o mint nao deve levar o nome embora com ela.
    conn.execute(
        """INSERT INTO settlement_campaigns (campaign_id, sponsor, mint, registered_at, name)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(campaign_id) DO UPDATE SET sponsor = excluded.sponsor,
                                                  mint = excluded.mint,
                                                  name = COALESCE(excluded.name, settlement_campaigns.name)""",
        (campaign_id, sponsor, mint, int(_time.time()), nome),
    )


class FaucetCampaignRequest(BaseModel):
    wallet_address: str
    campaign_id: int
    name: Optional[str] = None
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


@app.post("/api/faucethub/campaign")
async def register_own_campaign(req: FaucetCampaignRequest, x_session_token: Optional[str] = Header(None)):
    """A faucet registers the Solana campaign it opened itself, without the operator token.

    Nothing is taken on the faucet's word: the campaign account is read from
    Solana, its sponsor must be the Solana wallet this faucet linked (that link
    already proved key ownership on both sides), and its operator must be the
    key this server publishes roots with. A campaign naming any other operator
    accrues rewards no batch can ever pay.
    """
    import solana_settlement as chain

    try:
        faucet = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if req.campaign_id <= 0:
        raise HTTPException(status_code=400, detail="campaign_id must be positive")

    conn = get_db_connection()
    try:
        if not conn.execute("SELECT 1 FROM faucet_registry WHERE wallet_address = ?", (faucet,)).fetchone():
            raise HTTPException(status_code=404, detail="Faucet not registered")
        link = conn.execute("SELECT solana_address FROM solana_links WHERE user_address = ?", (faucet,)).fetchone()
    finally:
        conn.close()
    if not link:
        raise HTTPException(status_code=400,
                            detail="Link this faucet's Solana wallet first (/api/solana/link); "
                                   "the campaign must be opened by that wallet")
    sponsor = link["solana_address"]

    require_action_signature(
        faucet,
        settlement.faucet_campaign_message(faucet, req.campaign_id, sponsor, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    operador = (os.getenv("SOLANA_OPERATOR_PUBKEY") or "").strip()
    if not operador:
        raise HTTPException(status_code=503,
                            detail="Self-registration is closed: this server has no publishing key configured")

    try:
        idl = chain.load_idl()
        pid = chain.program_id(idl)
        data = chain.fetch_accounts(chain.default_rpc_url(),
                                    [chain.campaign_pda(pid, chain.Pubkey.from_string(sponsor), req.campaign_id)])[0]
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Could not read the campaign on Solana: {e}")
    if data is None:
        raise HTTPException(status_code=404,
                            detail=f"No campaign {req.campaign_id} opened by {sponsor} on Solana")
    marca = next(bytes(a["discriminator"]) for a in idl["accounts"] if a["name"] == "Campaign")
    if data[:8] != marca:
        raise HTTPException(status_code=400, detail="That address holds no Campaign account")
    campanha = chain.decode_campaign(data)
    if campanha["closed"]:
        raise HTTPException(status_code=400, detail="That campaign is closed on Solana")
    if campanha["operator"] != operador:
        raise HTTPException(status_code=400,
                            detail=f"The campaign's operator is {campanha['operator']}, not this server's "
                                   f"publishing key {operador}; no batch could ever pay it")
    conferir_mint_na_cadeia(campanha["mint"])

    nome = clean_campaign_name(req.name)
    conn = get_db_connection()
    try:
        # O id se repete entre patrocinadores na Solana, mas aqui e chave.
        # Sem esta recusa, uma torneira tomaria a linha de outra campanha.
        dono = conn.execute("SELECT sponsor FROM settlement_campaigns WHERE campaign_id = ?",
                            (req.campaign_id,)).fetchone()
        if dono and dono["sponsor"] != sponsor:
            raise HTTPException(status_code=409,
                                detail=f"Campaign id {req.campaign_id} is already registered to another sponsor")
        _gravar_campanha(conn, req.campaign_id, sponsor, campanha["mint"], nome)
        conn.execute("INSERT OR IGNORE INTO campaign_faucets (campaign_id, faucet_wallet, enrolled_at) "
                     "VALUES (?, ?, ?)", (req.campaign_id, faucet, int(_time.time())))
        conn.commit()
    finally:
        conn.close()
    return {"status": "registered", "campaign_id": req.campaign_id, "sponsor": sponsor,
            "mint": campanha["mint"], "faucet": faucet, "name": nome}


CAMPAIGN_PREPARE_HOURLY_PER_IP = int(os.getenv("CAMPAIGN_PREPARE_HOURLY_PER_IP", "30"))


def _sponsor_da_torneira(faucet: str) -> str:
    """A carteira Solana vinculada a torneira, que e quem patrocina a campanha dela."""
    conn = get_db_connection()
    try:
        if not conn.execute("SELECT 1 FROM faucet_registry WHERE wallet_address = ?", (faucet,)).fetchone():
            raise HTTPException(status_code=404, detail="Faucet not registered")
        link = conn.execute("SELECT solana_address FROM solana_links WHERE user_address = ?", (faucet,)).fetchone()
    finally:
        conn.close()
    if not link:
        raise HTTPException(status_code=400,
                            detail="Link this faucet's Solana wallet first (/api/solana/link); "
                                   "the vault is opened and funded by that wallet")
    return link["solana_address"]


@app.get("/api/faucethub/campaign/prepare")
async def prepare_own_campaign(request: Request, wallet_address: str, mint: str, amount: int,
                               monthly_cap: int = 0, campaign_id: Optional[int] = None):
    """The transaction that opens and funds a faucet's own vault, or only funds it -- unsigned.

    Without campaign_id it opens a new campaign and funds it; with one, it adds
    to that campaign's vault. The faucet's linked Solana wallet signs it and pays
    the fee in the browser. This server signs nothing and moves nothing: the
    transaction only spends from the wallet that signs it, into a vault only that
    wallet's campaign can pay from. After it lands, POST /api/faucethub/campaign
    registers the campaign and POST /api/faucethub/campaign/{id}/budget sets its pace.
    """
    import base64
    import solana_settlement as chain
    from solders.hash import Hash
    from solders.message import Message
    from solders.pubkey import Pubkey
    from solders.transaction import Transaction

    if not within_rate("campaign-prepare", request.client.host, CAMPAIGN_PREPARE_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many vault transactions prepared from here this hour.")
    try:
        faucet = normalize_address(wallet_address)
        mint_pk = Pubkey.from_string(mint.strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be positive, in the token's base units")
    sponsor = _sponsor_da_torneira(faucet)
    sponsor_pk = Pubkey.from_string(sponsor)
    abre = campaign_id is None

    conn = get_db_connection()
    try:
        if abre:
            operador = (os.getenv("SOLANA_OPERATOR_PUBKEY") or "").strip()
            if not operador:
                raise HTTPException(status_code=503,
                                    detail="Opening a vault is closed: this server has no publishing key configured")
            if monthly_cap <= 0:
                raise HTTPException(status_code=400, detail="monthly_cap must be positive to open a vault")
            # O id so precisa ser unico aqui: na Solana ele ja e unico por patrocinador.
            campaign_id = int(_time.time())
            while conn.execute("SELECT 1 FROM settlement_campaigns WHERE campaign_id = ?", (campaign_id,)).fetchone():
                campaign_id += 1
        else:
            row = conn.execute("SELECT sponsor, mint FROM settlement_campaigns WHERE campaign_id = ?",
                               (campaign_id,)).fetchone()
            if not row or row["sponsor"] != sponsor:
                raise HTTPException(status_code=404,
                                    detail=f"Campaign {campaign_id} is not this faucet's campaign")
            if row["mint"] != str(mint_pk):
                raise HTTPException(status_code=400, detail=f"Campaign {campaign_id} pays in {row['mint']}")
    finally:
        conn.close()

    conferir_mint_na_cadeia(str(mint_pk))
    rpc_url = chain.default_rpc_url()
    source = chain.associated_token_address(sponsor_pk, mint_pk)
    try:
        held = chain.token_balance(rpc_url, source)
    except chain.ChainError:
        held = 0  # a conta de token nao existe: a carteira nunca teve este token
    if held < amount:
        raise HTTPException(status_code=400,
                            detail=f"The wallet {sponsor} holds {held} of this token in base units; "
                                   f"the deposit is {amount}")

    idl = chain.load_idl()
    pid = chain.program_id(idl)
    instructions = []
    period_cap = 0
    if abre:
        # O teto na Solana e o limite de estrago de uma chave de publicacao
        # roubada, nao a politica. Ele tem de ficar acima do teto mensal do
        # servidor, ou raiz honesta e recusada. Duas vezes o mes cobre um
        # periodo de 30 dias que pega o fim de um mes e o comeco do outro.
        # ponytail: a sobra de um mes parado pode passar disso; se uma raiz for
        # recusada por period_cap, subir este fator ou abrir sem teto (0).
        period_cap = 2 * monthly_cap
        instructions.append(chain.create_campaign(idl, sponsor_pk, mint_pk, campaign_id,
                                                  Pubkey.from_string(operador), period_cap,
                                                  chain.PERIOD_30_DAYS))
    instructions.append(chain.fund_campaign(idl, sponsor_pk, mint_pk, source, campaign_id, amount))
    blockhash = _rpc_or_503(chain, "getLatestBlockhash", [{"commitment": "finalized"}])["value"]["blockhash"]
    message = Message.new_with_blockhash(instructions, sponsor_pk, Hash.from_string(blockhash))
    return {
        "transaction": base64.b64encode(bytes(Transaction.new_unsigned(message))).decode(),
        "campaign_id": campaign_id,
        "opens": abre,
        "sponsor": sponsor,
        "mint": str(mint_pk),
        "amount": amount,
        "period_cap": period_cap,
        "vault": str(chain.vault_pda(pid, chain.campaign_pda(pid, sponsor_pk, campaign_id))),
    }


class FaucetBudgetRequest(BaseModel):
    wallet_address: str
    monthly_cap: int
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None


def _gravar_orcamento(conn, campaign_id, total_budget, monthly_cap, funding, ends_at):
    # O que ja foi gasto fica: mudar o orcamento nao devolve o que foi prometido.
    conn.execute(
        "INSERT INTO campaign_budget (campaign_id, total_budget, monthly_cap, month_key, funding, ends_at) "
        "VALUES (?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(campaign_id) DO UPDATE SET total_budget = excluded.total_budget, "
        "monthly_cap = excluded.monthly_cap, funding = excluded.funding, ends_at = excluded.ends_at",
        (campaign_id, total_budget, monthly_cap, _month_key(int(_time.time())), funding, ends_at),
    )


@app.post("/api/faucethub/campaign/{campaign_id}/budget")
async def set_own_campaign_budget(campaign_id: int, req: FaucetBudgetRequest,
                                  x_session_token: Optional[str] = Header(None)):
    """A faucet sets the monthly pace of its own campaign; the total is read on Solana.

    The total budget is what the vault holds plus what it already paid out, so
    the server can never promise more than the vault can pay -- whatever the
    faucet types. Calling it again after a top-up raises the total with the vault.
    """
    import solana_settlement as chain
    from solders.pubkey import Pubkey

    try:
        faucet = normalize_address(req.wallet_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if req.monthly_cap <= 0:
        raise HTTPException(status_code=400, detail="monthly_cap must be positive, in the token's base units")
    sponsor = _sponsor_da_torneira(faucet)

    conn = get_db_connection()
    try:
        row = conn.execute("SELECT sponsor FROM settlement_campaigns WHERE campaign_id = ?",
                           (campaign_id,)).fetchone()
        enrolled = conn.execute("SELECT 1 FROM campaign_faucets WHERE campaign_id = ? AND faucet_wallet = ?",
                                (campaign_id, faucet)).fetchone()
    finally:
        conn.close()
    if not row or row["sponsor"] != sponsor or not enrolled:
        raise HTTPException(status_code=404, detail=f"Campaign {campaign_id} is not this faucet's campaign")

    require_action_signature(
        faucet,
        settlement.faucet_budget_message(faucet, campaign_id, req.monthly_cap, CHAIN_ID, req.sig_timestamp or 0),
        req.signature, req.sig_timestamp, x_session_token
    )

    rpc_url = chain.default_rpc_url()
    try:
        pid = chain.program_id(chain.load_idl())
        campaign = chain.campaign_pda(pid, Pubkey.from_string(sponsor), campaign_id)
        data = chain.fetch_accounts(rpc_url, [campaign])[0]
        on_chain = chain.decode_campaign(data) if data else None
        vault = chain.token_balance(rpc_url, chain.vault_pda(pid, campaign)) if on_chain else 0
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Could not read the vault on Solana: {e}")
    if not on_chain:
        raise HTTPException(status_code=404, detail=f"No campaign {campaign_id} opened by {sponsor} on Solana")
    total = vault + on_chain["paid"]
    if total <= 0:
        raise HTTPException(status_code=400, detail="The vault is empty: fund it before setting a budget")
    monthly = min(req.monthly_cap, total)

    conn = get_db_connection()
    try:
        _gravar_orcamento(conn, campaign_id, total, monthly, "vault", None)
        conn.commit()
    finally:
        conn.close()
    return {"status": "set", "campaign_id": campaign_id, "total_budget": total, "monthly_cap": monthly,
            "vault": vault, "paid": on_chain["paid"]}


class TokenRegisterRequest(BaseModel):
    mint: str
    cluster: str = "devnet"
    note: Optional[str] = None


@app.post("/api/solana/token")
async def register_token(req: TokenRegisterRequest, x_operator_token: Optional[str] = Header(None)):
    """Registra um token depois de conferi-lo na cadeia.

    Nada aqui e digitado. Decimais e programa vem da conta do mint; nome e
    simbolo dos metadados Metaplex, quando alguem os criou. Um mint que nao
    existe naquele cluster e recusado, e um Token-2022 entra marcado como nao
    liquidavel em vez de ficar de fora: saber que um token conhecido nao serve,
    e por que, vale mais do que a ausencia dele na lista.
    """
    require_operator(x_operator_token)

    import solana_settlement as chain
    from solders.pubkey import Pubkey

    try:
        mint = Pubkey.from_string(req.mint.strip())
    except Exception:
        raise HTTPException(status_code=400, detail="That is not a Solana address")

    rpc_url = {
        "devnet": "https://api.devnet.solana.com",
        "mainnet-beta": "https://api.mainnet-beta.solana.com",
        "testnet": "https://api.testnet.solana.com",
    }.get(req.cluster)
    if not rpc_url:
        raise HTTPException(status_code=400, detail="cluster must be devnet, testnet or mainnet-beta")

    try:
        info = chain.rpc(rpc_url, "getAccountInfo", [str(mint), {"encoding": "jsonParsed"}])["value"]
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Could not read {req.cluster}: {e}")
    if not info:
        raise HTTPException(status_code=404, detail=f"No account at {mint} on {req.cluster}")

    parsed = (info.get("data") or {}).get("parsed") or {}
    if parsed.get("type") != "mint":
        raise HTTPException(status_code=400, detail="That address is not a token mint")

    owner = info["owner"]
    settleable = owner == str(chain.TOKEN_PROGRAM)
    meta = None
    try:
        meta = chain.mint_metadata(rpc_url, mint)
    except Exception:
        pass

    conn = get_db_connection()
    conn.execute(
        """INSERT INTO token_registry
               (mint, cluster, name, symbol, decimals, token_program, settleable, note, added_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(mint) DO UPDATE SET
               cluster = excluded.cluster, name = excluded.name, symbol = excluded.symbol,
               decimals = excluded.decimals, token_program = excluded.token_program,
               settleable = excluded.settleable, note = excluded.note""",
        (str(mint), req.cluster, (meta or {}).get("name"), (meta or {}).get("symbol"),
         parsed["info"]["decimals"], owner, 1 if settleable else 0, req.note,
         int(_time.time())),
    )
    conn.commit()
    conn.close()
    return {
        "mint": str(mint), "cluster": req.cluster,
        "name": (meta or {}).get("name"), "symbol": (meta or {}).get("symbol"),
        "decimals": parsed["info"]["decimals"], "settleable": settleable,
        "reason": None if settleable else
                  "Token-2022: a transfer fee would debit the vault more than the leaf paid",
    }


@app.get("/api/solana/tokens")
async def list_tokens():
    """Os tokens que esta rede sabe liquidar, com o que foi lido da cadeia."""
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM token_registry ORDER BY settleable DESC, symbol IS NULL, symbol"
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    return {"tokens": [dict(r) for r in rows]}


@app.get("/api/solana/holdings/{address}")
async def get_campaign_holdings(address: str, request: Request):
    """O que este usuario ganhou de campanha, e onde cada parte esta.

    Tres estados, porque a diferenca entre eles e a diferenca entre promessa e
    pagamento:

      credited  -- creditado aqui, ainda fora de qualquer raiz
      published -- dentro de uma raiz que esta na Solana, sacavel
      collected -- ja sacado, na carteira do usuario

    `collected` vem do bitmap da raiz na cadeia, entao e a Solana dizendo, nao
    este servidor. Quando a cadeia nao responde ele fica nulo e a tela diz que
    nao sabe, em vez de contar como nao sacado.

    Esse paragrafo descrevia uma intencao e nao o codigo ate 23/10/2026:
    `collected` nascia 0 e nenhuma linha o incrementava, entao o que ja estava
    sacado seguia somado em `published` e a tela oferecia saque de valor que ja
    tinha saido. Quem clicasse levava "already withdrawn" do programa sem
    entender por que. Agora o numero vem de `_batches_claimed`.
    """
    # Quatro tabelas em JOIN por chamada, e nada pacseava isto: 40 de 40
    # rajadas passaram na auditoria. O inventario de endpoints nao pegou porque
    # ele audita autorizacao em rotas que mudam estado, e esta e um GET.
    if not within_rate("holdings", request.client.host, HOLDINGS_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many reads from here this hour.")

    try:
        user = normalize_address(address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    conn = get_db_connection()
    c = conn.cursor()
    try:
        rows = c.execute(
            """SELECT r.campaign_id, r.amount, r.batch_id, r.solana_address,
                      b.published_signature, b.root, b.root_index,
                      sc.mint, sc.name AS campaign_name, sc.retired_at, t.name, t.symbol, t.decimals
                 FROM settlement_rewards r
                 LEFT JOIN settlement_batches b   ON b.id = r.batch_id
                 LEFT JOIN settlement_campaigns sc ON sc.campaign_id = r.campaign_id
                 LEFT JOIN token_registry t        ON t.mint = sc.mint
                WHERE r.user_address = ?""",
            (user,),
        ).fetchall()
    except sqlite3.OperationalError as e:
        # Nao basta devolver vazio: vazio aqui significa "voce nao tem nada a
        # receber", e uma tabela que falta produz exatamente essa frase para
        # quem tem. Com log, a proxima vez vira uma linha no diario em vez de
        # uma reclamacao de que o saldo desapareceu.
        audit_logger.error(
            f"holdings query failed for {user}: {e} -- answering as if the account "
            f"were empty, which it may not be"
        )
        rows = []

    # Quais lotes publicados este usuario tem, e com qual carteira cada um foi
    # construido. A carteira vem da linha, nao do vinculo atual: uma raiz paga
    # a carteira para a qual foi feita, e quem revinculou depois ainda sacou
    # naquela.
    lotes: Dict[int, tuple] = {}
    for row in rows:
        if row["batch_id"] is not None and row["published_signature"] and row["solana_address"]:
            lotes.setdefault(
                row["batch_id"],
                (row["campaign_id"], row["root"], row["solana_address"]),
            )
    sacado = _batches_claimed(c, lotes)
    conn.close()

    por_token: Dict[str, dict] = {}
    for row in rows:
        mint = row["mint"] or "unknown"
        slot = por_token.setdefault(mint, {
            "mint": mint,
            "name": row["name"],
            "symbol": row["symbol"],
            "decimals": row["decimals"] if row["decimals"] is not None else 6,
            "campaigns": [],
            "credited": 0, "published": 0, "collected": 0,
            # Aposentada so quando o mint nao e token na Solana
            # (scripts/retire_dead_campaigns.py): saldo impagavel, e a tela
            # precisa dizer isso em vez de "token sem nome".
            "retired": False,
        })
        if row["retired_at"]:
            slot["retired"] = True
        rotulo = campaign_label(row["campaign_name"], row["name"], row["symbol"],
                                row["campaign_id"])
        if not any(x["id"] == row["campaign_id"] for x in slot["campaigns"]):
            slot["campaigns"].append({
                "id": row["campaign_id"],
                "name": row["campaign_name"],
                "label": rotulo,
            })
        if row["batch_id"] is None:
            slot["credited"] += row["amount"]
        elif row["published_signature"]:
            estado = sacado.get(row["batch_id"])
            if estado is True:
                slot["collected"] += row["amount"]
            else:
                # Sacavel, ou indeterminado. Nos dois casos o valor segue em
                # `published`; a diferenca e que o indeterminado marca o token,
                # e logo abaixo o `collected` dele vira nulo.
                slot["published"] += row["amount"]
                if estado is None:
                    slot["_incerto"] = True
        else:
            # Em lote fechado e ainda nao publicado: prometido aqui e em lugar
            # nenhum na cadeia. Conta como creditado, que e o estado honesto.
            slot["credited"] += row["amount"]

    # Um `collected` parcial seria pior que nenhum: a tela o leria como total e
    # diria que o usuario sacou menos do que sacou. Entao basta um lote sem
    # resposta da cadeia para o token inteiro dizer "nao sei".
    for slot in por_token.values():
        if slot.pop("_incerto", False):
            slot["collected"] = None

    return {"address": user, "tokens": list(por_token.values())}


@app.get("/api/solana/history/{address}")
async def get_campaign_history(address: str, request: Request, limit: int = 200):
    """Cada credito de campanha deste usuario, e de qual torneira ele veio.

    `/api/solana/holdings` responde "quanto", somado por token. Esta responde
    "de onde", linha a linha, que e a pergunta que vem primeiro quando alguem
    reconhece o valor e nao reconhece a origem.

    `faucet_wallet` e nulo em tres casos honestos, e a tela precisa distingui-
    los de um nome faltando:

      - credito direto do operador por `/api/solana/reward`, que nao passa por
        torneira nenhuma;
      - a parcela da tesouraria, pelo mesmo motivo;
      - qualquer linha anterior a 23/10/2026, porque ate esse dia a coluna nao
        existia e `_campaign_drip` descartava a torneira que tinha em maos.

    O ultimo caso nao tem conserto retroativo: `campaign_claim_cooldown` guarda
    so o ULTIMO claim de cada trio, entao reconstruir o historico por ela seria
    chute com aparencia de registro.
    """
    if not within_rate("holdings", request.client.host, HOLDINGS_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many reads from here this hour.")
    try:
        user = normalize_address(address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    conn = get_db_connection()
    c = conn.cursor()
    try:
        try:
            rows = c.execute(
                """SELECT r.campaign_id, r.amount, r.created_at, r.batch_id,
                          r.solana_address, r.faucet_wallet,
                          b.published_signature, b.root, b.root_index,
                          sc.mint, sc.name AS campaign_name,
                          t.name AS token_name, t.symbol, t.decimals
                     FROM settlement_rewards r
                     LEFT JOIN settlement_batches b   ON b.id = r.batch_id
                     LEFT JOIN settlement_campaigns sc ON sc.campaign_id = r.campaign_id
                     LEFT JOIN token_registry t        ON t.mint = sc.mint
                    WHERE r.user_address = ?
                    ORDER BY r.created_at DESC, r.id DESC
                    LIMIT ?""",
                (user, max(1, min(limit, 500))),
            ).fetchall()
        except sqlite3.OperationalError as e:
            # Vazio aqui le-se "voce nunca recebeu nada", que e exatamente o que
            # uma tabela faltando produz para quem recebeu bastante.
            audit_logger.error(
                f"history query failed for {user}: {e} -- answering as if the account "
                f"had never been credited, which it may well have been"
            )
            rows = []

        # O nome da torneira vai numa consulta separada de proposito. Juntar o
        # `faucet_registry` na query acima significa que, se essa tabela faltar,
        # o OperationalError leva o historico INTEIRO junto -- o usuario ficaria
        # sem extrato por causa de um rotulo. Aqui a falta custa o nome e nada
        # mais.
        torneiras: Dict[str, tuple] = {}
        carteiras = {row["faucet_wallet"] for row in rows if row["faucet_wallet"]}
        if carteiras:
            try:
                marcas = ",".join("?" * len(carteiras))
                for nome, site, carteira in c.execute(
                    f"SELECT name, site_url, LOWER(wallet_address) FROM faucet_registry "
                    f"WHERE LOWER(wallet_address) IN ({marcas})",
                    tuple(carteiras),
                ):
                    torneiras[carteira] = (nome, site)
            except sqlite3.OperationalError as e:
                audit_logger.warning(f"faucet names unavailable for history: {e}")

        lotes: Dict[int, tuple] = {}
        for row in rows:
            if row["batch_id"] is not None and row["published_signature"] and row["solana_address"]:
                lotes.setdefault(
                    row["batch_id"],
                    (row["campaign_id"], row["root"], row["solana_address"]),
                )
        sacado = _batches_claimed(c, lotes)
    finally:
        conn.close()

    entradas = []
    for row in rows:
        if row["batch_id"] is None:
            estado = "credited"
        elif not row["published_signature"]:
            estado = "credited"          # lote fechado, raiz em lugar nenhum
        else:
            marcado = sacado.get(row["batch_id"])
            estado = "collected" if marcado is True else (
                "published" if marcado is False else "unknown")
        nome, site = torneiras.get(row["faucet_wallet"] or "", (None, None))
        entradas.append({
            "campaign_id": row["campaign_id"],
            "campaign_label": campaign_label(row["campaign_name"], row["token_name"],
                                             row["symbol"], row["campaign_id"]),
            "faucet_wallet": row["faucet_wallet"],
            "faucet_name": nome,
            "faucet_site": site,
            "amount": row["amount"],
            "symbol": row["symbol"],
            "decimals": row["decimals"] if row["decimals"] is not None else 6,
            "created_at": row["created_at"],
            "paid_to": row["solana_address"],
            "batch_id": row["batch_id"],
            "root_index": row["root_index"],
            "state": estado,
        })
    return {"address": user, "entries": entradas}


@app.get("/api/solana/campaigns")
async def list_campaigns(include_retired: bool = False):
    """As campanhas, com o rotulo que as telas exibem.

    As aposentadas ficam de fora por omissao. Elas nao sao apagadas: continuam
    respondendo em /api/solana/ledger/{id} e aparecem com include_retired=1.
    Uma campanha cujo mint nao e um mint nunca podera pagar ninguem, e manter
    nove dessas numa lista de vinte e oito faz o operador procurar as reais
    entre entulho.
    """
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        """SELECT sc.campaign_id, sc.sponsor, sc.mint, sc.registered_at, sc.name,
                  sc.retired_at, sc.retired_reason, t.name, t.symbol,
                  sc.liquidity_paused_at, sc.liquidity_reason
             FROM settlement_campaigns sc
             LEFT JOIN token_registry t ON t.mint = sc.mint
            ORDER BY sc.campaign_id"""
    )
    rows = c.fetchall()
    conn.close()

    import solana_settlement as chain
    visiveis = [r for r in rows if include_retired or not r["retired_at"]]
    emissao = autoridade_de_emissao(chain, [r["mint"] for r in visiveis])
    # ponytail: deduz a rede pela URL do RPC. Um RPC de mainnet sem "mainnet" no
    # nome aparece como teste -- erra para o lado do aviso. Trocar por
    # SOLANA_CLUSTER se isso acontecer.
    rede_de_teste = "mainnet" not in chain.default_rpc_url()

    saida = []
    for r in visiveis:
        saida.append({
            "campaign_id": r["campaign_id"],
            "sponsor": r["sponsor"],
            "mint": r["mint"],
            "registered_at": r["registered_at"],
            "name": r["name"],
            # O mesmo rotulo do dashboard, montado no mesmo lugar.
            "label": campaign_label(r["name"], r[7], r["symbol"], r["campaign_id"]),
            "retired_at": r["retired_at"],
            "retired_reason": r["retired_reason"],
            # True: o emissor ainda pode criar mais tokens e diluir o que o
            # usuario ganhou. None: a cadeia nao respondeu, nao e "fechada".
            "mint_authority_active": emissao.get(r["mint"]),
            "test_token": rede_de_teste,
            "liquidity_paused_at": r["liquidity_paused_at"],
            "liquidity_reason": r["liquidity_reason"],
        })
    return {"campaigns": saida, "include_retired": include_retired,
            "test_network": rede_de_teste}


def autoridade_de_emissao(chain, mints) -> dict:
    """mint -> True (emissao aberta), False (revogada) ou None (nao deu para ler).

    Passo 2 do filtro anti-fraude: o usuario ve, antes de ganhar um token, se
    quem o emitiu ainda pode criar mais dele. Uma chamada so a Solana para todas
    as campanhas, lida a cada pedido, porque a autoridade pode ser revogada
    depois do registro.
    """
    from solders.pubkey import Pubkey
    validos = {}
    for m in set(mints):
        try:
            validos[m] = Pubkey.from_string(m)
        except Exception:
            pass
    # ponytail: getMultipleAccounts aceita ate 100 contas; partir em blocos
    # quando houver mais de 100 mints vivos.
    try:
        dados = chain.fetch_accounts(chain.default_rpc_url(), list(validos.values()))
    except Exception:
        return {}
    # Conta de mint SPL (82 bytes): os 4 primeiros dizem se ha autoridade de emissao.
    return {m: (int.from_bytes(d[:4], "little") != 0 if d and len(d) == 82 else None)
            for m, d in zip(validos, dados)}


class SolanaLinkRequest(BaseModel):
    address: str
    solana_address: str
    signature: Optional[str] = None
    sig_timestamp: Optional[int] = None
    solana_signature: Optional[str] = None
    solana_sig_timestamp: Optional[int] = None


def require_solana_ownership(
    solana_address: str, message: str, signature: Optional[str], sig_timestamp: Optional[int]
):
    """Proves the user controls the Solana wallet, not merely that they named it.

    The FaucetChain signature says who chose the wallet. This one says who holds
    its key. Both matter: a reward inside a published root pays the address on
    the leaf and nothing can redirect it afterwards, so a wallet named by typo
    is money burned.

    `signature` is the raw 64-byte ed25519 signature, base64 encoded -- the same
    encoding the relayer already uses for transactions, so the browser needs no
    base58 library.
    """
    if not signature:
        raise HTTPException(
            status_code=401,
            detail="Sign the link with the Solana wallet as well, to prove you control it.",
        )
    import base64

    # Its own timestamp, not the FaucetChain one: a custodial account signs no
    # EIP-191 message at all and would arrive here with none.
    if not sig_timestamp:
        raise HTTPException(status_code=401, detail="Missing timestamp on the wallet proof")
    if abs(int(_time.time()) - int(sig_timestamp)) > SIGNATURE_MAX_AGE:
        raise HTTPException(status_code=401, detail="The wallet proof expired. Sign again.")

    try:
        from solders.pubkey import Pubkey
        from solders.signature import Signature
    except ImportError:
        raise HTTPException(status_code=503, detail="solders is not installed on the sequencer")

    try:
        raw = base64.b64decode(signature, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Malformed Solana signature")
    if len(raw) != 64:
        raise HTTPException(status_code=400, detail="A Solana signature is 64 bytes")

    try:
        parsed = Signature.from_bytes(raw)
        owner = Pubkey.from_string(solana_address)
    except Exception:
        raise HTTPException(status_code=400, detail="Malformed Solana signature")

    if not parsed.verify(owner, message.encode("utf-8")):
        # Worth a line: it is either someone forging, or the two sides built
        # different sentences — and the second is invisible without this.
        audit_logger.warning(
            f"Wallet proof rejected for {solana_address}: signed sentence was "
            f"{message!r}"
        )
        raise HTTPException(
            status_code=401,
            detail="That signature does not come from the wallet being linked.",
        )


def address_from_solana_wallet(solana_address: str) -> str:
    """The FaucetChain address that belongs to a Solana wallet.

    Derived rather than stored: the last 20 bytes of keccak256 over the public
    key, which is how Ethereum derives an address from one. The wallet is the
    account, so the same Phantom reaches the same account on any machine, with
    no password to lose and nothing to recover.
    """
    from Crypto.Hash import keccak as _keccak

    digest = _keccak.new(digest_bits=256)
    digest.update(settlement.decode_pubkey(solana_address))
    return "0x" + digest.hexdigest()[-40:]


class TelegramAuthRequest(BaseModel):
    """Exactly what Telegram's Login Widget hands the browser, untouched.

    It arrives as a flat map because the HMAC covers every field Telegram sent,
    including ones this server does not read. Naming them here and dropping the
    rest would change the string the signature is over, and an honest login
    would stop verifying.
    """
    payload: dict


@app.post("/api/auth/telegram")
async def sign_in_with_telegram(req: TelegramAuthRequest, request: Request):
    """Create or reach an account by proving Telegram signed for you.

    Telegram keys an HMAC with the bot token, so the proof is arithmetic over
    data this server already holds: no call out, nothing to trust in between,
    and no window where a browser's word stands in for a platform's.

    That distinction is why this endpoint exists rather than a button. The
    previous attempt at social sign-in here minted an identity in the browser
    and the server took it, which is how a string that was not an address
    became an account.
    """
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")

    try:
        telegram_id = social_auth.verify_telegram(req.payload)
    except social_auth.SocialAuthError as e:
        raise HTTPException(status_code=401, detail=str(e))

    derived = social_auth.account_for("telegram", telegram_id)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT address FROM social_identities WHERE provider = ? AND provider_id = ?",
        ("telegram", telegram_id),
    )
    row = c.fetchone()
    account = row[0] if row else derived
    now = int(_time.time())

    c.execute("SELECT 1 FROM users WHERE wallet_address = ?", (account,))
    if not c.fetchone():
        # No password reaches this account: Telegram is the only way in, so the
        # column holds a value no hash can ever match.
        c.execute(
            "INSERT INTO users (email, password_hash, wallet_address, created_at) "
            "VALUES (?, ?, ?, ?)",
            (f"telegram_{telegram_id}@social.faucetchain.local", "!", account, now),
        )
    if not row:
        c.execute(
            "INSERT INTO social_identities (provider, provider_id, address, verified_at) "
            "VALUES (?, ?, ?, ?)",
            ("telegram", telegram_id, account, now),
        )
    conn.commit()
    conn.close()

    session = issue_session(account)
    return {
        "status": "success",
        "wallet_address": account,
        "provider": "telegram",
        **session,
    }


# Para onde o Google devolve o navegador. Tem de bater exatamente com o que
# estiver cadastrado no console do Google -- e a unica coisa aqui que nao da
# para descobrir sozinho, e um caractere de diferenca recusa o login inteiro.
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI", "https://www.faucetchain.com.br/api/auth/google/callback")

# Quanto tempo um login iniciado pode levar para voltar. Cinco minutos cobre
# digitar senha e segundo fator sem deixar um `state` capturado valer o dia.
GOOGLE_STATE_TTL = int(os.getenv("GOOGLE_STATE_TTL", "300"))


def init_google_states_table():
    conn = get_db_connection()
    try:
        # O `state` que foi para o Google, para reconhecer a volta. Guardado e
        # nao assinado porque ele precisa ser de uso UNICO: assinatura prova
        # origem e nao impede repeticao, e um `state` repetivel deixa a mesma
        # volta ser jogada duas vezes.
        conn.execute('''
            CREATE TABLE IF NOT EXISTS google_states (
                state        TEXT PRIMARY KEY,
                created_at   INTEGER NOT NULL,
                -- Nulo quando e um login. Preenchido quando uma conta que ja
                -- existe esta vinculando o Google a ela: e o que diz, na
                -- volta, que isto nao e para criar conta nova.
                link_account TEXT
            )
        ''')
        conn.commit()
    finally:
        conn.close()


def _migrar_google_states():
    """link_account em bancos que nasceram antes dela."""
    conn = get_db_connection()
    try:
        colunas = {r[1] for r in conn.execute("PRAGMA table_info(google_states)")}
        if colunas and "link_account" not in colunas:
            conn.execute("ALTER TABLE google_states ADD COLUMN link_account TEXT")
            conn.commit()
    except sqlite3.OperationalError:
        pass
    finally:
        conn.close()


@app.on_event("startup")
async def startup_google_states():
    try:
        init_google_states_table()
        _migrar_google_states()
    except Exception as e:
        print(f"\u26a0\ufe0f Failed to init google_states table: {e}")


@app.get("/api/auth/google/start")
async def google_sign_in_start(request: Request,
                               x_session_token: Optional[str] = Header(None),
                               link: int = 0):
    """Comeca o login com Google mandando o navegador para la.

    Redirecionamento, e nao o botao de popup que quase todo mundo usa. O popup
    exige o script do Google na nossa pagina e `connect-src` aberto para
    accounts.google.com -- e com o token de sessao ainda vivendo no
    localStorage, `connect-src 'self'` e justamente o que impede um XSS de
    mandar esse token para fora. O redirecionamento custa um carregamento de
    pagina e mantem isso fechado. No celular ele ainda e melhor: popup e
    bloqueado em boa parte dos navegadores.
    """
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")
    if not social_auth.google_configured():
        raise HTTPException(status_code=503, detail="Google sign-in is not configured on this server")

    # link=1 significa "ja estou dentro e quero prender o Google a ESTA conta".
    # Quem pede isso precisa provar que e dono dela agora, com a sessao -- do
    # contrario qualquer um prenderia o proprio Google a conta alheia e
    # passaria a entrar nela.
    conta_alvo = None
    if link:
        conta_alvo = session_holder(x_session_token)
        if not conta_alvo:
            raise HTTPException(
                status_code=401,
                detail="Sign in first: linking Google needs the account that is being linked.")

    state = secrets.token_urlsafe(24)
    agora = int(_time.time())
    conn = get_db_connection()
    try:
        conn.execute("INSERT INTO google_states (state, created_at, link_account) "
                     "VALUES (?, ?, ?)", (state, agora, conta_alvo))
        # Os vencidos saem agora, que e o momento natural: ninguem varre isto
        # num timer e eles nao servem mais para nada.
        conn.execute("DELETE FROM google_states WHERE created_at < ?",
                     (agora - GOOGLE_STATE_TTL,))
        conn.commit()
    finally:
        conn.close()

    destino = social_auth.google_authorize_url(GOOGLE_REDIRECT_URI, state)

    # O vinculo devolve o endereco; o login devolve o redirecionamento.
    #
    # Nao e capricho: quem pede link=1 precisa mandar X-Session-Token, e uma
    # NAVEGACAO de pagina nao carrega cabecalho nenhum. A tela usava <a href>,
    # o cabecalho nunca chegava, e este endpoint respondia 401 em toda
    # tentativa -- o vinculo nunca funcionou uma vez sequer.
    #
    # Os testes passavam porque mandavam o cabecalho a mao pelo TestClient, que
    # pode fazer o que o navegador nao pode. Era um dublê exercitando um
    # caminho que o produto nao tem.
    #
    # Com JSON, a tela busca com `fetch` (que leva o cabecalho), le o endereco
    # e navega ela mesma. O token continua fora da URL, que e o motivo de ele
    # nao viajar como query: endereco vai para historico, log de servidor e
    # cabecalho Referer.
    if link:
        return {"authorize_url": destino}
    return RedirectResponse(destino, status_code=302)


@app.get("/api/auth/google/callback")
async def google_sign_in_callback(request: Request, code: str = None,
                                  state: str = None, error: str = None):
    """A volta do Google: troca o codigo, alcanca a conta, devolve o navegador.

    O erro nunca vira pagina de erro da API. Quem clicou em "entrar com Google"
    espera voltar para o site; um JSON de 401 no meio do caminho e um beco sem
    saida. Entao tudo volta para a aplicacao, e e ela que conta o que houve.
    """
    def voltar(fragmento: str):
        return RedirectResponse(f"/#{fragmento}", status_code=302)

    # O usuario pode ter clicado em "cancelar" la. Isso nao e falha.
    if error or not code or not state:
        return voltar("google=cancelled")

    agora = int(_time.time())
    conn = get_db_connection()
    try:
        linha = conn.execute(
            "SELECT created_at, link_account FROM google_states WHERE state = ?",
            (state,)).fetchone()
        # Consumido na mesma transacao em que e lido: e o que torna a volta de
        # uso unico. Sem isto, a mesma URL de callback entra de novo.
        conn.execute("DELETE FROM google_states WHERE state = ?", (state,))
        conn.commit()
    finally:
        conn.close()

    if not linha or agora - linha["created_at"] > GOOGLE_STATE_TTL:
        # State desconhecido ou vencido: ou e uma volta forjada, ou alguem
        # demorou demais. Os dois voltam para a tela de entrada.
        return voltar("google=expired")

    try:
        sub, email = social_auth.verify_google_code(code, GOOGLE_REDIRECT_URI)
    except social_auth.SocialAuthError:
        return voltar("google=failed")

    vinculando = linha["link_account"]
    derived = social_auth.account_for("google", sub)
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("SELECT address FROM social_identities WHERE provider = ? AND provider_id = ?",
                  ("google", sub))
        row = c.fetchone()

        if vinculando:
            # Prender a uma conta que ja existe, e so a essa.
            if row and row[0] != vinculando:
                # Mover o vinculo em silencio tiraria a entrada da outra conta
                # e daria a esta o acesso a ela. Recusar e dizer qual e o caso
                # e a unica saida honesta.
                return voltar("google=taken")
            if not row:
                c.execute(
                    "INSERT INTO social_identities (provider, provider_id, address, verified_at) "
                    "VALUES (?, ?, ?, ?)", ("google", sub, vinculando, agora))
                conn.commit()
                audit_logger.info("GOOGLE_LINKED: %s (sub %s)", vinculando, sub)
                return voltar("google=linked")
            return voltar("google=already_linked")

        account = row[0] if row else derived

        c.execute("SELECT 1 FROM users WHERE wallet_address = ?", (account,))
        if not c.fetchone():
            # Nenhuma senha alcanca esta conta: o Google e a unica porta, entao
            # a coluna guarda um valor que nenhum hash iguala.
            #
            # O e-mail guardado e sintetico mesmo quando o Google mandou o
            # real: a coluna e UNIQUE, e o mesmo e-mail em duas contas -- uma
            # por senha, outra por Google -- faria o segundo cadastro falhar
            # com um erro de banco em vez de entrar.
            c.execute(
                "INSERT INTO users (email, password_hash, wallet_address, created_at) "
                "VALUES (?, ?, ?, ?)",
                (f"google_{sub}@social.faucetchain.local", "!", account, agora))
        if not row:
            c.execute(
                "INSERT INTO social_identities (provider, provider_id, address, verified_at) "
                "VALUES (?, ?, ?, ?)", ("google", sub, account, agora))
        conn.commit()
    finally:
        conn.close()

    sessao = issue_session(account)
    # Sem o e-mail. A conta guarda um endereco sintetico de proposito -- o
    # real nunca entra no banco -- e escreve-lo no log guardaria, por outra
    # porta, exatamente o que decidimos nao guardar. A tela de privacidade diz
    # que o e-mail nao e armazenado, e isto e o que torna a frase verdadeira.
    audit_logger.info("GOOGLE_SIGN_IN: %s (sub %s)", account, sub)

    # O token volta no FRAGMENTO, que o navegador nao manda ao servidor nem no
    # Referer. Nao e perfeito -- ele passa pelo historico -- e a aplicacao o
    # apaga da barra assim que le. O conserto de raiz e o mesmo pendente de
    # sempre: sessao em cookie HttpOnly, que tira o token do alcance do script.
    from urllib.parse import urlencode
    return voltar("google=ok&" + urlencode({
        "address": account,
        "session_token": sessao["session_token"],
        "session_expires_at": sessao["session_expires_at"],
    }))


class SolanaAuthRequest(BaseModel):
    solana_address: str
    signature: str
    sig_timestamp: int


def account_reached_by_wallet(wallet: str):
    """The account this Solana wallet reaches, and the one it derives to.

    One function because two used to disagree. `/api/auth/solana` honoured
    `solana_links`; the micro-claim path derived and ignored them. So a partner
    faucet credited the derived account while the screen told the user their
    reward was in the linked one -- and the wallet signs in to the linked one,
    which made the derived account unreachable. Found in production on
    2026-09-26, ledger row 72.

    Returns (account, derived, links).
    """
    derived = address_from_solana_wallet(wallet)
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT user_address FROM solana_links WHERE solana_address = ? ORDER BY linked_at",
            (wallet,),
        ).fetchall()
    finally:
        conn.close()
    return (rows[0][0] if rows else derived), derived, len(rows)


@app.get("/api/auth/solana/{solana_address}")
async def account_for_wallet(solana_address: str):
    """Which account this wallet signs in as.

    Usually the derived one, but a wallet already linked somewhere signs in
    there instead. The browser cannot guess which, and it has to know before it
    signs: the sentence names the account, so signing the wrong one produces a
    valid signature over the wrong words and the server rejects it as forged.

    Nothing here is secret. The derivation is public arithmetic over a public
    key, and the link is already readable through /api/solana/link.
    """
    wallet = solana_address.strip()
    try:
        settlement.decode_pubkey(wallet)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    account, derived, links = account_reached_by_wallet(wallet)

    # `derived` is here so a partner can tell the two cases apart without
    # reimplementing keccak over base58. When it differs from `account`, this
    # wallet was linked to some other account earlier and signs in *there* --
    # which is deliberate, but it means a reward lands somewhere the person may
    # not recognise. The partner should say so on screen rather than let them
    # find out at withdrawal. `links` above 1 is worse: several accounts claim
    # the same wallet, the oldest wins, and that is residue worth cleaning
    # rather than a state to rely on.
    return {
        "account": account,
        "existing": links > 0,
        "derived": derived,
        "links": links,
    }


@app.post("/api/auth/solana")
async def sign_in_with_solana(req: SolanaAuthRequest, request: Request):
    """Create or reach an account by proving you hold a Solana wallet.

    The signed sentence is the one already used to link a wallet, unchanged, so
    there is no second vocabulary for a user to read and no new entry for
    scripts/check_messages.py to keep in step. It names both the account and the
    wallet, and here the account is derived from the wallet, so signing it says
    exactly what happens.

    A wallet already linked to some other account signs in to that account
    instead of to its derived one. Someone who linked Phantom from the payouts
    screen and later signs in with it expects the balance they earned, not an
    empty account that happens to share their key.
    """
    if not within_rate("auth", request.client.host, AUTH_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many attempts from here this hour.")
    solana_address = req.solana_address.strip()
    try:
        settlement.decode_pubkey(solana_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    derived = address_from_solana_wallet(solana_address)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT user_address FROM solana_links WHERE solana_address = ? ORDER BY linked_at LIMIT 1",
        (solana_address,),
    )
    existing = c.fetchone()
    account = existing[0] if existing else derived

    # The proof names the account it is for, so a signature meant for one
    # account cannot be replayed to reach another.
    try:
        require_solana_ownership(
            solana_address,
            settlement.wallet_proof_message(account, solana_address, CHAIN_ID, req.sig_timestamp),
            req.signature,
            req.sig_timestamp,
        )
    except HTTPException:
        conn.close()
        raise

    now = int(_time.time())
    c.execute("SELECT 1 FROM users WHERE wallet_address = ?", (account,))
    if not c.fetchone():
        # The columns cannot be null, and nobody should reach this account with a
        # password: the wallet is the only way in.
        c.execute(
            "INSERT INTO users (email, password_hash, wallet_address, created_at) VALUES (?, ?, ?, ?)",
            (f"solana_{solana_address}@wallet.faucetchain.local",
             hash_password(secrets.token_hex(32)), account, now),
        )
    # Linked at sign-up, so a reward earned here can be paid without a second
    # trip to the payouts screen.
    c.execute(
        """INSERT INTO solana_links (user_address, solana_address, linked_at)
           VALUES (?, ?, ?)
           ON CONFLICT(user_address) DO UPDATE SET solana_address = excluded.solana_address,
                                                   linked_at = excluded.linked_at""",
        (account, solana_address, now),
    )
    conn.commit()
    conn.close()
    return {"status": "success", "wallet_address": account, "solana_address": solana_address,
            **issue_session(account)}


@app.post("/api/solana/link")
async def link_solana_wallet(req: SolanaLinkRequest, x_session_token: Optional[str] = Header(None)):
    """Links a FaucetChain account to the wallet that will withdraw on Solana."""
    user = req.address.strip().lower()
    if not re.fullmatch(r"0x[0-9a-f]{40}", user):
        raise HTTPException(status_code=400, detail="Invalid FaucetChain address")
    solana_address = req.solana_address.strip()
    try:
        settlement.decode_pubkey(solana_address)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    require_action_signature(
        user,
        settlement.link_message(user, solana_address, CHAIN_ID, req.sig_timestamp or 0),
        req.signature,
        req.sig_timestamp,
        x_session_token,
    )
    # A second, separate proof: the first says who chose this wallet, this one
    # says who holds its key. A different verb so neither signature can stand in
    # for the other.
    require_solana_ownership(
        solana_address,
        settlement.wallet_proof_message(
            user, solana_address, CHAIN_ID, req.solana_sig_timestamp or 0
        ),
        req.solana_signature,
        req.solana_sig_timestamp,
    )

    conn = get_db_connection()
    c = conn.cursor()
    # Changing the wallet only affects future batches: a batch already closed
    # has its root on Solana and cannot change who it pays.
    c.execute(
        """INSERT INTO solana_links (user_address, solana_address, linked_at)
           VALUES (?, ?, ?)
           ON CONFLICT(user_address) DO UPDATE SET solana_address = excluded.solana_address,
                                                   linked_at = excluded.linked_at""",
        (user, solana_address, int(_time.time())),
    )
    conn.commit()
    conn.close()
    return {"status": "linked", "address": user, "solana_address": solana_address}


@app.get("/api/solana/link/{address}")
async def get_solana_link(address: str, x_session_token: Optional[str] = Header(None)):
    """Qual carteira Solana recebe por esta conta. So o dono ve.

    A conta desta cadeia e derivada da carteira Solana por keccak256, e keccak
    nao se inverte: de posse de uma carteira qualquer um calcula a conta, e
    isso e publico por construcao. O caminho de volta era inviavel de computar
    -- ate este endpoint, que o entregava de graca a quem perguntasse.

    Com /holdings e /microclaim/balance, que respondem sobre qualquer endereco,
    dava para montar o perfil de uma conta (quanto ganhou, de quais torneiras)
    e terminar com a carteira Solana da pessoa. Saldos publicos sao coerentes
    com um livro-razao publico; correlacionar as duas identidades e outra
    coisa, e estava acontecendo por omissao e nao por decisao.

    Exigir sessao e a decisao: o dono sempre tem uma, e ninguem mais precisa
    desta resposta. Nao fecha o livro-razao, fecha so a ponte entre as duas
    identidades.
    """
    user = address.strip().lower()
    if session_holder(x_session_token) != user:
        raise HTTPException(
            status_code=401,
            detail=(
                "Which Solana wallet an account pays to is visible only to that "
                "account. Sign in as it to read this."
            ),
        )
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT solana_address, linked_at FROM solana_links WHERE user_address = ?", (user,))
    row = c.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="No Solana wallet linked to this address")
    return {"address": user, "solana_address": row[0], "linked_at": row[1]}


# --- The join: a click on a partner faucet drips a campaign budget ----------
# Until now a micro-claim credited $CLAIM on the appchain and stopped there,
# while rewards on Solana existed only because the demo inserted them by hand.
# This is what connects the two: the same click that mints $CLAIM also draws
# from whatever campaigns that faucet is enrolled in.
#
# The rate comes from distribution.py, which holds the arithmetic and pins it
# with a self-check. Everything here is bookkeeping around it.


def _month_key(now: int) -> str:
    return _time.strftime("%Y-%m", _time.gmtime(now))


def _days_left_in_month(now: int) -> int:
    t = _time.gmtime(now)
    last = calendar.monthrange(t.tm_year, t.tm_mon)[1]
    return max(1, last - t.tm_mday + 1)


def _roll_month_if_needed(c, row, now: int):
    """A month that ends unspent carries its remainder into the next one.

    A budget that expires pushes an operator to inflate clicks on the last day.
    A budget that accumulates does not.
    """
    key = _month_key(now)
    if row["month_key"] == key:
        return row["rolled_over"], row["spent_month"]

    allowance = row["monthly_cap"] + row["rolled_over"]
    carried = max(0, allowance - row["spent_month"])
    c.execute(
        "UPDATE campaign_budget SET month_key = ?, rolled_over = ?, spent_month = 0 "
        "WHERE campaign_id = ?",
        (key, carried, row["campaign_id"]),
    )
    return carried, 0


def _migrar_historico_para_compras():
    """item e signature no historico de micro-claims.

    O log existia para CLAIM e WITHDRAW, onde nao ha o que comprar nem o que
    assinar. Uma compra tem as duas coisas, e o parceiro vai procura-las aqui.
    Colunas novas e anulaveis: nada que ja esta gravado muda.
    """
    conn = get_db_connection()
    try:
        existentes = {r[1] for r in conn.execute("PRAGMA table_info(microclaims_history)")}
        for coluna, tipo in (("item", "TEXT"), ("signature", "TEXT")):
            if coluna not in existentes:
                conn.execute(f"ALTER TABLE microclaims_history ADD COLUMN {coluna} {tipo}")
        conn.commit()
    except sqlite3.OperationalError:
        pass          # tabela ainda nao existe; nasce com as colunas certas
    finally:
        conn.close()


SPEND_HEADER = "FaucetChain spend authorization"


def _conferir_assinatura_de_compra(req, faucet_wallet: str):
    """Prova que o DONO do saldo autorizou este gasto, e so este.

    A chave de API diz qual torneira esta falando. Ela nao pode dizer que o
    usuario quis gastar: se vazar, quem a tiver esvazia o saldo de todo mundo
    sem assinar nada. Por isso a assinatura e do usuario, com a carteira
    Solana que ele ja usa na torneira.

    A frase assinada amarra os cinco campos que importam -- torneira, carteira,
    item, valor e este pedido. Assinatura que nao diz o valor serve para
    qualquer valor, e assinatura que nao diz a torneira serve em qualquer
    torneira.
    """
    def recusar(motivo: str):
        # O parceiro procura 401 e a palavra "signature" no detail; o motivo
        # fica junto porque "invalid signature" sem causa e um dia perdido de
        # cada lado descobrindo qual das duas pontas montou a frase diferente.
        raise HTTPException(status_code=401, detail=f"Invalid signature: {motivo}")

    # Sem carteira Solana nao ha chave ed25519 contra a qual conferir. Um
    # endereco 0x e aceito no claim, onde ninguem assina, e nao serve aqui.
    try:
        settlement.decode_pubkey(req.user_wallet.strip())
    except Exception:
        recusar("user_wallet must be the user's Solana address, since that is "
                "the key the signature is checked against")

    esperado = [
        SPEND_HEADER,
        f"faucet: {faucet_wallet.lower()}",
        f"wallet: {req.user_wallet.strip()}",
        f"item: {req.item}",
        None,                                   # amount, comparado como numero
        f"nonce: {req.idempotency_key}",
        f"timestamp: {req.sig_timestamp}",
    ]
    linhas = (req.message or "").split("\n")
    if len(linhas) != len(esperado):
        recusar(f"the signed message must have {len(esperado)} lines, got {len(linhas)}")
    for i, (obtido, quer) in enumerate(zip(linhas, esperado)):
        if quer is None:
            if not obtido.startswith("amount: "):
                recusar("line 5 of the signed message must be the amount")
            try:
                assinado = float(obtido[len("amount: "):])
            except ValueError:
                recusar("the signed amount is not a number")
            # Comparado como numero: 10, 10.0 e 10.0000 sao o mesmo gasto, e
            # formatacao de float e exatamente onde dois clientes divergem.
            if abs(assinado - float(req.amount)) > 1e-9:
                recusar(f"the signed amount ({assinado}) is not the amount being spent "
                        f"({req.amount})")
            continue
        if obtido != quer:
            recusar(f"line {i + 1} of the signed message says {obtido!r}, "
                    f"this request says {quer!r}")

    # A janela e a propria do verificador (SIGNATURE_MAX_AGE), e ele tambem
    # recusa 400 para assinatura malformada. Aqui tudo vira 401 com a palavra
    # que o parceiro procura, sem perder o motivo.
    try:
        require_solana_ownership(req.user_wallet.strip(), req.message,
                                 req.signature, req.sig_timestamp)
    except HTTPException as e:
        recusar(str(e.detail))


class MicroClaimSpendRequest(BaseModel):
    user_wallet: str          # endereco Solana: e a chave que assina
    amount: float
    item: str
    idempotency_key: str
    message: str
    signature: str
    sig_timestamp: int


class MicroClaimRefundRequest(BaseModel):
    idempotency_key: str
    reason: Optional[str] = None


def _spend_tx_hash(idempotency_key: str, kind: str = "FAUCET_SPEND") -> str:
    """O hash da transacao de um gasto, derivado da chave dele.

    Derivado, e nao sorteado, para o estorno achar a transacao sem coluna nova:
    gasto anterior a 14/11/2026 nao tem transacao, nao mexeu na caucao, e o
    estorno dele tambem nao mexe.
    """
    return "0x" + keccak256(f"{kind}:{idempotency_key.lower()}".encode()).hex()


@app.post("/api/faucethub/microclaim/spend")
async def spend_microclaim(req: MicroClaimSpendRequest,
                           x_api_key: Optional[str] = Header(None)):
    """Gasta saldo L2 do usuario na torneira que o creditou.

    Sai direto da linha (torneira, usuario) do livro: o gasto acontece na mesma
    torneira que deve o saldo, entao nao ha saque, nao ha L1 e nao ha
    compensacao entre torneiras. E tambem por isso que o debito reduz o que a
    torneira deve, e portanto a divida que a prova de reserva mede.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-Api-Key header")
    if not isinstance(req.amount, (int, float)) or not math.isfinite(req.amount) or req.amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be a positive number")
    if not re.fullmatch(r"[0-9a-fA-F]{32}", req.idempotency_key or ""):
        raise HTTPException(status_code=400, detail="idempotency_key must be 32 hex characters")
    if not (req.item or "").strip():
        raise HTTPException(status_code=400, detail="item is required")

    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT faucet_wallet FROM faucet_api_keys WHERE api_key_hash = ? AND is_active = 1',
              (_hash_token(x_api_key),))
    key_row = c.fetchone()
    if not key_row:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    faucet_wallet = key_row["faucet_wallet"]

    try:
        # Repetido antes de qualquer conferencia cara: o cliente que reenvia por
        # timeout precisa da MESMA resposta, nao de um segundo debito.
        c.execute("SELECT * FROM microclaim_spends WHERE idempotency_key = ?",
                  (req.idempotency_key,))
        ja = c.fetchone()
        if ja:
            if ja["faucet_wallet"] != faucet_wallet.lower():
                raise HTTPException(status_code=409,
                                    detail="That idempotency_key belongs to another faucet")
            return {"status": "spent", "balance": ja["balance_after"],
                    "spent": ja["amount"], "repeated": True}

        _conferir_assinatura_de_compra(req, faucet_wallet)

        try:
            user_lower = faucet_user_address(req.user_wallet)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Invalid user wallet: {e}")

        # Trava antes de ler saldo e caucao: duas compras ao mesmo tempo leriam
        # a mesma caucao e a gastariam duas vezes.
        conn.execute("BEGIN IMMEDIATE")
        c.execute("SELECT virtual_balance FROM microclaims_ledger "
                  "WHERE faucet_wallet = ? AND user_wallet = ?", (faucet_wallet, user_lower))
        linha = c.fetchone()
        saldo = float(linha["virtual_balance"]) if linha else 0.0
        if saldo + 1e-9 < float(req.amount):
            raise HTTPException(status_code=402,
                                detail={"detail": "insufficient balance", "balance": round(saldo, 8)})
        # O saldo que o usuario gasta e o que a caucao garante. Compra que a
        # caucao nao cobre gastaria um saldo sem lastro, entao nao passa.
        caucao = faucet_escrow(conn, faucet_wallet.lower())
        if caucao + 1e-9 < float(req.amount):
            raise HTTPException(status_code=402,
                                detail={"detail": "faucet escrow does not cover this spend",
                                        "balance": round(saldo, 8), "escrow": round(caucao, 8)})

        agora = int(_time.time())
        novo = round(saldo - float(req.amount), 8)
        # O que o usuario gastou sai da caucao e vai para a carteira da torneira
        # como pagamento pelo item, numa transacao que o explorer mostra. Divida
        # e caucao caem juntas, entao a folga (e o preco do clique) nao muda.
        tx_hash = _spend_tx_hash(req.idempotency_key)
        c.execute("INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
                  "gas_price, timestamp, tx_type) VALUES (?, 0, ?, ?, ?, 0.0, ?, 'FAUCET_SPEND')",
                  (tx_hash, TREASURY_ADDRESS, faucet_wallet.lower(), float(req.amount), agora))
        c.execute("UPDATE faucet_reserves SET amount = amount - ? WHERE faucet_wallet = ?",
                  (float(req.amount), faucet_wallet.lower()))
        c.execute("UPDATE microclaims_ledger SET virtual_balance = ? "
                  "WHERE faucet_wallet = ? AND user_wallet = ?",
                  (novo, faucet_wallet, user_lower))
        # A linha de idempotencia entra na MESMA transacao do debito. Separadas,
        # uma queda entre as duas cobra de novo no reenvio.
        c.execute("INSERT INTO microclaim_spends (idempotency_key, faucet_wallet, user_wallet, "
                  "item, amount, balance_after, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (req.idempotency_key, faucet_wallet.lower(), user_lower, req.item,
                   float(req.amount), novo, agora))
        c.execute("INSERT INTO microclaims_history (faucet_wallet, user_wallet, amount, "
                  "event_type, tx_hash, timestamp, item, signature) "
                  "VALUES (?, ?, ?, 'SPEND', ?, ?, ?, ?)",
                  (faucet_wallet, user_lower, float(req.amount), req.idempotency_key,
                   agora, req.item, req.signature))
        conn.commit()
    except sqlite3.IntegrityError:
        # Dois pedidos com a mesma chave ao mesmo tempo: um grava, o outro cai
        # aqui e le o resultado do primeiro em vez de cobrar duas vezes.
        conn.rollback()
        c.execute("SELECT * FROM microclaim_spends WHERE idempotency_key = ?",
                  (req.idempotency_key,))
        ja = c.fetchone()
        if not ja:
            raise
        return {"status": "spent", "balance": ja["balance_after"],
                "spent": ja["amount"], "repeated": True}
    finally:
        conn.close()

    audit_logger.info("L2_SPEND: %s spent %s of %s at %s (item %s, key %s)",
                      user_lower, req.amount, "CLAIM", faucet_wallet, req.item,
                      req.idempotency_key)
    return {"status": "spent", "balance": novo, "spent": float(req.amount)}


@app.post("/api/faucethub/microclaim/refund")
async def refund_microclaim(req: MicroClaimRefundRequest,
                            x_api_key: Optional[str] = Header(None)):
    """Devolve o que um gasto debitou, uma vez.

    Sem assinatura do usuario de proposito: isto so pode CREDITAR, e so o valor
    exato que aquele gasto tirou. Nao ha estrago que uma chave vazada possa
    fazer aqui -- o pior que ela consegue e devolver dinheiro ao usuario.

    Devolver duas vezes seria imprimir saldo, entao o segundo estorno responde
    200 e nao faz nada: o cliente que reenviou por timeout ve sucesso, e o
    livro nao se mexe.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="Missing X-Api-Key header")

    conn = get_db_connection()
    c = conn.cursor()
    c.execute('SELECT faucet_wallet FROM faucet_api_keys WHERE api_key_hash = ? AND is_active = 1',
              (_hash_token(x_api_key),))
    key_row = c.fetchone()
    if not key_row:
        conn.close()
        raise HTTPException(status_code=401, detail="Invalid or inactive API key")
    faucet_wallet = key_row["faucet_wallet"]

    try:
        c.execute("SELECT * FROM microclaim_spends WHERE idempotency_key = ?",
                  (req.idempotency_key,))
        gasto = c.fetchone()
        if not gasto:
            raise HTTPException(status_code=404, detail="No spend with that idempotency_key")
        if gasto["faucet_wallet"] != faucet_wallet.lower():
            # Nao e 404: a torneira dona saberia que existe, e esconder isso de
            # quem nao e dono nao protege nada que a chave dela ja nao proteja.
            raise HTTPException(status_code=403,
                                detail="That spend belongs to another faucet")
        if gasto["refunded_at"]:
            return {"status": "refunded", "balance": None, "refunded": 0.0, "repeated": True}

        agora = int(_time.time())
        conn.execute("BEGIN IMMEDIATE")
        # Gasto que pagou a torneira com a caucao: o estorno devolve o valor da
        # carteira dela para a caucao, senao o usuario volta a ter saldo e a
        # torneira fica com o pagamento -- divida sem lastro.
        pago = c.execute("SELECT 1 FROM transactions WHERE hash = ?",
                         (_spend_tx_hash(req.idempotency_key),)).fetchone()
        if pago:
            valor = float(gasto["amount"])
            livre = (await get_user_balance(faucet_wallet.lower()))["total_claim"]
            if livre + 1e-9 < valor:
                raise HTTPException(
                    status_code=402,
                    detail={"detail": "faucet wallet cannot return this payment to escrow",
                            "free_balance": round(livre, 8), "needed": valor})
            c.execute("INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
                      "gas_price, timestamp, tx_type) VALUES (?, 0, ?, ?, ?, 0.0, ?, 'FAUCET_SPEND_REFUND')",
                      (_spend_tx_hash(req.idempotency_key, "FAUCET_SPEND_REFUND"),
                       faucet_wallet.lower(), TREASURY_ADDRESS, valor, agora))
            c.execute("UPDATE faucet_reserves SET amount = amount + ? WHERE faucet_wallet = ?",
                      (valor, faucet_wallet.lower()))
        c.execute("SELECT virtual_balance FROM microclaims_ledger "
                  "WHERE faucet_wallet = ? AND user_wallet = ?",
                  (faucet_wallet, gasto["user_wallet"]))
        linha = c.fetchone()
        saldo = float(linha["virtual_balance"]) if linha else 0.0
        novo = round(saldo + float(gasto["amount"]), 8)
        if linha:
            c.execute("UPDATE microclaims_ledger SET virtual_balance = ? "
                      "WHERE faucet_wallet = ? AND user_wallet = ?",
                      (novo, faucet_wallet, gasto["user_wallet"]))
        else:
            # A linha some se a conta nunca existiu ali; o estorno ainda deve o
            # valor ao usuario, entao ela volta com o que lhe pertence.
            c.execute("INSERT INTO microclaims_ledger (faucet_wallet, user_wallet, "
                      "virtual_balance, total_claimed, claim_count, last_claim_at, created_at) "
                      "VALUES (?, ?, ?, 0, 0, NULL, ?)",
                      (faucet_wallet, gasto["user_wallet"], novo, agora))
        c.execute("UPDATE microclaim_spends SET refunded_at = ?, refund_reason = ? "
                  "WHERE idempotency_key = ?", (agora, req.reason, req.idempotency_key))
        c.execute("INSERT INTO microclaims_history (faucet_wallet, user_wallet, amount, "
                  "event_type, tx_hash, timestamp, item) "
                  "VALUES (?, ?, ?, 'REFUND', ?, ?, ?)",
                  (faucet_wallet, gasto["user_wallet"], float(gasto["amount"]),
                   req.idempotency_key, agora, gasto["item"]))
        conn.commit()
    finally:
        conn.close()

    audit_logger.info("L2_REFUND: %s back to %s at %s (key %s, reason %s)",
                      gasto["amount"], gasto["user_wallet"], faucet_wallet,
                      req.idempotency_key, req.reason)
    return {"status": "refunded", "balance": novo, "refunded": float(gasto["amount"])}


def _campaign_quote(c, campaign_id: int, now: int, write: bool = True):
    """Quanto um clique nesta campanha pagaria agora, ou por que nao pagaria.

    Devolve (pagamento, recusa). Um dos dois e sempre None.

    Esta conta vivia dentro do _campaign_drip. Saiu de la quando a torneira
    passou a poder perguntar antes de cobrar, em /api/faucethub/my-campaigns:
    estimativa feita por uma conta e credito feito por outra divergem com o
    tempo, e quem le a divergencia e o parceiro, no numero que ele mostra para
    o usuario dele.

    write=False responde sem tocar no banco. O unico efeito que a leitura
    deixaria e a virada de mes, e virar o mes porque alguem consultou nao e
    coisa que um GET deva fazer.
    """
    def recusa(reason, detail):
        return None, {"campaign_id": campaign_id, "reason": reason, "detail": detail}

    # Campanha aposentada nao paga mais nada, e isto faltava.
    #
    # Aposentar escondia a campanha de /api/solana/campaigns e nao tocava no
    # gotejamento: inscrita numa torneira, ela continuava creditando. Medido em
    # 27/10/2026 na campanha 690894, aposentada no proprio dia em que nasceu
    # com o motivo gravado -- "a conta existe mas pertence a Sysvar..., nao a um
    # programa de token" -- e com 1.424.854.745 unidades creditadas depois
    # disso, para um unico usuario, num token que nao existe.
    #
    # O diagnostico estava certo e a torneira nunca soube dele. Recusar aqui e
    # o que faz a aposentadoria significar alguma coisa.
    c.execute("SELECT retired_at, retired_reason, liquidity_paused_at, liquidity_reason "
              "FROM settlement_campaigns WHERE campaign_id = ?", (campaign_id,))
    camp = c.fetchone()
    if camp and camp["retired_at"]:
        return recusa("retired", camp["retired_reason"] or "This campaign was retired")
    # Passo 3: token sem mercado nao gera recompensa nova. O ja ganho segue sacavel.
    if camp and camp["liquidity_paused_at"]:
        return recusa("liquidity_paused", camp["liquidity_reason"] or
                      "Paused: this token has no market to sell into right now")

    c.execute("SELECT * FROM campaign_budget WHERE campaign_id = ?", (campaign_id,))
    row = c.fetchone()
    if not row:
        return recusa("no_budget",
                      "This faucet is enrolled, but the campaign has no budget set yet")
    if row["ends_at"] and now > row["ends_at"]:
        return recusa("window_closed", f"The campaign window closed at {row['ends_at']}")

    if write:
        rolled, spent_month = _roll_month_if_needed(c, row, now)
    elif row["month_key"] == _month_key(now):
        rolled, spent_month = row["rolled_over"], row["spent_month"]
    else:
        # A mesma conta de _roll_month_if_needed, sem gravar.
        rolled = max(0, row["monthly_cap"] + row["rolled_over"] - row["spent_month"])
        spent_month = 0

    total_left = row["total_budget"] - row["spent_total"]
    if total_left <= 0:
        return recusa("budget_spent", f"The whole budget of {row['total_budget']} is spent")
    allowance = distribution.month_budget(total_left, row["monthly_cap"], rolled)
    month_left = max(0, allowance - spent_month)
    if month_left <= 0:
        return recusa("month_spent",
                      f"This month's allowance of {allowance} is spent; "
                      f"{total_left} remains for later months")

    # Participation and active users come from yesterday's traffic, so the
    # rate answers to what people actually did rather than to a guess.
    day = _time.strftime("%Y-%m-%d", _time.gmtime(now))
    prev = _time.strftime("%Y-%m-%d", _time.gmtime(now - 86400))
    c.execute("SELECT claims, users FROM campaign_traffic WHERE campaign_id = ? AND day = ?",
              (campaign_id, prev))
    y = c.fetchone()
    rate_part = distribution.participation(y["claims"], y["users"]) if y else distribution.DEFAULT_PARTICIPATION

    c.execute(
        "SELECT COUNT(DISTINCT user_address) FROM settlement_rewards "
        "WHERE campaign_id = ? AND created_at >= ?",
        (campaign_id, now - 86400),
    )
    active = c.fetchone()[0] or 0

    dias = _days_left_in_month(now)
    gross = distribution.per_click(month_left, dias, active, rate_part)
    gross = distribution.credit(gross, month_left)
    if gross <= 0:
        # The rate is truncated to an integer, so a day's share spread over
        # the expected clicks can land under one unit. Nothing is debited --
        # but a sponsor seeing no payout and no reason would have no way to
        # find out it was arithmetic and not a bug.
        return recusa("rate_rounds_to_zero",
                      f"{month_left} over {dias} day(s) across the expected clicks "
                      f"is less than one unit per click; raise the monthly cap or "
                      f"use a token with more decimals")

    to_user, to_treasury = distribution.split(gross)
    if to_user <= 0:
        # Gross of 1 splits 80/20 into 0 and 1: the user's share truncates
        # away while the treasury keeps the unit. Saying so is the whole
        # point -- this is the case that passed every day of September and
        # failed on 1 October without anybody being told why.
        return recusa("user_share_rounds_to_zero",
                      f"The gross of {gross} per click leaves the user nothing after "
                      f"the {distribution.USER_SHARE}/{distribution.TREASURY_SHARE} "
                      f"split; raise the monthly cap or use a token with more decimals")

    return {"campaign_id": campaign_id, "gross": gross, "to_user": to_user,
            "to_treasury": to_treasury, "funding": row["funding"], "day": day}, None


def _campaign_drip(conn, faucet_wallet: str, user_address: str, now: int = None,
                   only_campaign: int = None):
    """Credit every campaign this faucet carries.

    Returns (credited, skipped). Both matter: a campaign that pays nothing
    returns the same empty list as a faucet enrolled in nothing, and the
    partner cannot tell those apart. So every skip carries its reason, with
    the numbers behind it where a sponsor could act on them.

    Never credits past the budget: publishing a root the vault cannot cover is
    refused on-chain, and that refusal costs everyone in the batch, not only
    whoever tipped it over.

    only_campaign limita a uma campanha. E o que sustenta o claim separado por
    token: a torneira que da um claim por moeda cobra uma campanha de cada vez,
    e nao todas de uma vez como faz o claim comum.
    """
    now = now or int(_time.time())
    c = conn.cursor()
    c.execute(
        "SELECT campaign_id FROM campaign_faucets WHERE faucet_wallet = ? ORDER BY campaign_id",
        (faucet_wallet.lower(),),
    )
    campaigns = [r[0] for r in c.fetchall()]
    if only_campaign is not None:
        campaigns = [cid for cid in campaigns if cid == only_campaign]
    credited = []
    skipped = []

    for campaign_id in campaigns:
        pago, recusa = _campaign_quote(c, campaign_id, now)
        if recusa:
            skipped.append(recusa)
            continue

        # A torneira entra na linha. Ela ja estava em escopo aqui, e a tabela de
        # cooldown logo abaixo sempre a gravou -- so a recompensa a perdia, e
        # com ela a unica resposta para "de onde veio isto" no painel de quem
        # recebeu.
        c.execute(
            "INSERT INTO settlement_rewards "
            "(campaign_id, user_address, amount, created_at, faucet_wallet) "
            "VALUES (?, ?, ?, ?, ?)",
            (campaign_id, user_address, pago["to_user"], now, faucet_wallet.lower()),
        )
        c.execute(
            "UPDATE campaign_budget SET spent_total = spent_total + ?, spent_month = spent_month + ?, "
            "treasury_owed = treasury_owed + ? WHERE campaign_id = ?",
            (pago["gross"], pago["gross"], pago["to_treasury"], campaign_id),
        )
        c.execute(
            "INSERT INTO campaign_traffic (campaign_id, day, claims, users) VALUES (?, ?, 1, 1) "
            "ON CONFLICT(campaign_id, day) DO UPDATE SET claims = claims + 1",
            (campaign_id, pago["day"]),
        )
        # O relogio desta campanha e carimbado aqui, onde o pagamento
        # acontece, e nao so no claim por campanha. Assim a tabela diz a
        # verdade sobre quando a campanha pagou este usuario, tenha o clique
        # entrado pela porta nova ou pela antiga.
        #
        # Carimbar sem conferir e deliberado. Conferir aqui tambem fecharia o
        # caso da torneira que alterna as duas portas e recebe duas vezes na
        # mesma janela -- mas o relogio do $CLAIM e este sao gravados por
        # chamadas diferentes de time(), e um segundo de diferenca entre os
        # dois faria o claim comum parar de pagar campanha na virada do
        # cooldown, em silencio, para toda torneira que existe hoje. O furo
        # teorico custa menos que essa regressao.
        c.execute(
            "INSERT INTO campaign_claim_cooldown "
            "(campaign_id, faucet_wallet, user_wallet, last_claim_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(campaign_id, faucet_wallet, user_wallet) "
            "DO UPDATE SET last_claim_at = excluded.last_claim_at",
            (campaign_id, faucet_wallet.lower(), user_address, now))

        credited.append({
            "campaign_id": campaign_id,
            "amount": pago["to_user"],
            "treasury": pago["to_treasury"],
            "funding": pago["funding"],
        })

    return credited, skipped


class CampaignBudgetRequest(BaseModel):
    total_budget: int
    monthly_cap: int
    # 'vault'    — funded up front, the user can withdraw today
    # 'deferred' — the project settles at mainnet; the user holds a record of
    #              work, not money. These two must never look alike on screen.
    funding: str = "vault"
    ends_at: Optional[int] = None
    # Na menor unidade do token, como todo valor aqui. Zero mantem o
    # comportamento de sempre; quem define e quem conhece o preco do token.
    min_withdraw: Optional[int] = None


@app.post("/api/solana/campaign/{campaign_id}/budget")
async def set_campaign_budget(
    campaign_id: int, req: CampaignBudgetRequest, x_operator_token: Optional[str] = Header(None)
):
    """How much a campaign may spend, how fast, and whether it is really funded."""
    require_operator(x_operator_token)
    if req.total_budget <= 0 or req.monthly_cap <= 0:
        raise HTTPException(status_code=400, detail="Budget and monthly cap must be positive")
    if req.funding not in ("vault", "deferred"):
        raise HTTPException(status_code=400, detail="funding must be 'vault' or 'deferred'")
    if req.min_withdraw is not None and req.min_withdraw < 0:
        raise HTTPException(status_code=400, detail="min_withdraw cannot be negative")

    if req.min_withdraw is not None:
        conn0 = get_db_connection()
        n = conn0.execute(
            "UPDATE settlement_campaigns SET min_withdraw = ? WHERE campaign_id = ?",
            (req.min_withdraw, campaign_id)).rowcount
        conn0.commit()
        conn0.close()
        if not n:
            raise HTTPException(
                status_code=404,
                detail=f"Campaign {campaign_id} is not registered here, so it has no minimum to set",
            )

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT 1 FROM settlement_campaigns WHERE campaign_id = ?", (campaign_id,))
    if not c.fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="That campaign is not registered here")

    _gravar_orcamento(conn, campaign_id, req.total_budget, req.monthly_cap, req.funding, req.ends_at)
    conn.commit()
    conn.close()
    return {"status": "set", "campaign_id": campaign_id, "funding": req.funding}


class CampaignFaucetsRequest(BaseModel):
    faucets: List[str]


@app.post("/api/solana/campaign/{campaign_id}/faucets")
async def enroll_campaign_faucets(
    campaign_id: int, req: CampaignFaucetsRequest, x_operator_token: Optional[str] = Header(None)
):
    """The campaign declares where it wants to appear.

    Enrollment is the campaign's call, not the faucet's: a faucet cannot opt
    itself into somebody else's budget.
    """
    require_operator(x_operator_token)
    conn = get_db_connection()
    c = conn.cursor()
    now = int(_time.time())
    added = []
    for wallet in req.faucets:
        w = wallet.strip().lower()
        c.execute("SELECT 1 FROM faucet_api_keys WHERE faucet_wallet = ? AND is_active = 1", (w,))
        if not c.fetchone():
            conn.close()
            raise HTTPException(status_code=400, detail=f"{w} is not a registered faucet")
        c.execute(
            "INSERT OR IGNORE INTO campaign_faucets (campaign_id, faucet_wallet, enrolled_at) "
            "VALUES (?, ?, ?)",
            (campaign_id, w, now),
        )
        added.append(w)
    conn.commit()
    conn.close()
    return {"status": "enrolled", "campaign_id": campaign_id, "faucets": added}


class RewardCreditRequest(BaseModel):
    campaign_id: int
    address: str
    amount: int


@app.post("/api/solana/reward")
async def credit_settlement_reward(
    req: RewardCreditRequest, x_operator_token: Optional[str] = Header(None)
):
    """Records a reward owed in the campaign. It becomes money in the next batch."""
    require_operator(x_operator_token)
    if req.amount <= 0:
        raise HTTPException(status_code=400, detail="Amount must be positive")
    user = req.address.strip().lower()
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "INSERT INTO settlement_rewards (campaign_id, user_address, amount, created_at) VALUES (?, ?, ?, ?)",
        (req.campaign_id, user, req.amount, int(_time.time())),
    )
    conn.commit()
    conn.close()
    return {"status": "credited", "campaign_id": req.campaign_id, "address": user, "amount": req.amount}


def _flush_treasury_share(c, campaign_id: int):
    """Turn what the treasury is owed into a reward row, and return it.

    Returns None when nothing is owed, or when no treasury wallet is
    configured — in that case the debt stays on the campaign and a later batch
    pays it, rather than being silently written off.
    """
    if not SETTLEMENT_TREASURY_SOLANA:
        return None
    c.execute("SELECT treasury_owed FROM campaign_budget WHERE campaign_id = ?", (campaign_id,))
    row = c.fetchone()
    owed = int(row[0]) if row and row[0] else 0
    if owed <= 0:
        return None

    now = int(_time.time())
    # The treasury is linked like any other recipient, so the batch query, the
    # proof endpoint and the relayer need no special case for it.
    c.execute(
        "INSERT OR REPLACE INTO solana_links (user_address, solana_address, linked_at) "
        "VALUES (?, ?, ?)",
        (TREASURY_ADDRESS, SETTLEMENT_TREASURY_SOLANA, now),
    )
    c.execute(
        "INSERT INTO settlement_rewards (campaign_id, user_address, amount, created_at) "
        "VALUES (?, ?, ?, ?)",
        (campaign_id, TREASURY_ADDRESS, owed, now),
    )
    reward_id = c.lastrowid
    c.execute(
        "UPDATE campaign_budget SET treasury_owed = 0 WHERE campaign_id = ?", (campaign_id,)
    )
    return (reward_id, SETTLEMENT_TREASURY_SOLANA, owed)


class CloseBatchRequest(BaseModel):
    campaign_id: int


@app.post("/api/solana/batch")
async def close_settlement_batch(
    req: CloseBatchRequest, x_operator_token: Optional[str] = Header(None)
):
    """Closes the batch: the root that comes out of here is the one the program gets."""
    require_operator(x_operator_token)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        """SELECT r.id, l.solana_address, r.amount
             FROM settlement_rewards r
             JOIN solana_links l ON l.user_address = r.user_address
            WHERE r.campaign_id = ? AND r.batch_id IS NULL""",
        (req.campaign_id,),
    )
    pending = c.fetchall()

    # The treasury's accumulated share joins the batch as one leaf rather than
    # one per click, which would double the tree. From here on it is an ordinary
    # reward: same root, same proof, same bitmap, same reserve check. Nothing
    # downstream knows it is the treasury.
    treasury = _flush_treasury_share(c, req.campaign_id)
    if treasury:
        pending = list(pending) + [treasury]

    if not pending:
        conn.close()
        raise HTTPException(status_code=400, detail="Nothing to settle in this campaign")

    rewards: Dict[str, int] = defaultdict(int)
    for _, solana_address, amount in pending:
        rewards[solana_address] += int(amount)

    # Quem nao acumulou o minimo fica de fora deste lote e continua acumulando
    # para o proximo -- as linhas dele seguem com batch_id nulo. Nao e recusa:
    # entregar custa rent, uma vez por pessoa por token, e abaixo de certo valor
    # a entrega custa mais do que entrega. Quem define o corte e o patrocinador,
    # porque so ele sabe quanto vale o token dele.
    c.execute("SELECT min_withdraw FROM settlement_campaigns WHERE campaign_id = ?",
              (req.campaign_id,))
    linha = c.fetchone()
    minimo = int(linha[0] or 0) if linha else 0

    retido, retidos = 0, 0
    if minimo > 0:
        abaixo = {a for a, total in rewards.items() if total < minimo}
        if abaixo:
            retidos = len(abaixo)
            retido = sum(rewards[a] for a in abaixo)
            for a in abaixo:
                del rewards[a]
            # As linhas tambem saem do lote, senao seriam marcadas como pagas
            # sem folha nenhuma que as pague.
            pending = [r for r in pending if r[1] not in abaixo]

    if not rewards:
        conn.close()
        raise HTTPException(
            status_code=400,
            detail=(f"Nothing reaches the {minimo} minimum yet: {retidos} recipient(s) "
                    f"holding {retido} between them, still accruing"),
        )

    batch = settlement.build_batch(rewards)

    c.execute("SELECT COUNT(*) FROM settlement_batches WHERE campaign_id = ?", (req.campaign_id,))
    root_index = c.fetchone()[0]
    c.execute(
        """INSERT INTO settlement_batches
               (campaign_id, root_index, root, total_amount, leaf_count, created_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            req.campaign_id,
            root_index,
            batch["root"],
            batch["total_amount"],
            batch["leaf_count"],
            int(_time.time()),
        ),
    )
    batch_id = c.lastrowid
    # The wallet each reward was built for is written onto the row: the root is
    # about to be published, and from here on it pays that wallet whatever the
    # user links later.
    c.executemany(
        "UPDATE settlement_rewards SET batch_id = ?, solana_address = ? WHERE id = ?",
        [(batch_id, row[1], row[0]) for row in pending],
    )
    if retidos:
        audit_logger.info(
            f"Batch {batch_id} of campaign {req.campaign_id} held back {retidos} "
            f"recipient(s) with {retido} between them, under the {minimo} minimum"
        )
    conn.commit()
    conn.close()
    return {
        "status": "closed",
        "batch_id": batch_id,
        "campaign_id": req.campaign_id,
        "root_index": root_index,
        "root": batch["root"],
        "total_amount": batch["total_amount"],
        "leaf_count": batch["leaf_count"],
        # O que ficou para tras tem de aparecer: retencao silenciosa e
        # indistinguivel de dinheiro sumindo.
        "min_withdraw": minimo,
        "held_back_recipients": retidos,
        "held_back_amount": retido,
    }


class BatchPublishedRequest(BaseModel):
    signature: str


@app.post("/api/solana/batch/{batch_id}/published")
async def mark_batch_published(
    batch_id: int, req: BatchPublishedRequest, x_operator_token: Optional[str] = Header(None)
):
    """Stores the transaction that took the root to Solana, for auditing."""
    require_operator(x_operator_token)
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "UPDATE settlement_batches SET published_signature = ? WHERE id = ?",
        (req.signature.strip(), batch_id),
    )
    if c.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="Batch not found")
    conn.commit()
    conn.close()
    return {"status": "published", "batch_id": batch_id, "signature": req.signature.strip()}


@app.post("/api/solana/batch/{batch_id}/reopen")
async def reopen_batch(batch_id: int, x_operator_token: Optional[str] = Header(None)):
    """Devolve ao jogo as recompensas de um lote que nunca foi publicado.

    Fechar um lote era porta de mao unica. A recompensa ganha `batch_id`, o
    fechamento seguinte so olha `batch_id IS NULL`, e nenhum caminho limpava
    esse campo -- entao um lote fechado e nunca publicado congelava o valor dele
    para sempre. Medido em 23/10/2026: 15 lotes nessa situacao ha 35 a 37 dias,
    segurando 43 recompensas que o usuario nunca conseguiria sacar.

    Reabrir e seguro **exatamente porque** nada na cadeia aponta para esse lote.
    Sem raiz publicada, a arvore dele nao prometeu nada a ninguem, e as
    recompensas podem entrar na proxima arvore sem quebrar prova nenhuma.

    Tres recusas, e cada uma existe por um motivo diferente:

    - **ja publicado aqui**: ha assinatura gravada, entao a raiz esta na cadeia
      e alguem pode estar sacando contra ela agora;
    - **raiz existe na cadeia**: alguem publicou sem registrar a assinatura
      deste lado. A ausencia de assinatura no nosso banco NAO prova ausencia na
      cadeia, e e a cadeia que manda;
    - **nao e o ultimo indice da campanha**: `root_index` nasce de
      `COUNT(*)` por campanha, entao apagar um lote do meio faz o proximo
      fechamento reusar um indice que ja tem raiz publicada. So o ultimo volta.

    Quando a cadeia nao responde, recusa com 503. Nao da para provar ausencia
    com silencio, e e a ausencia que autoriza apagar.
    """
    require_operator(x_operator_token)
    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute(
            """SELECT b.campaign_id, b.root_index, b.published_signature, sc.sponsor
                 FROM settlement_batches b
                 LEFT JOIN settlement_campaigns sc ON sc.campaign_id = b.campaign_id
                WHERE b.id = ?""",
            (batch_id,),
        )
        linha = c.fetchone()
        if not linha:
            raise HTTPException(status_code=404, detail="Batch not found")
        campaign_id, root_index, assinatura, sponsor = linha

        if assinatura:
            raise HTTPException(
                status_code=409,
                detail=f"Batch {batch_id} is published ({assinatura}). Its root is on "
                       f"Solana and somebody may be withdrawing against it.",
            )

        c.execute(
            "SELECT MAX(root_index) FROM settlement_batches WHERE campaign_id = ?",
            (campaign_id,),
        )
        maior = c.fetchone()[0]
        if root_index != maior:
            raise HTTPException(
                status_code=409,
                detail=f"Batch {batch_id} is index {root_index} and campaign {campaign_id} "
                       f"already has index {maior}. Only the last batch of a campaign can be "
                       f"reopened, because the index counter would otherwise collide with a "
                       f"root that is already published.",
            )

        if not sponsor:
            raise HTTPException(
                status_code=409,
                detail=f"Campaign {campaign_id} has no sponsor recorded, so the root address "
                       f"cannot be derived and absence on chain cannot be proved.",
            )

        # A cadeia decide. Silencio nao e ausencia.
        try:
            import solana_settlement as chain
            from solders.pubkey import Pubkey

            pid = chain.program_id(chain.load_idl())
            campaign = chain.campaign_pda(pid, Pubkey.from_string(sponsor), campaign_id)
            raiz = chain.root_pda(pid, campaign, root_index)
            dados = chain.fetch_accounts(chain.default_rpc_url(), [raiz])
        except Exception as e:
            audit_logger.warning(f"reopen of batch {batch_id} refused, chain unreadable: {e!r}")
            raise HTTPException(
                status_code=503,
                detail="Solana could not be read, so it cannot be proved that this root was "
                       "never published. Try again when the chain answers.",
            )

        if dados and dados[0] is not None:
            raise HTTPException(
                status_code=409,
                detail=f"A root already exists on chain at index {root_index} of campaign "
                       f"{campaign_id} ({raiz}), even though no signature is recorded here. "
                       f"Record the signature with /published instead of reopening.",
            )

        c.execute(
            "UPDATE settlement_rewards SET batch_id = NULL, solana_address = NULL "
            "WHERE batch_id = ?",
            (batch_id,),
        )
        soltas = c.rowcount
        c.execute("DELETE FROM settlement_batches WHERE id = ?", (batch_id,))
        conn.commit()
        audit_logger.info(
            f"batch {batch_id} reopened: {soltas} reward(s) released back to unbatched, "
            f"campaign {campaign_id} index {root_index} freed"
        )
        return {
            "status": "reopened",
            "batch_id": batch_id,
            "campaign_id": campaign_id,
            "root_index_freed": root_index,
            "rewards_released": soltas,
        }
    finally:
        conn.close()


@app.get("/api/solana/batches")
async def list_settlement_batches(campaign_id: Optional[int] = None, limit: int = 50):
    conn = get_db_connection()
    c = conn.cursor()
    query = """SELECT id, campaign_id, root_index, root, total_amount, leaf_count,
                      created_at, published_signature
                 FROM settlement_batches"""
    params: list = []
    if campaign_id is not None:
        query += " WHERE campaign_id = ?"
        params.append(campaign_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 200)))
    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return {
        "batches": [
            {
                "batch_id": row[0],
                "campaign_id": row[1],
                "root_index": row[2],
                "root": row[3],
                "total_amount": row[4],
                "leaf_count": row[5],
                "created_at": row[6],
                "published_signature": row[7],
            }
            for row in rows
        ]
    }


@app.get("/api/solana/batch/{batch_id}/leaves")
async def get_batch_leaves(batch_id: int, request: Request):
    """Every leaf of a closed batch, in tree order.

    The root on Solana says nothing about who it pays. With this list anyone
    rebuilds the tree, checks it against the published root and builds their
    own proof, without asking /api/solana/proof or trusting this server. Only
    the Solana wallet appears: the account behind it stays private.
    """
    if not within_rate("leaves", request.client.host, PROOF_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many requests from this address. Wait a little.")
    conn = get_db_connection()
    try:
        c = conn.cursor()
        c.execute(
            """SELECT campaign_id, root_index, root, total_amount, leaf_count, published_signature
                 FROM settlement_batches WHERE id = ?""",
            (batch_id,),
        )
        row = c.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="No such batch")
        campaign_id, root_index, root, total_amount, leaf_count, signature = row
        rebuilt = _batch_tree(c, batch_id, root)
    finally:
        conn.close()
    if rebuilt is None:
        audit_logger.error(f"Settlement batch {batch_id} no longer rebuilds to its published root")
        raise HTTPException(status_code=409, detail="This batch no longer rebuilds to its root")
    return {
        "batch_id": batch_id,
        "campaign_id": campaign_id,
        "root_index": root_index,
        "root": root,
        "total_amount": total_amount,
        "leaf_count": leaf_count,
        "published_signature": signature,
        "leaf_encoding": "keccak256(recipient pubkey 32 bytes | amount u64 LE | leaf_index u32 LE)",
        "leaves": [
            {"leaf_index": x["leaf_index"], "recipient": x["recipient"], "amount": x["amount"]}
            for x in rebuilt["claims"]
        ],
    }


def _awaiting_batch(c, campaign_id: int) -> dict:
    """O que o proximo lote desta campanha levaria, antes de alguem fechar.

    Sem isto o credito so aparecia por pessoa, na tela de quem clicou, e o
    operador descobria se havia lote fechando -- e um 400 "Nothing to settle"
    era a unica resposta. A conta e a de close_settlement_batch: so entra quem
    vinculou carteira Solana, e quem fica abaixo do piso espera o seguinte.
    """
    c.execute("SELECT COALESCE(min_withdraw, 0) FROM settlement_campaigns WHERE campaign_id = ?",
              (campaign_id,))
    row = c.fetchone()
    minimo = int(row[0]) if row else 0
    c.execute(
        """SELECT r.user_address, l.solana_address, COALESCE(r.faucet_wallet, ''),
                  COUNT(*), SUM(r.amount)
             FROM settlement_rewards r
             LEFT JOIN solana_links l ON l.user_address = r.user_address
            WHERE r.campaign_id = ? AND r.batch_id IS NULL
            GROUP BY r.user_address, l.solana_address, r.faucet_wallet""",
        (campaign_id,),
    )
    por_carteira, sem_carteira, torneiras = defaultdict(int), set(), defaultdict(lambda: [0, set(), 0])
    claims = 0
    for user, sol, faucet, n, total in c.fetchall():
        claims += n
        t = torneiras[faucet or None]
        t[0] += n
        t[1].add(user)
        t[2] += int(total)
        if sol:
            por_carteira[sol] += int(total)
        else:
            sem_carteira.add(user)
    c.execute("SELECT COALESCE(treasury_owed, 0) FROM campaign_budget WHERE campaign_id = ?",
              (campaign_id,))
    row = c.fetchone()
    tesouraria = int(row[0]) if row else 0
    aptos = {a: v for a, v in por_carteira.items() if v >= minimo}
    return {
        "claims": claims,
        "users": len({u for t in torneiras.values() for u in t[1]}),
        "users_without_solana_wallet": len(sem_carteira),
        "min_withdraw": minimo,
        "eligible_wallets": len(aptos),
        "eligible_amount": sum(aptos.values()),
        "below_min_wallets": len(por_carteira) - len(aptos),
        "treasury_owed": tesouraria,
        "by_faucet": [
            {"faucet_wallet": f, "claims": v[0], "users": len(v[1]), "amount": v[2]}
            for f, v in sorted(torneiras.items(), key=lambda kv: -kv[1][2])
        ],
    }


@app.get("/api/solana/ledger/{campaign_id}")
async def get_campaign_ledger(campaign_id: int):
    """What Solana says about a campaign, not what this server says.

    The vault balance, the totals on the campaign account and every published
    root come from the chain. The sequencer only supplies the addresses, so
    anyone can recompute the same view without asking it anything.
    """
    conn = get_db_connection()
    c = conn.cursor()
    c.execute(
        "SELECT sponsor, mint FROM settlement_campaigns WHERE campaign_id = ?", (campaign_id,)
    )
    registered = c.fetchone()
    c.execute(
        """SELECT root_index, root, total_amount, leaf_count, created_at, published_signature,
                  id
             FROM settlement_batches WHERE campaign_id = ? ORDER BY root_index""",
        (campaign_id,),
    )
    batches = c.fetchall()

    # Quem de fato recebeu, com a assinatura que prova. Vem de relayer_spend,
    # que so ganha linha quando uma transferencia foi assinada e confirmada --
    # diferente de settlement_rewards, que registra o que foi prometido.
    #
    # A distincao e a razao de esta lista existir: uma raiz publicada diz
    # quanto a campanha deve; esta diz quanto ela pagou, e para quem. Sem ela a
    # tela mostra a promessa e chama de liquidacao.
    try:
        c.execute(
            """SELECT rs.signature, rs.recipient, rs.mint, rs.amount, rs.created_at,
                      rs.base_fee, rs.priority_fee, rs.rent_lamports, b.root_index
                 FROM relayer_spend rs
                 JOIN settlement_batches b ON b.id = rs.batch_id
                WHERE b.campaign_id = ?
                ORDER BY rs.created_at""",
            (campaign_id,),
        )
        pagamentos = [
            {
                "signature": r[0],
                "recipient": r[1],
                "mint": r[2],
                "amount": r[3],
                "paid_at": r[4],
                "lamports": (r[5] or 0) + (r[6] or 0) + (r[7] or 0),
                "root_index": r[8],
            }
            for r in c.fetchall()
        ]
    except sqlite3.OperationalError as e:
        audit_logger.warning(f"could not read payouts for campaign {campaign_id}: {e}")
        pagamentos = []
    # A conexao fica aberta ate o fim: reconstruir as arvores para saber de quem
    # e cada leaf sacado precisa do banco, e isso acontece depois de ler a
    # cadeia. Fechar aqui era seguro enquanto nada mais consultava.
    if not registered:
        conn.close()
        raise HTTPException(status_code=404, detail=f"Campaign {campaign_id} is not registered here")

    off_chain = [
        {
            "root_index": row[0],
            "root": row[1],
            "total_amount": row[2],
            "leaf_count": row[3],
            "created_at": row[4],
            "published_signature": row[5],
            "batch_id": row[6],
        }
        for row in batches
    ]
    result = {
        "campaign_id": campaign_id,
        "sponsor": registered[0],
        "mint": registered[1],
        "batches": off_chain,
        "awaiting_batch": _awaiting_batch(c, campaign_id),
        # Prometido e pago sao numeros diferentes e vao em listas diferentes,
        # porque junta-los foi o erro que este projeto existe para nao repetir.
        "payouts": pagamentos,
        "paid_total": sum(p["amount"] for p in pagamentos),
        "paid_recipients": len({p["recipient"] for p in pagamentos}),
        # Quem sacou, segundo a Solana e nao segundo este servidor. `payouts`
        # acima so enxerga o que o nosso relayer assinou, e quem paga a propria
        # taxa liquida sem passar por aqui -- foi esse o buraco da 711670, com
        # 350 pagos na cadeia e nenhuma linha deste lado. Preenchido abaixo,
        # quando a cadeia responde; nulo quando ela nao responde, porque lista
        # vazia aqui ja significou "ninguem sacou" uma vez e nao vai significar
        # de novo.
        "collected": None,
        "collected_total": None,
        "collected_recipients": None,
        "on_chain": None,
    }

    try:
        try:
            import solana_settlement as chain

            idl = chain.load_idl()
        except Exception as e:
            # Mudo, isto custou uma noite: o servidor rodando no interpretador
            # errado (sem solders) servia tudo e lia nada da cadeia, e a tela
            # dizia "nao consegui ler" sem nada no log apontando o porque.
            audit_logger.error(
                f"Settlement reads are OFF -- cannot load the Solana client: {e!r}. "
                "Every on-chain figure will come back null. Usually the wrong "
                "Python: check that solders is installed in the one running this."
            )
            return result

        from solders.pubkey import Pubkey

        pid = chain.program_id(idl)
        campaign = chain.campaign_pda(pid, Pubkey.from_string(registered[0]), campaign_id)
        vault = chain.vault_pda(pid, campaign)
        roots = [chain.root_pda(pid, campaign, item["root_index"]) for item in off_chain]

        try:
            rpc_url = chain.default_rpc_url()
            accounts = chain.fetch_accounts(rpc_url, [campaign] + roots)
            vault_amount = chain.token_balance(rpc_url, vault)
        except Exception as e:
            # The page says the chain could not be read, rather than quietly
            # falling back to numbers this server made up.
            audit_logger.warning(f"Could not read campaign {campaign_id} from Solana: {e}")
            return result

        if accounts[0] is None:
            return result

        state = chain.decode_campaign(accounts[0])
        state["vault"] = str(vault)
        state["vault_amount"] = vault_amount
        state["address"] = str(campaign)
        state["program"] = str(pid)

        # O nome do token, se alguem o criou. A tela precisa saber a diferenca
        # entre "chama-se X" e "nao tem nome", e so a cadeia responde isso.
        try:
            result["token"] = chain.mint_metadata(rpc_url, Pubkey.from_string(registered[1]))
        except Exception as e:
            audit_logger.warning(f"Could not read token metadata for campaign {campaign_id}: {e}")
            result["token"] = None
        result["concentration"] = concentracao_do_token(chain, rpc_url, registered[1], str(vault))
        for item, data, address in zip(off_chain, accounts[1:], roots):
            item["address"] = str(address)
            item["on_chain"] = chain.decode_reward_root(data) if data else None
        result["on_chain"] = state

        sacados = _collected_from_chain(c, chain, off_chain, accounts[1:], pagamentos)
        if sacados is not None:
            result["collected"] = sacados
            result["collected_total"] = sum(x["amount"] for x in sacados)
            result["collected_recipients"] = len({x["recipient"] for x in sacados})
        return result
    finally:
        conn.close()


_CONCENTRACAO: dict = {}


def concentracao_do_token(chain, rpc_url: str, mint: str, vault: str) -> Optional[dict]:
    """Quanto do supply esta na maior conta de token fora do cofre da campanha.

    Passo 5 do filtro anti-fraude, so aviso: uma conta com metade do supply pode
    despejar e derrubar o preco do que o usuario ganhou. Nao recusa campanha,
    porque pool de liquidez e cofre de vesting tambem concentram, e a cadeia nao
    diz qual e qual. None quando nao deu para ler -- a devnet publica responde
    429 a getTokenLargestAccounts com frequencia.
    """
    # ponytail: cache em memoria de 10 min por mint, por processo; falha nao entra
    # no cache. Trocar por cache compartilhado se houver mais de um processo.
    guardado = _CONCENTRACAO.get(mint)
    if guardado and _time.time() - guardado[0] < 600:
        return guardado[1]
    try:
        maiores = chain.rpc(rpc_url, "getTokenLargestAccounts", [mint])["value"]
        supply = int(chain.rpc(rpc_url, "getTokenSupply", [mint])["value"]["amount"])
    except Exception as e:
        audit_logger.warning(f"Could not read holders of {mint}: {e}")
        return None
    fora = [a for a in maiores if a.get("address") != vault]
    resposta = None
    if supply > 0 and fora:
        topo = max(fora, key=lambda a: int(a["amount"]))
        resposta = {"top_account": topo["address"],
                    "top_share": round(int(topo["amount"]) / supply, 4)}
    _CONCENTRACAO[mint] = (_time.time(), resposta)
    return resposta


def _collected_from_chain(c, chain, off_chain: list, dados_das_raizes: list,
                          pagamentos: list):
    """Quem sacou de verdade, montado a partir do bitmap de cada raiz.

    Fecha o buraco que a campanha 711670 expos: `relayer_spend` so registra
    saque que o NOSSO relayer assinou, entao quem paga a propria taxa liquida
    na Solana e some desta tela. A cadeia sempre soube quem foi -- o bit do
    leaf esta ligado na conta da raiz -- e a arvore sempre soube de quem e o
    leaf. Faltava cruzar as duas coisas.

    Nao custa chamada nova: os bytes crus das raizes ja vieram no
    `fetch_accounts` que a rota faz, e `_batch_tree` guarda a arvore
    reconstruida. O cruzamento e local.

    Devolve None quando nenhuma raiz pode ser lida, porque lista vazia aqui
    significa "ninguem sacou" e essa afirmacao precisa vir da cadeia, nunca de
    uma falha nossa.

    A assinatura, quando existe, vem de `pagamentos`. Quando nao existe, o saque
    nao e menos real: `relayed` fica False e a tela diz que a pessoa pagou a
    propria taxa, em vez de omitir a linha.
    """
    por_leaf = {}
    for p in pagamentos:
        por_leaf.setdefault((p["root_index"], p["recipient"]), p)

    # Quando a varredura notou cada saque. Unica data que existe para quem
    # pagou a propria taxa: o bit na raiz nao carrega nenhuma.
    visto_em = {}
    try:
        for root_index, leaf_index, quando in c.execute(
            "SELECT root_index, leaf_index, first_seen_at FROM settlement_collections"
        ):
            visto_em[(root_index, leaf_index)] = quando
    except sqlite3.OperationalError:
        pass            # tabela ainda nao criada: a lista sai sem carimbo

    sacados = []
    leu_alguma = False
    for item, data in zip(off_chain, dados_das_raizes):
        if data is None or not item.get("published_signature"):
            continue
        arvore = _batch_tree(c, item["batch_id"], item["root"])
        if arvore is None:
            # Nao reconstroi para a raiz publicada: nao da para dizer de quem
            # e cada leaf, entao esta raiz fica de fora em vez de chutar.
            audit_logger.error(
                f"Settlement batch {item['batch_id']} no longer rebuilds to its "
                f"published root; its collections cannot be attributed"
            )
            continue
        leu_alguma = True
        for folha in arvore["claims"]:
            if not chain.leaf_claimed(data, folha["leaf_index"]):
                continue
            pago = por_leaf.get((item["root_index"], folha["recipient"]))
            sacados.append({
                "recipient": folha["recipient"],
                "amount": folha["amount"],
                "root_index": item["root_index"],
                "leaf_index": folha["leaf_index"],
                "signature": pago["signature"] if pago else None,
                "paid_at": pago["paid_at"] if pago else None,
                # Quando a varredura viu, que nao e quando a Solana executou.
                # Nulo enquanto a varredura nao tiver passado por este leaf.
                "first_seen_at": visto_em.get((item["root_index"], folha["leaf_index"])),
                "relayed": pago is not None,
            })
    return sacados if leu_alguma else None


# A cada quanto tempo olhar a cadeia atras de saque novo. Cinco minutos porque
# o que se ganha e a RESOLUCAO do carimbo, nao o dado: quem sacou ja aparece ao
# vivo no ledger. Varrer de minuto em minuto gastaria RPC para estreitar uma
# janela que ninguem le com essa precisao.
COLLECTION_SCAN_SECONDS = int(os.getenv("COLLECTION_SCAN_SECONDS", "300"))


def varrer_saques() -> int:
    """Anota todo saque que a cadeia mostra e esta tabela ainda nao tem.

    Sincrona de proposito: toca rede e banco, e o laco que a chama a joga numa
    thread, como `conferir_saldo_do_relayer` ja faz.

    Nao tenta recuperar o passado. Um bit ligado nao diz quando foi ligado,
    entao saque anterior a primeira varredura entra com o carimbo de agora se
    for visto aqui -- por isso a primeira execucao grava muita coisa com a
    mesma data, e por isso o campo se chama `first_seen_at`. A alternativa
    seria `getSignaturesForAddress` com paginacao e parsing da instrucao, que e
    outro tamanho de trabalho e depende da devnet ainda guardar o historico.

    Devolve quantas linhas novas entraram.
    """
    try:
        import solana_settlement as chain

        idl = chain.load_idl()
    except Exception as e:
        audit_logger.warning(f"collection scan skipped, no Solana client: {e!r}")
        return 0

    from solders.pubkey import Pubkey

    pid = chain.program_id(idl)
    conn = get_db_connection()
    c = conn.cursor()
    novos = 0
    try:
        lotes = c.execute(
            """SELECT b.id, b.campaign_id, b.root_index, b.root, sc.sponsor
                 FROM settlement_batches b
                 JOIN settlement_campaigns sc ON sc.campaign_id = b.campaign_id
                WHERE b.published_signature IS NOT NULL
                ORDER BY b.id"""
        ).fetchall()
        if not lotes:
            return 0

        ja_visto = {
            (r[0], r[1], r[2])
            for r in c.execute(
                "SELECT campaign_id, root_index, leaf_index FROM settlement_collections"
            )
        }

        enderecos, meta = [], []
        for batch_id, campaign_id, root_index, root, sponsor in lotes:
            campaign = chain.campaign_pda(pid, Pubkey.from_string(sponsor), campaign_id)
            enderecos.append(chain.root_pda(pid, campaign, root_index))
            meta.append((batch_id, campaign_id, root_index, root))

        # getMultipleAccounts recusa mais de 100 enderecos por chamada, e um
        # projeto com muitas campanhas chega la sem avisar.
        rpc_url = chain.default_rpc_url()
        dados = []
        for i in range(0, len(enderecos), 100):
            dados.extend(chain.fetch_accounts(rpc_url, enderecos[i:i + 100]))

        agora = int(_time.time())
        for (batch_id, campaign_id, root_index, root), bruto in zip(meta, dados):
            if bruto is None:
                continue
            arvore = _batch_tree(c, batch_id, root)
            if arvore is None:
                continue
            for folha in arvore["claims"]:
                chave = (campaign_id, root_index, folha["leaf_index"])
                if chave in ja_visto:
                    continue
                if not chain.leaf_claimed(bruto, folha["leaf_index"]):
                    continue
                # A assinatura e um extra: ela existe so para quem sacou pelo
                # nosso relayer. Se a tabela faltar ou a consulta falhar, o
                # saque continua sendo anotado SEM ela -- deixar o erro subir
                # abortaria a varredura e o carimbo, que e a unica coisa que
                # esta funcao sabe produzir e ninguem mais sabe.
                try:
                    assinatura = c.execute(
                        "SELECT signature FROM relayer_spend WHERE batch_id = ? AND recipient = ? "
                        "ORDER BY created_at LIMIT 1",
                        (batch_id, folha["recipient"]),
                    ).fetchone()
                except sqlite3.OperationalError:
                    assinatura = None
                c.execute(
                    """INSERT OR IGNORE INTO settlement_collections
                       (campaign_id, root_index, leaf_index, batch_id, recipient,
                        amount, first_seen_at, signature)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (campaign_id, root_index, folha["leaf_index"], batch_id,
                     folha["recipient"], folha["amount"], agora,
                     assinatura[0] if assinatura else None),
                )
                novos += c.rowcount
        conn.commit()
    except Exception as e:
        audit_logger.warning(f"collection scan failed: {e!r}")
    finally:
        conn.close()
    if novos:
        audit_logger.info(f"collection scan recorded {novos} withdrawal(s) new to this table")
    return novos


async def _laco_saques():
    while True:
        await asyncio.sleep(COLLECTION_SCAN_SECONDS)
        try:
            # Toca rede, entao sai da thread do loop de eventos.
            await asyncio.to_thread(varrer_saques)
        except Exception as e:
            audit_logger.warning("Varredura de saques tropecou: %r", e)


@app.on_event("startup")
async def startup_collection_scan():
    asyncio.create_task(_laco_saques())


# --- Pace limits on the two endpoints that cost something ---------------------
# Neither of these is a hole. Both are a rate. The relayer pays real SOL for
# every withdrawal it signs, and the proof endpoint reads Solana on each call.
# A caller holding many unclaimed leaves could make the relayer pay for all of
# them in one burst, and anyone at all could make the sequencer read the chain
# in a loop. A ceiling per window turns both into a cost the caller carries.
#
# ponytail: in-memory, so it resets on restart and does not span processes.
# Move to the database or a shared cache if the sequencer is ever run more
# than once at a time.

RELAY_HOURLY_PER_ADDRESS = int(os.getenv("RELAY_HOURLY_PER_ADDRESS", "12"))

# Quanto de taxa de prioridade o relayer topa pagar por saque. A carteira do
# usuario escolhe esse valor e quem paga e o relayer, entao sem teto o cliente
# decide quanto do nosso SOL queimar. 100.000 lamports e 0,0001 SOL: suficiente
# para qualquer prioridade que uma carteira acrescente sozinha, e barato o
# bastante para nao valer a pena como ataque.
RELAY_MAX_PRIORITY_LAMPORTS = int(os.getenv("RELAY_MAX_PRIORITY_LAMPORTS", "100000"))

# 5.000 lamports por assinatura, fixo na Solana. E o rent de uma conta de
# token (165 bytes), que e a parcela que decide: uma vez por usuario por
# token, e maior que muita recompensa individual.
SOLANA_LAMPORTS_PER_SIGNATURE = 5_000
TOKEN_ACCOUNT_LEN = 165
# So a reserva, para quando a rede nao responde: o preco vem da cadeia. A
# Solana esta cortando o rent em etapas (SIMD-0437), e o numero que morava aqui
# passou a valer o dobro do cobrado sem que nada avisasse.
TOKEN_ACCOUNT_RENT_LAMPORTS = int(os.getenv("TOKEN_ACCOUNT_RENT_LAMPORTS", "754475"))
RENT_CACHE_SECONDS = 3600
_rent_lido = {"lamports": None, "at": 0.0}


def _token_account_rent() -> int:
    """Rent de uma conta de token, lido da rede e guardado por uma hora.

    Nunca levanta: e contabilidade, e nao pode derrubar um saque. Sem rede,
    vale o ultimo valor lido e, antes do primeiro, a reserva acima.
    """
    agora = _time.monotonic()
    if _rent_lido["lamports"] is not None and agora - _rent_lido["at"] < RENT_CACHE_SECONDS:
        return _rent_lido["lamports"]
    try:
        import solana_settlement as chain
        _rent_lido["lamports"] = int(chain.rpc(
            chain.default_rpc_url(), "getMinimumBalanceForRentExemption", [TOKEN_ACCOUNT_LEN]))
        _rent_lido["at"] = agora
    except Exception as e:
        audit_logger.warning(f"Could not read the token account rent: {e!r}")
    return _rent_lido["lamports"] or TOKEN_ACCOUNT_RENT_LAMPORTS


# Saque entregue como saldo comprimido (ZK Compression), sem abrir conta de
# token. Ligar so oferece a opcao: quem saca escolhe, e o normal e o padrao,
# porque converter depois sai do bolso da pessoa. Desligado por padrao: so ligar onde o programa ja tem
# `claim_reward_compressed` (a devnet tem desde 29/12/2026); sem ele, a cadeia
# recusaria todo saque de carteira nova.
#
# E so vale com um indexador configurado: a Phantom nao lista saldo comprimido
# na devnet (visto em 29/12/2026), entao sem a tela que mostra e converte a
# pessoa sacaria e acharia que nao recebeu.
COMPRESSION_RPC_URL = os.getenv("COMPRESSION_RPC_URL", "").strip()
COMPRESSED_CLAIMS_ENABLED = bool(COMPRESSION_RPC_URL) and os.getenv(
    "COMPRESSED_CLAIMS_ENABLED", "").strip().lower() in ("1", "true", "yes")
COMPRESSED_HOURLY_PER_IP = int(os.getenv("COMPRESSED_HOURLY_PER_IP", "120"))
# A fila da Light que recebe os saldos. Publica, e trocavel quando encher.
LIGHT_OUTPUT_QUEUE = os.getenv("LIGHT_OUTPUT_QUEUE", "oq1na8gojfdUhsfCpyjNt6h4JaDWtHf1yQj4koBWfto")
# O que a Light cobra por transacao que escreve um saldo, medido na devnet em
# 28/12/2026: 5.000 da arvore e 3 da folha.
LIGHT_STATE_FEE_LAMPORTS = 5_003

# O programa que a carteira usa para isso, e os dois opcodes que ela acrescenta.
COMPUTE_BUDGET_PROGRAM = "ComputeBudget111111111111111111111111111111"
_CB_SET_LIMIT, _CB_SET_PRICE = 2, 3
_CB_DEFAULT_UNITS = 200_000        # o que a Solana assume quando ninguem pede
PROOF_HOURLY_PER_IP = int(os.getenv("PROOF_HOURLY_PER_IP", "120"))

_rate_windows = defaultdict(lambda: defaultdict(list))


def within_rate(bucket: str, key: str, ceiling: int, window: int = 3600) -> bool:
    """False once `key` has spent its ceiling for this window.

    Same shape as the per-IP wallet cap on claiming: a list of timestamps,
    pruned when it is read, so nothing has to sweep it on a timer.
    """
    now = _time.time()
    hits = _rate_windows[bucket][key]
    hits[:] = [t for t in hits if now - t < window]
    if len(hits) >= ceiling:
        return False
    hits.append(now)
    return True


@app.get("/api/solana/proof/{address}")
async def get_settlement_proofs(address: str, request: Request):
    """A user's proofs, one per batch they were part of."""
    if not within_rate("proof", request.client.host, PROOF_HOURLY_PER_IP):
        raise HTTPException(
            status_code=429,
            detail="Too many proof requests from this address. Wait a little.",
        )
    user = address.strip().lower()
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT solana_address FROM solana_links WHERE user_address = ?", (user,))
    link = c.fetchone()
    if not link:
        conn.close()
        raise HTTPException(status_code=404, detail="No Solana wallet linked to this address")
    solana_address = link[0]

    # MIN() only picks the value out of the group: every row a user has in one
    # batch carries the wallet that batch was built for.
    c.execute(
        """SELECT b.id, b.campaign_id, b.root_index, b.root, b.published_signature,
                  MIN(r.solana_address)
             FROM settlement_batches b
             JOIN settlement_rewards r ON r.batch_id = b.id
            WHERE r.user_address = ? AND r.solana_address IS NOT NULL
            GROUP BY b.id
            ORDER BY b.id DESC""",
        (user,),
    )
    batches = c.fetchall()

    proofs = []
    for batch_id, campaign_id, root_index, root, signature, paid_to in batches:
        rebuilt = _batch_tree(c, batch_id, root)
        if rebuilt is None:
            # The published root is the truth; serving a proof from a different
            # tree would make the user spend a fee on a transaction the program
            # rejects.
            audit_logger.error(f"Settlement batch {batch_id} no longer rebuilds to its published root")
            continue
        claim = next((x for x in rebuilt["claims"] if x["recipient"] == paid_to), None)
        if claim:
            proofs.append(
                {
                    "batch_id": batch_id,
                    "campaign_id": campaign_id,
                    "root_index": root_index,
                    "root": root,
                    "published_signature": signature,
                    "claimed": None,
                    **claim,
                }
            )
    _mark_claimed(c, proofs)
    conn.close()
    return {"address": user, "solana_address": solana_address, "proofs": proofs}


def _mark_claimed(c, proofs: list) -> None:
    """Says which of these rewards have already been withdrawn.

    A user who reloads the page should see what they collected, not a button
    that fails. It stays None when the chain cannot be asked, so the screen says
    nothing rather than something wrong.
    """
    if not proofs:
        return
    try:
        import solana_settlement as chain

        idl = chain.load_idl()
    except Exception as e:
        audit_logger.error(
            f"Cannot tell which rewards were already withdrawn: {e!r}. "
            "Every proof will report claimed=null. Usually the wrong Python."
        )
        return

    from solders.pubkey import Pubkey

    pid = chain.program_id(idl)
    roots = {}
    for proof in proofs:
        # Prova sem `root_index` nao da para derivar: a resposta certa e "nao
        # sei", que e `claimed` seguindo None, e nao uma excecao. Levantar aqui
        # derruba o endpoint inteiro do chamador -- foi assim que a carteira
        # sumiu da tela em 26/10, por uma chave ausente numa prova entre varias.
        if proof.get("root_index") is None:
            audit_logger.warning(
                "Prova do lote %s chegou sem root_index; fica como nao sabido.",
                proof.get("batch_id"))
            continue
        c.execute(
            "SELECT sponsor FROM settlement_campaigns WHERE campaign_id = ?", (proof["campaign_id"],)
        )
        row = c.fetchone()
        if not row:
            continue
        campaign = chain.campaign_pda(pid, Pubkey.from_string(row[0]), proof["campaign_id"])
        roots[proof["batch_id"]] = str(chain.root_pda(pid, campaign, proof["root_index"]))

    # Every leaf of a batch lives in the same account, so a user asking about
    # twenty rewards costs twenty bits, not twenty account reads.
    bitmaps = _root_bitmaps(chain, sorted(set(roots.values())))
    if bitmaps is None:
        return
    for proof in proofs:
        data = bitmaps.get(roots.get(proof["batch_id"]))
        if data is not None:
            proof["claimed"] = chain.leaf_claimed(data, proof["leaf_index"])


def _batches_claimed(c, lotes: Dict[int, tuple]) -> Dict[int, bool]:
    """Diz, por lote, se o leaf daquela carteira ja foi sacado na Solana.

    Existe porque `/api/solana/holdings` prometia um campo `collected` vindo do
    bitmap da raiz e nunca o preenchia: ele era inicializado em 0 e nenhuma
    linha o incrementava. O efeito para quem usa e pior do que um zero errado.
    O valor ja sacado continuava contado como `published`, que a tela mostra
    como sacavel, entao a pessoa clicava para sacar o que ja estava na carteira
    dela e recebia "already withdrawn" do programa. Medido em 22/10/2026 na
    conta 0xb3dff5: tres posicoes sacadas na cadeia, `collected` em 0 nas tres.

    `lotes` mapeia batch_id -> (campaign_id, raiz publicada, carteira solana).
    A carteira vem da linha da recompensa, nao do vinculo atual, pelo mesmo
    motivo que `_batch_rewards` faz assim.

    Um lote ausente do retorno significa "nao sei", nunca "nao sacado": ou a
    cadeia nao respondeu, ou o lote nao reconstroi para a raiz publicada. Quem
    chama trata a ausencia como incerteza, porque contar incerteza como zero e
    o defeito que esta funcao existe para corrigir.
    """
    if not lotes:
        return {}

    # `root_index` e o que deriva o endereco da raiz na cadeia, e `_mark_claimed`
    # precisa dele. Faltava aqui: esta funcao montava a prova sem ele e o
    # endpoint de holdings respondia 500 -- a carteira inteira do usuario
    # desaparecia da tela por causa de uma chave ausente num dicionario.
    #
    # Lido de uma vez, antes do laco, e nao dentro dele: cursor do sqlite3
    # reusado no meio da propria iteracao devolve a linha errada.
    marcas = ",".join("?" * len(lotes))
    indices = {
        linha[0]: linha[1]
        for linha in c.execute(
            f"SELECT id, root_index FROM settlement_batches WHERE id IN ({marcas})",
            tuple(lotes)).fetchall()
    }

    provas = []
    for batch_id, (campaign_id, root, solana_address) in lotes.items():
        if batch_id not in indices:
            continue
        rebuilt = _batch_tree(c, batch_id, root)
        if rebuilt is None:
            continue
        claim = next((x for x in rebuilt["claims"] if x["recipient"] == solana_address), None)
        if claim is None:
            continue
        provas.append({
            "batch_id": batch_id,
            "campaign_id": campaign_id,
            "root_index": indices[batch_id],
            "leaf_index": claim["leaf_index"],
            "claimed": None,
        })
    _mark_claimed(c, provas)
    return {p["batch_id"]: p["claimed"] for p in provas if p["claimed"] is not None}


# --- The relayer -------------------------------------------------------------
# A user who earned fractions of a cent does not hold SOL, and asking them to
# buy some to collect a reward defeats the whole thing. The program already
# takes the fee payer as a signer separate from the recipient; this is the
# service that signs as that payer.
#
# It only ever signs a transaction it built itself. The client gets an unsigned
# withdrawal, adds the recipient's signature, and sends it back; before adding
# its own, the relayer rebuilds what it expects byte for byte and refuses
# anything else. So a caller cannot get the relayer's key to pay for a
# transaction of their choosing.

SETTLEMENT_RELAYER_KEYPAIR = os.getenv("SETTLEMENT_RELAYER_KEYPAIR")


def _relayer():
    if not SETTLEMENT_RELAYER_KEYPAIR:
        raise HTTPException(status_code=503, detail="SETTLEMENT_RELAYER_KEYPAIR is not configured")
    try:
        import solana_settlement as chain  # optional: the appchain runs without it
    except ImportError:
        raise HTTPException(status_code=503, detail="solders is not installed on the sequencer")
    return chain, chain.load_keypair(SETTLEMENT_RELAYER_KEYPAIR)


def _rpc_or_503(chain, method: str, params: list):
    """An unreachable chain is a 503 with a reason, not a stack trace."""
    import solana_settlement as _chain

    try:
        return chain.rpc(chain.default_rpc_url(), method, params)
    except _chain.ChainError as e:
        # The chain answered and said no: that is the node's verdict, not an outage.
        raise HTTPException(status_code=502, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Solana is unreachable: {e}")


def _root_bitmaps(chain, roots: List[str]) -> Optional[dict]:
    """The withdrawal bitmap of each reward root, keyed by its address.

    A set bit means that leaf has been withdrawn and the program refuses the
    second attempt. Asking first is what stops the relayer from paying the fee
    to find that out. Returns None when the chain cannot be reached: the
    program is still the real guard, so an unreachable RPC costs a wasted fee
    at worst and must not block anyone's withdrawal.
    """
    import base64

    if not roots:
        return {}
    try:
        accounts = chain.rpc(
            chain.default_rpc_url(),
            "getMultipleAccounts",
            [roots, {"commitment": "confirmed", "encoding": "base64"}],
        )["value"]
    except Exception as e:
        audit_logger.warning(f"Could not read reward roots, letting the withdrawal through: {e}")
        return None
    found = {}
    for address, account in zip(roots, accounts):
        if account:
            found[address] = base64.b64decode(account["data"][0])
    return found


def _claim_instruction(c, chain, relayer, user: str, batch_id: int):
    """The one withdrawal this user can make from this batch, and nothing else."""
    c.execute(
        """SELECT b.campaign_id, b.root_index, b.root, MIN(r.solana_address)
             FROM settlement_batches b
             JOIN settlement_rewards r ON r.batch_id = b.id
            WHERE b.id = ? AND r.user_address = ? AND r.solana_address IS NOT NULL
            GROUP BY b.id""",
        (batch_id, user),
    )
    row = c.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="No reward for this address in that batch")
    campaign_id, root_index, root, paid_to = row

    c.execute(
        "SELECT sponsor, mint FROM settlement_campaigns WHERE campaign_id = ?", (campaign_id,)
    )
    campaign = c.fetchone()
    if not campaign:
        raise HTTPException(
            status_code=409, detail=f"Campaign {campaign_id} was never registered on this sequencer"
        )

    rebuilt = _batch_tree(c, batch_id, root)
    if rebuilt is None:
        raise HTTPException(status_code=409, detail="Batch no longer rebuilds to its published root")
    claim = next((x for x in rebuilt["claims"] if x["recipient"] == paid_to), None)
    if claim is None:
        raise HTTPException(status_code=404, detail="No leaf for this wallet in that batch")

    from solders.pubkey import Pubkey

    instruction = chain.claim_reward(
        chain.load_idl(),
        Pubkey.from_string(paid_to),
        relayer.pubkey(),
        Pubkey.from_string(campaign[0]),
        Pubkey.from_string(campaign[1]),
        campaign_id,
        root_index,
        claim["leaf_index"],
        claim["amount"],
        [bytes.fromhex(s[2:]) for s in claim["proof"]],
    )

    # Account 3 is the reward root, per the IDL. Its bitmap says whether this
    # leaf was already withdrawn; if it was, signing would only pay for a
    # transaction the program rejects.
    root_address = str(instruction.accounts[3].pubkey)
    bitmaps = _root_bitmaps(chain, [root_address])
    if bitmaps and root_address in bitmaps:
        if chain.leaf_claimed(bitmaps[root_address], claim["leaf_index"]):
            raise HTTPException(status_code=409, detail="That reward has already been withdrawn")

    return instruction, claim, paid_to


def _compress(chain, claim):
    from solders.pubkey import Pubkey

    return chain.claim_reward_compressed(
        chain.load_idl(), claim, Pubkey.from_string(LIGHT_OUTPUT_QUEUE))


def _compressed_is_cheaper(chain, claim) -> bool:
    """Se este saque, pedido comprimido, pode e vale a pena sair assim.

    So para quem ainda nao tem conta do token: quem tem paga so a taxa no saque
    normal, e o comprimido custaria mais. Qualquer duvida -- pool que nao
    existe, prova que nao cabe, rede muda -- cai no saque normal, que sempre
    funciona.
    """
    siblings = int.from_bytes(bytes(claim.data[20:24]), "little")
    if not COMPRESSED_CLAIMS_ENABLED or siblings > chain.MAX_COMPRESSED_PROOF:
        return False
    try:
        conta, pool = chain.fetch_accounts(chain.default_rpc_url(), [
            claim.accounts[6].pubkey, chain.token_pool_address(claim.accounts[4].pubkey)])
    except Exception as e:
        audit_logger.warning(f"Could not choose the delivery, using the plain one: {e!r}")
        return False
    return conta is None and pool is not None


def _indexer(chain, method: str, params: dict) -> dict:
    """Pergunta ao indexador da ZK Compression.

    O erro nunca carrega o texto original: a URL leva a chave do provedor, e o
    `requests` a repete inteira na mensagem.
    """
    try:
        return chain.rpc(COMPRESSION_RPC_URL, method, params)["value"]
    except Exception as e:
        audit_logger.warning(f"Compression indexer failed on {method}: {type(e).__name__}")
        raise HTTPException(status_code=503, detail="The compressed balance could not be read right now. Try again shortly.")


def _compressed_items(chain, wallet: str, mint: str) -> List[dict]:
    """Os saldos comprimidos de um token que esta carteira pode converter, maior primeiro."""
    # ponytail: so a primeira pagina do indexador (ate 1.000 saldos por token);
    # seguir o cursor se alguem um dia passar disso.
    found = _indexer(chain, "getCompressedTokenAccountsByOwnerV2", {"owner": wallet, "mint": mint})["items"]
    usable = [
        i for i in found
        if i["tokenData"]["mint"] == mint and i["tokenData"]["owner"] == wallet
        and i["tokenData"]["state"] == "initialized" and not i["tokenData"].get("delegate")
        # As arvores que o nosso saque usa; as antigas nao entram na mesma prova.
        and i["account"]["merkleContext"]["treeType"] == 3
        and int(i["account"].get("lamports") or 0) == 0
    ]
    return sorted(usable, key=lambda i: int(i["tokenData"]["amount"]), reverse=True)


def _compressed_context(wallet: str):
    """Devolve (chain, carteira, tokens de campanha)."""
    try:
        import solana_settlement as chain
        from solders.pubkey import Pubkey
    except ImportError:
        raise HTTPException(status_code=503, detail="solders is not installed on the sequencer")
    try:
        owner = Pubkey.from_string(wallet.strip())
    except ValueError:
        raise HTTPException(status_code=400, detail="Not a Solana address")
    conn = get_db_connection()
    try:
        # So os tokens das campanhas daqui: qualquer um manda token comprimido
        # para qualquer carteira, e lixo de terceiro nao pode aparecer nesta tela.
        rows = conn.execute(
            """SELECT DISTINCT sc.mint, t.name, t.symbol, t.decimals
                 FROM settlement_campaigns sc LEFT JOIN token_registry t ON t.mint = sc.mint
                WHERE sc.mint IS NOT NULL AND sc.retired_at IS NULL""").fetchall()
    finally:
        conn.close()
    return chain, owner, {r["mint"]: dict(r) for r in rows}


@app.get("/api/solana/compressed/{wallet}")
def get_compressed_balances(wallet: str, request: Request):
    """O saldo que chegou comprimido, que a maioria das carteiras nao mostra."""
    if not COMPRESSION_RPC_URL:
        return {"available": False, "tokens": []}
    if not within_rate("compressed", request.client.host, COMPRESSED_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many reads from here this hour.")
    chain, owner, tokens = _compressed_context(wallet)
    held = _indexer(chain, "getCompressedTokenBalancesByOwnerV2", {"owner": str(owner)})["items"]
    out = []
    for mint in sorted({h["mint"] for h in held} & tokens.keys()):
        items = _compressed_items(chain, str(owner), mint)
        if not items:
            continue
        amounts = [int(i["tokenData"]["amount"]) for i in items]
        out.append({
            "mint": mint, "name": tokens[mint]["name"], "symbol": tokens[mint]["symbol"],
            "decimals": tokens[mint]["decimals"] if tokens[mint]["decimals"] is not None else 6,
            "amount": sum(amounts),
            # O que uma assinatura converte; o resto pede outra.
            "convertible_now": sum(amounts[:chain.MAX_DECOMPRESS_INPUTS]),
        })
    return {"available": True, "tokens": out, "account_rent_lamports": _token_account_rent(),
            # Se a tela pode oferecer o saque comprimido.
            "claims_enabled": COMPRESSED_CLAIMS_ENABLED}


class DecompressRequest(BaseModel):
    wallet: str
    mint: str


@app.post("/api/solana/compressed/prepare")
def prepare_decompression(req: DecompressRequest, request: Request):
    """Monta a conversao para token normal. Quem assina, paga e envia e o dono.

    Nao exige sessao: o destino e sempre a conta do proprio dono do saldo, e sem
    a assinatura dele a transacao nao vale nada.
    """
    if not COMPRESSION_RPC_URL:
        raise HTTPException(status_code=503, detail="COMPRESSION_RPC_URL is not configured")
    if not within_rate("compressed", request.client.host, COMPRESSED_HOURLY_PER_IP):
        raise HTTPException(status_code=429, detail="Too many reads from here this hour.")
    chain, owner, tokens = _compressed_context(req.wallet)
    if req.mint not in tokens:
        raise HTTPException(status_code=404, detail="Not a token of a campaign here")

    import base64

    from solders.hash import Hash
    from solders.message import Message
    from solders.pubkey import Pubkey
    from solders.transaction import Transaction

    mint = Pubkey.from_string(req.mint)
    items = _compressed_items(chain, str(owner), req.mint)[:chain.MAX_DECOMPRESS_INPUTS]
    if not items:
        raise HTTPException(status_code=404, detail="This wallet has no compressed balance of that token")
    proof = _indexer(chain, "getValidityProofV2", {
        "hashes": [i["account"]["hash"] for i in items], "newAddressesWithTrees": []})
    instructions = [chain.create_token_account(owner, owner, mint),
                    chain.decompress(owner, mint, items, proof)]
    blockhash = _rpc_or_503(chain, "getLatestBlockhash", [{"commitment": "finalized"}])["value"]["blockhash"]
    message = Message.new_with_blockhash(instructions, owner, Hash.from_string(blockhash))
    account = _rpc_or_503(chain, "getAccountInfo", [
        str(chain.associated_token_address(owner, mint)), {"encoding": "base64", "commitment": "confirmed"}])["value"]
    return {
        "transaction": base64.b64encode(bytes(Transaction.new_unsigned(message))).decode(),
        "amount": sum(int(i["tokenData"]["amount"]) for i in items),
        # O que a pessoa deposita para abrir a conta do token, alem da taxa.
        "rent_lamports": 0 if account else _token_account_rent(),
    }


class RelayPrepareRequest(BaseModel):
    address: str
    batch_id: int
    # So comprime para quem pediu: converter depois e pago pela pessoa.
    compressed: bool = False


@app.post("/api/solana/relay/prepare")
async def prepare_relayed_claim(req: RelayPrepareRequest):
    """Builds the withdrawal. The user only has to sign it."""
    # Per address, not per IP: the relayer's SOL is spent on behalf of an
    # account, and that is the thing worth pacing.
    if not within_rate("relay", req.address.strip().lower(), RELAY_HOURLY_PER_ADDRESS):
        raise HTTPException(
            status_code=429,
            detail="Too many withdrawals from this account this hour. Try later.",
        )
    chain, relayer = _relayer()
    conn = get_db_connection()
    c = conn.cursor()
    try:
        instruction, claim, paid_to = _claim_instruction(
            c, chain, relayer, req.address.strip().lower(), req.batch_id
        )
    finally:
        conn.close()
    compressed = req.compressed and _compressed_is_cheaper(chain, instruction)
    if compressed:
        instruction = _compress(chain, instruction)

    import base64

    from solders.hash import Hash
    from solders.message import Message
    from solders.transaction import Transaction

    # `finalized`, e nao `confirmed`, apesar de ser um blockhash mais velho.
    #
    # Com `confirmed` vem o bloco mais recente que ESTE no viu, e o no que
    # recebe o envio pode nao te-lo visto ainda -- a transacao volta com
    # BlockhashNotFound sem nada de errado nela. Num RPC publico, onde a
    # consulta e o envio caem em nos diferentes, isso acontece de verdade:
    # aconteceu aqui em 11/10/2026, no meio de uma gravacao.
    #
    # O finalizado tem ~32 slots a menos de vida util, mas todo no o conhece.
    # Trocar vida util por ser encontrado e o negocio certo, porque o que
    # consome a janela nao e a rede: e a pessoa lendo o popup da carteira.
    blockhash = _rpc_or_503(chain, "getLatestBlockhash", [{"commitment": "finalized"}])["value"]["blockhash"]
    message = Message.new_with_blockhash(
        [instruction], relayer.pubkey(), Hash.from_string(blockhash)
    )
    return {
        "transaction": base64.b64encode(bytes(Transaction.new_unsigned(message))).decode(),
        "recipient": paid_to,
        "amount": claim["amount"],
        "leaf_index": claim["leaf_index"],
        "fee_payer": str(relayer.pubkey()),
        "compressed": compressed,
    }


class RelaySubmitRequest(BaseModel):
    address: str
    batch_id: int
    transaction: str


@app.post("/api/solana/relay/submit")
async def submit_relayed_claim(req: RelaySubmitRequest):
    """Signs as fee payer and sends — but only the withdrawal we built."""
    # Per address, not per IP: the relayer's SOL is spent on behalf of an
    # account, and that is the thing worth pacing.
    if not within_rate("relay", req.address.strip().lower(), RELAY_HOURLY_PER_ADDRESS):
        raise HTTPException(
            status_code=429,
            detail="Too many withdrawals from this account this hour. Try later.",
        )
    chain, relayer = _relayer()
    conn = get_db_connection()
    c = conn.cursor()
    try:
        expected, claim, _ = _claim_instruction(
            c, chain, relayer, req.address.strip().lower(), req.batch_id
        )
    finally:
        conn.close()

    import base64

    from solders.transaction import Transaction

    try:
        transaction = Transaction.from_bytes(base64.b64decode(req.transaction))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Not a Solana transaction: {e}")

    message = transaction.message
    keys = message.account_keys

    # Separa o que a carteira acrescentou do que nos montamos. Phantom e as
    # outras prefixam ComputeBudget ao assinar; recusar isso recusava toda
    # carteira real, com uma mensagem que culpava a transacao.
    nossas, limite, preco = [], None, None
    for ix in message.instructions:
        if str(keys[ix.program_id_index]) != COMPUTE_BUDGET_PROGRAM:
            nossas.append(ix)
            continue
        dados = bytes(ix.data)
        if not dados:
            raise HTTPException(status_code=400, detail="Empty compute budget instruction")
        if dados[0] == _CB_SET_LIMIT and len(dados) >= 5:
            limite = int.from_bytes(dados[1:5], "little")
        elif dados[0] == _CB_SET_PRICE and len(dados) >= 9:
            preco = int.from_bytes(dados[1:9], "little")
        else:
            raise HTTPException(
                status_code=400,
                detail="Only compute unit limit and price are accepted alongside the withdrawal",
            )

    # A taxa de prioridade sai do bolso do relayer. O cliente escolhe os dois
    # fatores, entao o produto deles e o que precisa de teto.
    if preco:
        extra = (limite if limite is not None else _CB_DEFAULT_UNITS) * preco // 1_000_000
        if extra > RELAY_MAX_PRIORITY_LAMPORTS:
            raise HTTPException(
                status_code=400,
                detail=(f"That priority fee would cost the relayer {extra} lamports, over the "
                        f"{RELAY_MAX_PRIORITY_LAMPORTS} it accepts. Lower the priority in your wallet."),
            )

    if len(nossas) != 1:
        raise HTTPException(
            status_code=400,
            detail=(f"The transaction must carry exactly one withdrawal instruction, "
                    f"found {len(nossas)}"),
        )
    compiled = nossas[0]
    if keys[0] != relayer.pubkey():
        raise HTTPException(status_code=400, detail="The relayer must be the fee payer")
    if keys[compiled.program_id_index] != expected.program_id:
        raise HTTPException(status_code=400, detail="That instruction is not for the settlement program")
    # Vale a entrega que a pessoa assinou, e nao uma nova escolha: entre montar e
    # enviar a carteira pode ter ganhado uma conta de token. As duas pagam o
    # mesmo leaf a mesma pessoa, e abaixo o resto continua conferido byte a byte.
    compressed = False
    if COMPRESSED_CLAIMS_ENABLED:
        alternativa = _compress(chain, expected)
        if bytes(compiled.data)[:8] == bytes(alternativa.data)[:8]:
            expected, compressed = alternativa, True
    if bytes(compiled.data) != bytes(expected.data):
        raise HTTPException(status_code=400, detail="The instruction is not the withdrawal we built")
    if [keys[i] for i in compiled.accounts] != [meta.pubkey for meta in expected.accounts]:
        raise HTTPException(status_code=400, detail="The accounts are not the ones we built")

    transaction.partial_sign([relayer], message.recent_blockhash)
    try:
        transaction.verify()
    except Exception:
        raise HTTPException(status_code=400, detail="The recipient did not sign the withdrawal")

    # O que isto vai custar ao relayer, antes de enviar. As tres parcelas sao
    # deterministicas aqui: a taxa base e fixa por assinatura, a prioridade foi
    # lida da propria transacao acima, e o rent so existe se o destinatario
    # ainda nao tiver conta para este mint -- coisa que da para olhar.
    base_fee = SOLANA_LAMPORTS_PER_SIGNATURE * message.header.num_required_signatures
    priority_fee = 0
    if preco:
        priority_fee = (limite if limite is not None else _CB_DEFAULT_UNITS) * preco // 1_000_000

    if compressed:
        # Taxa de rede, nao deposito: entra na base para `rent` continuar
        # contando so quem ganhou conta nova.
        base_fee += LIGHT_STATE_FEE_LAMPORTS

    rent = 0
    mint = None
    try:
        conn2 = get_db_connection()
        row2 = conn2.execute(
            "SELECT sc.mint FROM settlement_batches b "
            "JOIN settlement_campaigns sc ON sc.campaign_id = b.campaign_id WHERE b.id = ?",
            (req.batch_id,)).fetchone()
        conn2.close()
        if row2:
            mint = row2[0]
            from solders.pubkey import Pubkey as _Pk
            ata = chain.associated_token_address(
                _Pk.from_string(claim["recipient"]), _Pk.from_string(mint))
            if not compressed and chain.fetch_accounts(chain.default_rpc_url(), [ata])[0] is None:
                # Uma vez por usuario por token, e bem mais que a taxa.
                # E a parcela que decide se atender mais gente se paga.
                rent = _token_account_rent()
    except Exception as e:
        audit_logger.warning(f"Could not price the relayed withdrawal: {e!r}")

    try:
        signature = _rpc_or_503(
            chain,
            "sendTransaction",
            [
                base64.b64encode(bytes(transaction)).decode(),
                {"encoding": "base64", "preflightCommitment": "confirmed"},
            ],
        )
    except HTTPException as e:
        # BlockhashNotFound nao e defeito do saque: e a janela da Solana
        # fechando entre montar a transacao e envia-la (~60s). O que consome
        # essa janela e a pessoa lendo o popup da carteira, e o erro cru do RPC
        # nao diz nada disso a quem esta olhando a tela.
        #
        # Nada foi gasto e nada foi perdido: a assinatura cobre o blockhash, e
        # um blockhash morto nao executa. A recompensa continua reivindicavel.
        if "BlockhashNotFound" in str(e.detail):
            raise HTTPException(
                status_code=409,
                detail=("This transaction's window closed before it was sent: Solana "
                        "accepts a blockhash for about a minute. Nothing was spent "
                        "and the reward is still there. Click withdraw again and "
                        "approve it in the wallet without waiting."),
            )
        raise

    try:
        conn3 = get_db_connection()
        conn3.execute(
            """INSERT OR IGNORE INTO relayer_spend
                   (signature, batch_id, recipient, mint, amount,
                    base_fee, priority_fee, rent_lamports, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (signature, req.batch_id, claim["recipient"], mint, claim["amount"],
             base_fee, priority_fee, rent, int(_time.time())))
        conn3.commit()
        conn3.close()
    except Exception as e:
        # A gravacao do custo nunca pode derrubar um saque que ja foi enviado.
        audit_logger.warning(f"Withdrawal {signature} sent but its cost went unrecorded: {e!r}")

    _avisar_saque_de_token(signature, claim["recipient"], mint, claim["amount"])

    audit_logger.info(
        f"Relayed withdrawal of {claim['amount']} in batch {req.batch_id}: {signature} "
        f"(cost {base_fee + priority_fee + rent} lamports: base {base_fee}, "
        f"priority {priority_fee}, rent {rent})"
    )
    return {
        "signature": signature,
        "amount": claim["amount"],
        "relayer_cost_lamports": base_fee + priority_fee + rent,
        "compressed": compressed,
    }


# Quantos usuarios novos ainda cabem antes de o alarme tocar. A medida e
# usuarios, nao lamports: meio SOL e muito ou pouco dependendo do rent, que e
# 95% do custo de um usuario novo e muda com a rede.
RELAYER_ALERT_LOW = int(os.getenv("RELAYER_ALERT_LOW", "500"))
RELAYER_ALERT_CRITICAL = int(os.getenv("RELAYER_ALERT_CRITICAL", "100"))


def _ler_ledger_bloqueante(campaign_id: int):
    """get_campaign_ledger numa thread propria, com loop proprio.

    Existe porque a funcao e assincrona por fora e sincrona por dentro. Rodar
    uma dessas com await nao libera nada; rodar em thread libera, e cada thread
    precisa do seu proprio loop para poder executa-la.
    """
    return asyncio.run(get_campaign_ledger(campaign_id))


def _relayer_economia() -> dict:
    """O que o subsidio custou, quanto resta, e se isso ja e pouco.

    Vive fora do endpoint porque o alarme le o mesmo numero que o painel
    mostra. Duas contas separadas divergem com o tempo, e a que erraria e a do
    alarme -- que so e lido quando ja e tarde.
    """
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(base_fee), 0), COALESCE(SUM(priority_fee), 0), "
            "COALESCE(SUM(rent_lamports), 0) FROM relayer_spend").fetchone()
        withdrawals, base, priority, rent = row
        first_timers = conn.execute(
            "SELECT COUNT(*) FROM relayer_spend WHERE rent_lamports > 0").fetchone()[0]
    except sqlite3.OperationalError:
        withdrawals = base = priority = rent = first_timers = 0
    finally:
        conn.close()

    balance = None
    try:
        import solana_settlement as chain
        _chain, relayer = _relayer()
        balance = _chain.rpc(_chain.default_rpc_url(), "getBalance",
                             [str(relayer.pubkey())])["value"]
    except Exception as e:
        audit_logger.warning(f"Could not read the relayer balance: {e!r}")

    # Quanto custa o proximo usuario que nunca recebeu este token: a parcela
    # que manda. Um que ja tem conta custa so a taxa.
    novo = _token_account_rent() + SOLANA_LAMPORTS_PER_SIGNATURE * 2
    cabem = (balance // novo) if balance is not None else None

    # Saldo ilegivel nao e "ok". Chamar de ok o que nao foi medido e a forma
    # mais comum de um alarme ficar calado no dia em que precisava tocar.
    if cabem is None:
        estado = "unknown"
    elif cabem <= RELAYER_ALERT_CRITICAL:
        estado = "critical"
    elif cabem <= RELAYER_ALERT_LOW:
        estado = "low"
    else:
        estado = "ok"

    return {
        "withdrawals": withdrawals,
        "first_time_recipients": first_timers,
        "spent_lamports": base + priority + rent,
        "spent_base_fee": base,
        "spent_priority_fee": priority,
        "spent_rent": rent,
        "balance_lamports": balance,
        "cost_of_next_new_recipient": novo,
        # Rent nao e despesa, e deposito: fica travado na conta do usuario e
        # volta se ela for fechada. Na pratica ninguem fecha conta de token,
        # entao o relayer trata como gasto e so a contabilidade sabe a diferenca.
        "new_recipients_affordable": cabem,
        "alert": estado,
        "alert_low_below": RELAYER_ALERT_LOW,
        "alert_critical_below": RELAYER_ALERT_CRITICAL,
    }


def _alarme_mudou(conn, chave: str, novo_estado: str) -> bool:
    """True so quando o estado deste alarme mudou desde o ultimo aviso."""
    linha = conn.execute("SELECT state FROM alert_state WHERE alert_key = ?",
                         (chave,)).fetchone()
    if linha and linha["state"] == novo_estado:
        return False
    conn.execute(
        "INSERT INTO alert_state (alert_key, state, changed_at) VALUES (?, ?, ?) "
        "ON CONFLICT(alert_key) DO UPDATE SET state = excluded.state, "
        "changed_at = excluded.changed_at",
        (chave, novo_estado, int(_time.time())))
    conn.commit()
    return True


def conferir_saldo_do_relayer() -> dict:
    """Le o saldo e grita uma vez quando ele cruza um limite.

    O relayer paga a taxa e o rent de cada saque para que ninguem precise ter
    SOL para receber o que ganhou. Quando ele seca, os saques param, e o
    sintoma nao se parece com falta de saldo: a tela mostra erro de transacao
    e nada no erro diz o que aconteceu. Este alarme existe para que esse dia
    seja previsto em vez de descoberto.

    Grita na MUDANCA. A mesma linha repetida a cada cinco minutos ensina quem
    le a ignorar a linha.
    """
    eco = _relayer_economia()
    conn = get_db_connection()
    try:
        if not _alarme_mudou(conn, "relayer_balance", eco["alert"]):
            return eco
    finally:
        conn.close()

    cabem = eco["new_recipients_affordable"]
    sol = (eco["balance_lamports"] or 0) / 1e9
    if eco["alert"] == "critical":
        audit_logger.error(
            "RELAYER CRITICO: %s SOL, cabem %s usuarios novos (limite %s). "
            "Os saques de token param quando isto zerar.",
            f"{sol:.4f}", cabem, RELAYER_ALERT_CRITICAL)
    elif eco["alert"] == "low":
        audit_logger.warning(
            "Relayer baixo: %s SOL, cabem %s usuarios novos (limite %s).",
            f"{sol:.4f}", cabem, RELAYER_ALERT_LOW)
    elif eco["alert"] == "unknown":
        audit_logger.error("Saldo do relayer ilegivel: o alarme esta cego.")
    else:
        audit_logger.info("Relayer recomposto: %s SOL, cabem %s usuarios novos.",
                          f"{sol:.4f}", cabem)
    return eco


@app.get("/api/solana/relayer")
async def relayer_economics():
    """O que o subsidio custou, e quantas pessoas ainda cabem nele.

    O relayer paga a taxa e o rent para que ninguem precise ter SOL para receber
    o que ganhou. Isso era uma frase na documentacao, com a observacao de que o
    custo nao era cobrado de ninguem e nao havia medicao dele. Agora ha.

    O rent domina: e uma vez por usuario por token, e e maior que muita
    recompensa individual. O numero que interessa nao e quanto ja gastamos, e
    quantos usuarios novos o saldo atual ainda atende.
    """
    return _relayer_economia()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

# --- Frontend Serving (Must be at the bottom) ---
if os.path.isdir("dist"):
    app.mount("/assets", StaticFiles(directory="dist/assets"), name="assets")
    
    @app.get("/{full_path:path}")
    async def serve_frontend(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found")
            
        # SEC-001: "/..%2Fblockchain.db" chegava aqui como "../blockchain.db" e servia o banco.
        # Só serve o que, resolvido, continua dentro de dist/.
        raiz = os.path.realpath("dist")
        file_path = os.path.realpath(os.path.join(raiz, full_path))
        if file_path.startswith(raiz + os.sep) and os.path.isfile(file_path):
            return FileResponse(file_path)
            
        return FileResponse("dist/index.html")

def _migrar_segredos_em_claro():
    """Troca por hash o que ainda esta legivel. Idempotente.

    Um hash sha256 sao 64 caracteres hex; os segredos emitidos aqui nunca tem
    esse formato, entao a segunda passada nao encontra nada.
    """
    conn = get_db_connection()
    try:
        for tabela, coluna, chave in (("active_miners", "node_token", "node_id"),
                                      ("faucet_settlements", "api_key_used", "id")):
            try:
                linhas = conn.execute(
                    f"SELECT {chave}, {coluna} FROM {tabela} WHERE {coluna} IS NOT NULL").fetchall()
            except sqlite3.OperationalError:
                continue  # tabela ainda nao existe neste banco
            for linha in linhas:
                valor = linha[1]
                # L2_WITHDRAW e rotulo de saque, nao segredo.
                if valor == "L2_WITHDRAW" or re.fullmatch(r"[0-9a-f]{64}", valor):
                    continue
                conn.execute(f"UPDATE {tabela} SET {coluna} = ? WHERE {chave} = ?",
                             (_hash_token(valor), linha[0]))
        conn.commit()
    finally:
        conn.close()


@app.on_event("startup")
async def startup_segredos_em_claro():
    _migrar_segredos_em_claro()


if __name__ == "__main__":
    import sqlite3 
    import uvicorn
    print("[*] Starting FaucetChain Vector Knowledge API...")
    print("[>] API will be available at: http://localhost:8000")
    print("[>] Docs available at: http://localhost:8000/docs")
    
    # proxy_headers sozinho confiaria no cabecalho de qualquer um. A lista de
    # permitidos e o que faz a diferenca: o cabecalho so vale quando a conexao
    # TCP veio de um proxy nomeado aqui.
    uvicorn.run(
        "api_server:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        log_level="info",
        proxy_headers=bool(TRUSTED_PROXIES),
        forwarded_allow_ips=TRUSTED_PROXIES or None,
    )
