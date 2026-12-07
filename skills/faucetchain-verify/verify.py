# -*- coding: utf-8 -*-
"""Check a FaucetChain reward batch against Solana, not against FaucetChain.

    python verify.py batch 29
    python verify.py batch 29 --rpc https://api.devnet.solana.com

The FaucetChain API is asked one thing only: which transaction published the
batch. Everything after that is read from Solana: the root the program stored,
the leaves written in memos next to it, and the root those leaves rebuild to.
The API's own leaf list is then compared against the chain, so a server that
lies about who a batch pays is caught.

Read-only. Needs a keccak-256 backend: `pip install pycryptodome` (or
eth-hash[pycryptodome]). Exit code: 0 verified, 1 a check failed,
2 inconclusive (the cluster no longer returns the transaction).
"""
import argparse
import base64
import json
import sys
import urllib.request

PROGRAM_ID = "64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm"
MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
PUBLISH_ROOT = bytes([50, 189, 35, 212, 180, 100, 87, 25])
MEMO_TAG = "faucetchain/leaves/v1"
LEAF_BYTES = 32 + 8 + 4
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def keccak(data: bytes) -> bytes:
    try:
        from Crypto.Hash import keccak as k
        return k.new(digest_bits=256, data=data).digest()
    except ImportError:
        pass
    try:
        from eth_hash.auto import keccak as k2
        return k2(data)
    except ImportError:
        sys.exit("needs keccak-256: pip install pycryptodome")


def b58decode(s: str) -> bytes:
    n = 0
    for ch in s:
        n = n * 58 + B58.index(ch)
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return b"\x00" * (len(s) - len(s.lstrip("1"))) + body


def b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(b) - len(b.lstrip(b"\x00"))) + out


def root_of(leaves) -> bytes:
    """Same tree the program verifies: keccak(left|right), an odd level repeats its last node."""
    level = [keccak(b58decode(l["recipient"]) + l["amount"].to_bytes(8, "little")
                    + l["leaf_index"].to_bytes(4, "little")) for l in leaves]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [keccak(level[i] + level[i + 1]) for i in range(0, len(level), 2)]
    return level[0]


def get_json(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "faucetchain-verify/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("what", choices=["batch"])
    p.add_argument("batch_id", type=int)
    p.add_argument("--api", default="https://www.faucetchain.com.br")
    p.add_argument("--rpc", default="https://api.devnet.solana.com")
    a = p.parse_args()

    failed = []

    def check(name, ok, detail=""):
        print(("  ok    " if ok else "  FAIL  ") + name + ("" if ok else f"  -- {detail}"))
        if not ok:
            failed.append(name)

    server = get_json(f"{a.api.rstrip('/')}/api/solana/batch/{a.batch_id}/leaves")
    sig = server["published_signature"]
    print(f"batch {a.batch_id}: campaign {server['campaign_id']}, root #{server['root_index']}, tx {sig}\n")
    if not sig:
        check("batch was published on Solana", False, "the server has no transaction for it; nobody can withdraw from it")
        return 1

    tx = get_json(a.rpc, {"jsonrpc": "2.0", "id": 1, "method": "getTransaction",
                          "params": [sig, {"encoding": "json", "commitment": "confirmed",
                                           "maxSupportedTransactionVersion": 0}]}).get("result")
    if tx is None:
        # Devnet prunes old history, so a missing transaction is not proof of a lie.
        print("  ??    the cluster does not return this transaction. Devnet prunes old\n"
              "        history; this is inconclusive, not a failure. Try an archive RPC.")
        return 2
    check("transaction succeeded", tx["meta"]["err"] is None, tx["meta"]["err"])

    msg = tx["transaction"]["message"]
    loaded = tx["meta"].get("loadedAddresses") or {}
    keys = msg["accountKeys"] + loaded.get("writable", []) + loaded.get("readonly", [])
    published, chain_leaves = None, []
    for ix in msg["instructions"]:
        program, data = keys[ix["programIdIndex"]], b58decode(ix["data"])
        if program == PROGRAM_ID and data[:8] == PUBLISH_ROOT:
            published = {"root": data[12:44],
                         "total": int.from_bytes(data[44:52], "little"),
                         "count": int.from_bytes(data[52:56], "little")}
        elif program == MEMO_PROGRAM:
            parts = data.decode("utf-8", "replace").split(" ")
            if len(parts) == 4 and parts[0] == MEMO_TAG and int(parts[2]) == server["root_index"]:
                raw = base64.b64decode(parts[3])
                chain_leaves += [{"leaf_index": int.from_bytes(raw[i + 40:i + 44], "little"),
                                  "recipient": b58encode(raw[i:i + 32]),
                                  "amount": int.from_bytes(raw[i + 32:i + 40], "little")}
                                 for i in range(0, len(raw), LEAF_BYTES)]

    check("the FaucetChain program published a root here", published is not None,
          "no publish_root instruction in this transaction")
    if published is None:
        return 1
    chain_root = "0x" + published["root"].hex()
    check("server's root is the root on Solana", server["root"].lower() == chain_root,
          f"server {server['root']} vs chain {chain_root}")

    if chain_leaves:
        chain_leaves.sort(key=lambda l: l["leaf_index"])
        mine = [{k: l[k] for k in ("leaf_index", "recipient", "amount")}
                for l in sorted(server["leaves"], key=lambda l: l["leaf_index"])]
        check("server's leaf list matches the leaves on Solana", mine == chain_leaves,
              "the server reports different recipients or amounts")
        leaves = chain_leaves
    else:
        print("  --    no leaves memo (batch published before leaves went on-chain);\n"
              "        checking the server's leaves against the on-chain root instead.")
        leaves = server["leaves"]

    check("leaves rebuild the published root", "0x" + root_of(leaves).hex() == chain_root)
    check("leaf count matches the root", len(leaves) == published["count"],
          f"{len(leaves)} vs {published['count']}")
    check("amounts add up to the root's total", sum(l["amount"] for l in leaves) == published["total"],
          f"{sum(l['amount'] for l in leaves)} vs {published['total']}")

    print()
    print(f"{len(failed)} check(s) failed." if failed else "batch verified against Solana.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
