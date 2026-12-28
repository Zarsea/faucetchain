"""
FaucetChain — Auditor Independente da Cadeia (Fase C)

Verifica a cadeia nativa SEM confiar no servidor, a partir do dump público
de /api/chain/export. Qualquer pessoa pode rodar:

  python verify_chain.py                          # audita http://localhost:8000
  python verify_chain.py https://host:porta       # audita um hub remoto
  python verify_chain.py export.json              # audita um dump salvo

Verificações:
  1. Encadeamento: alturas contíguas desde o genesis (0) e parent_hash correto
  2. Hash de cada bloco: sha256(height|parent|validator|ts|merkle_root)
     (blocos legados usam o tx hash do claim como seed; genesis usa seed fixo)
  3. Merkle root dos blocos multi-claim confere com os claims do bloco
  4. Hard cap: total emitido <= 99.000.000 $CLAIM
  5. Quota horária: emissão de claims <= 2.000 $CLAIM por hora
  6. Roots de epoch notarizados: Merkle recomputado + assinatura EIP-191 do notário
  7. Conferência A: todo valor que o saldo soma (user_claims, mining_rewards)
     tem uma linha igual em transactions, e vice-versa, em unidades de 1e-8.
     A regra é a mesma do reconcile.py (tables_match_leaves), importada dele.

Dependências do auditor: requests, eth-account, eth-hash, e reconcile.py ao lado
"""

import os
import sys
import json
import hashlib
from collections import defaultdict

# Consoles Windows (cp1252) não suportam os emojis do relatório
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_hash.auto import keccak

from reconcile import checkpoint_leaves, leaf_v2, tables_match_leaves

GENESIS_SEED = "faucetchain-genesis-7777"
failures = []
checks = 0


def check(name, cond, detail=""):
    global checks
    checks += 1
    status = "PASS" if cond else "FAIL"
    print(f"{status} | {name}" + (f" | {detail}" if detail else ""))
    if not cond:
        failures.append(name)


def hex_to_bytes32(h):
    h = h[2:] if h.startswith("0x") else h
    return bytes.fromhex(h.zfill(64))


def block_leaves(txs, first_v2=None, checkpoint=None):
    """Folhas de cada bloco. Até first_v2 (v1): claim entra pelo hash, a taxa
    do selador fica de fora e todo outro movimento entra com origem, destino e
    valor, a mesma folha de movement_leaf em api_server.py. De first_v2 em
    diante (v2): toda linha entra como tipo|hash|de|para|unidades, a taxa
    também, e o bloco first_v2 leva ainda CHECKPOINT|<raiz dos antigos>."""
    leaves = defaultdict(list)
    if first_v2 and checkpoint:
        leaves[first_v2].append(f"CHECKPOINT|{checkpoint}")
    for t in txs:
        h = t["block_height"]
        if not h:
            continue
        if first_v2 and h >= first_v2:
            leaves[h].append(leaf_v2(t.get("tx_type"), t["hash"], t["from_address"], t["to_address"], t["value"]))
            continue
        if t.get("tx_type") == "MINING_FEE":
            continue
        if t.get("tx_type") == "CLAIM":
            leaves[h].append(t["hash"])
        else:
            leaves[h].append(f"{t['hash']}|{t['from_address']}|{t['to_address']}|{float(t['value'])!r}")
    return leaves


def export_checkpoint(data):
    """Raiz do CHECKPOINT refeita do export, ou None se a folha v2 não foi ligada."""
    first_v2 = data["meta"].get("leafV2From")
    if not first_v2:
        return None
    return merkle_utf8(checkpoint_leaves(
        [(cl["tx_hash"], cl["user_address"], cl["amount"], cl.get("block_height")) for cl in data["user_claims"]],
        [(m["epoch_id"], m["wallet_address"], m["reward_amount"], m.get("tx_hash")) for m in data["mining_rewards"]],
        [(s["epoch_id"], s["staker_address"], s["reward_amount"], s.get("tx_hash"))
         for s in data.get("staking_rewards", [])],
        first_v2))


