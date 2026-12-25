"""Registers a faucet the only way the server accepts: signed by its own wallet.

A test that needs a faucet takes its wallet from `carteira(semente)`, which
derives a real key from the seed, and registers it with `registrar(...)`.
"""
import hashlib
import itertools
import time

from eth_account import Account
from eth_account.messages import encode_defunct

import settlement

_CONTAS = {}
# The server refuses a signature it already saw. Registering the same wallet
# twice in one second would sign the same bytes twice, so each call steps the
# timestamp back one second, well inside the validity window.
_RECUO = itertools.count()


def carteira(semente: str) -> str:
    conta = Account.from_key(hashlib.sha256(semente.encode()).digest())
    _CONTAS[conta.address.lower()] = conta
    return conta.address.lower()


def assinatura(wallet: str, mensagem=None, por=None) -> dict:
    """Signs `mensagem(ts)` (the registration by default) with `por`'s key, or wallet's."""
    wallet = wallet.lower()
    ts = int(time.time()) - next(_RECUO) % 60
    texto = (mensagem or (lambda t: settlement.faucet_register_message(wallet, "7777", t)))(ts)
    wallet = (por or wallet).lower()
    sig = _CONTAS[wallet].sign_message(encode_defunct(text=texto)).signature.hex()
    return {"signature": sig if sig.startswith("0x") else "0x" + sig, "sig_timestamp": ts}


def registrar(client, name, wallet, **extra):
    return client.post("/api/faucethub/register",
                       json={"name": name, "wallet_address": wallet, **assinatura(wallet), **extra})