def merkle_utf8(items):
    """Merkle dos claims de um bloco: leaf = keccak(utf8(tx_hash)),
    folhas ordenadas lexicograficamente (regra canônica da FaucetChain)."""
    if not items:
        return "0x" + "0" * 64
    level = [keccak(i.encode()) for i in sorted(items)]
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [keccak(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return "0x" + level[0].hex()


def merkle_bytes32(hashes):
    """Merkle dos blocos de um epoch: leaf = keccak(bytes32(blockHash))."""
    level = [keccak(hex_to_bytes32(h)) for h in hashes]
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [keccak(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return "0x" + level[0].hex()


def load_export(source):
    if source.startswith("http"):
        import requests
        return requests.get(f"{source.rstrip('/')}/api/chain/export", timeout=60).json()
    with open(source, encoding="utf-8") as f:
        return json.load(f)


# O notario publicado no README. O campo "signer" vem do proprio servidor, e
# conferir a assinatura contra ele so prova que alguem assinou: um servidor
# desonesto assinaria com outra chave e diria que e ela. Contra o site de
# producao a chave esperada e esta; para outro hub, FAUCETCHAIN_NOTARY.
PUBLISHED_NOTARY = "0xf3f4818ed851a6df8f3323b7b789350386771f3a"


def expected_notary(source: str):
    pinned = os.getenv("FAUCETCHAIN_NOTARY") or (PUBLISHED_NOTARY if "faucetchain.com.br" in source else None)
    return pinned.lower() if pinned else None


def main():
    source = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
    data = load_export(source)
    meta = data["meta"]
    blocks = data["blocks"]
    txs = data["transactions"]
    claims = data["user_claims"]
    mining = data["mining_rewards"]
    staking = data.get("staking_rewards", [])  # exports antigos não traziam
    roots = data.get("epoch_roots", [])
    notary = expected_notary(source)

    print(f"Auditando cadeia {meta['chainId']} — tip: bloco {meta['tipHeight']}, "
          f"{len(blocks)} blocos, {len(txs)} txs\n")

    # ── 1. Encadeamento ──────────────────────────────────────────────────
    heights_ok = all(b["height"] == i for i, b in enumerate(blocks))
    check("1a. alturas contíguas desde o genesis (0)", heights_ok)
    chain_ok = all(blocks[i]["parent_hash"] == blocks[i - 1]["hash"] for i in range(1, len(blocks)))
    check("1b. parent_hash encadeado em toda a cadeia", chain_ok)

    first_v2 = meta.get("leafV2From")  # exports antigos não traziam: tudo v1
    checkpoint = export_checkpoint(data)
    claims_by_block = block_leaves(txs, first_v2, checkpoint)

    # ── 2+3. Hash e Merkle root de cada bloco ────────────────────────────
    bad_hash, bad_merkle = [], []
    for b in blocks:
        h = b["height"]
        if h == 0:
            seed = GENESIS_SEED
        elif b.get("merkle_root"):
            recomputed = merkle_utf8(claims_by_block.get(h, []))
            if recomputed != b["merkle_root"]:
                bad_merkle.append(h)
            seed = b["merkle_root"]
        else:
            # bloco legado (pré-Fase B): seed = tx hash do claim único
            cl = claims_by_block.get(h, [])
            seed = cl[0] if cl else None
        if seed is not None:
            expected = "0x" + hashlib.sha256(
                f"{h}{b['parent_hash']}{b['validator']}{b['timestamp']}{seed}".encode()
            ).hexdigest()
            if expected != b["hash"]:
                bad_hash.append(h)
    check("2. hash de todos os blocos recomputado confere", not bad_hash,
          f"{len(blocks)} blocos" + (f" — inválidos: {bad_hash[:5]}" if bad_hash else ""))
    check("3. merkle_root dos blocos multi-claim confere", not bad_merkle,
          (f"inválidos: {bad_merkle[:5]}" if bad_merkle else "todos conferem"))

    # ── 4. Hard cap ──────────────────────────────────────────────────────
    total_minted = (sum(cl["amount"] for cl in claims) + sum(m["reward_amount"] for m in mining)
                    + sum(s["reward_amount"] for s in staking))
    check("4. hard cap: total emitido <= 99.000.000", total_minted <= meta["maxSupply"] + 1e-6,
          f"emitido: {total_minted:,.4f} $CLAIM")

    # ── 5. Quota horária (mints de claims) ───────────────────────────────
    per_hour = defaultdict(float)
    for cl in claims:
        per_hour[cl["timestamp"] // meta["epochDuration"]] += cl["amount"] / 0.80  # mint total do claim
    violations = {h: v for h, v in per_hour.items() if v > meta["tokensPerHour"] + 1e-6}
    check("5. quota horária respeitada em todas as horas", not violations,
          f"{len(per_hour)} horas com emissão" + (f" — violações: {violations}" if violations else ""))

    # ── 6. Roots notarizados ─────────────────────────────────────────────
    verified_roots = 0
    bad_roots = []
    for r in roots:
        if not r.get("signature"):
            continue
        rng = [b["hash"] for b in blocks if r["start_height"] <= b["height"] <= r["end_height"]]
        recomputed = merkle_bytes32(rng) if len(rng) == r["leaf_count"] else None
        msg = (f"FaucetChain-EpochRoot|{meta['chainId']}|{r['epoch_id']}|{r['start_height']}|"
               f"{r['end_height']}|{r['leaf_count']}|{r['root']}")
        try:
            signer = Account.recover_message(encode_defunct(text=msg), signature=r["signature"]).lower()
        except Exception:
            signer = None
        if recomputed == r["root"] and signer == (notary or r.get("signer")):
            verified_roots += 1
        else:
            bad_roots.append(r["epoch_id"])
    check("6. roots de epoch: merkle + assinatura do notário", not bad_roots,
          f"{verified_roots} root(s) verificados" + (f", notário {notary}" if notary else "")
          + (f" — inválidos: {bad_roots}" if bad_roots else ""))

    # ── 7. Conferência A: as tabelas contra as linhas seladas ────────────
    # As recompensas antigas sem transação ficam presas pelo CHECKPOINT, se o
    # bloco que o leva existe e a raiz dele confere.
    frozen = bool(first_v2) and any(b["height"] == first_v2 and b.get("merkle_root") for b in blocks) \
        and first_v2 not in bad_merkle
    if frozen:
        check("7. checkpoint das linhas antigas confere", True,
              f"bloco {first_v2}, raiz {checkpoint[:18]}…")
    found = tables_match_leaves(
        [(cl["tx_hash"], cl["user_address"], cl["amount"]) for cl in claims],
        [(t["hash"], t["to_address"], t["value"]) for t in txs if t.get("tx_type") == "CLAIM"],
        [(t["hash"], t["to_address"], t["value"]) for t in txs if t.get("tx_type") in ("MINING_FEE", "UPTIME")],
        [(m["wallet_address"], m["reward_amount"], m.get("tx_hash")) for m in mining],
        [(t["hash"], t["to_address"], t["value"]) for t in txs if t.get("tx_type") == "STAKE_YIELD"],
        [(s["staker_address"], s["reward_amount"], s.get("tx_hash")) for s in staking],
        frozen=frozen,
    )
    if not found:
        check("7. conferência A: saldo e linhas seladas batem", True,
              f"{len(claims)} claims, {len(mining)} recompensas")
    for f in found:
        check(f"7. conferência A: {f.check}", False, f.detail)

    print()
    if failures:
        print(f"❌ AUDITORIA REPROVADA: {len(failures)}/{checks} verificações falharam: {failures}")
        sys.exit(1)
    print(f"✅ AUDITORIA APROVADA: {checks}/{checks} verificações passaram. "
          f"A cadeia é íntegra e verificável sem confiar no servidor.")


if __name__ == "__main__":
    main()
