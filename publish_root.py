"""
FaucetChain — take a closed batch's root to the program on Solana.

The sequencer closes the batch (POST /api/solana/batch); this script publishes
its root. From then on the payout no longer depends on the server: whoever
holds a proof withdraws straight from the campaign vault, and the program
refuses the root outright if the vault does not cover everything already
promised and not yet withdrawn.

    python publish_root.py --campaign 7 --batch 3
    python publish_root.py --campaign 7 --batch 3 --dry-run

Environment (read from .env, which the real environment overrides):
    SOLANA_RPC_URL               devnet by default
    SETTLEMENT_OPERATOR_KEYPAIR  keypair that signs publish_root
    SETTLEMENT_CAMPAIGN_SPONSOR  wallet that opened the campaign (base58)
    SETTLEMENT_OPERATOR_TOKEN    token for the appchain's operator endpoints
    FAUCETCHAIN_API              http://localhost:8000 by default
"""

import argparse
import os
import sys

# As quatro variaveis abaixo moram no .env e o script nao as lia de la, so do
# ambiente exportado -- entao publicar uma raiz dependia de alguem lembrar de
# exportar o que ja estava no disco. Mesma regra do api_server.py: o ambiente
# real vence o arquivo.
try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except ImportError:  # sem dotenv o script ainda roda com variaveis exportadas
    pass

import requests
from solders.pubkey import Pubkey

import settlement
import solana_settlement as chain


def fetch_batch(api: str, campaign_id: int, batch_id: int) -> dict:
    response = requests.get(
        f"{api}/api/solana/batches", params={"campaign_id": campaign_id}, timeout=30
    )
    response.raise_for_status()
    for batch in response.json()["batches"]:
        if batch["batch_id"] == batch_id:
            return batch
    raise SystemExit(f"Batch {batch_id} does not exist in campaign {campaign_id}")


def fetch_leaves(api: str, batch: dict) -> list:
    """The batch's leaves, refused unless they rebuild to the root about to go out.

    They go into the same transaction as the root, so a list that does not match
    it would put on Solana, next to the root, a record that contradicts it.
    """
    response = requests.get(f"{api}/api/solana/batch/{batch['batch_id']}/leaves", timeout=30)
    if response.status_code == 404:
        raise SystemExit("The appchain does not serve /api/solana/batch/{id}/leaves: deploy d518e46 first")
    response.raise_for_status()
    leaves = [
        (Pubkey.from_string(x["recipient"]), x["amount"], x["leaf_index"])
        for x in sorted(response.json()["leaves"], key=lambda x: x["leaf_index"])
    ]
    rebuilt, _ = settlement.root_and_proofs([settlement.leaf_hash(bytes(p), a, i) for p, a, i in leaves])
    if len(leaves) != batch["leaf_count"] or "0x" + rebuilt.hex() != batch["root"].lower():
        raise SystemExit(f"Batch {batch['batch_id']}: the leaves do not rebuild to its root, nothing sent")
    return leaves


def mark_published(api: str, token: str, batch_id: int, signature: str) -> None:
    response = requests.post(
        f"{api}/api/solana/batch/{batch_id}/published",
        json={"signature": signature},
        headers={"x-operator-token": token},
        timeout=30,
    )
    response.raise_for_status()


def publish(api: str, rpc_url: str, operator, idl: dict, campaign_id: int, batch: dict,
            sponsor: str, token: str = None, dry_run: bool = False):
    """Publishes one closed batch and records the signature. Returns it, or None on a dry run.

    The daily job (daily_batches.py) calls this for every batch it closes; the
    command line below is the same thing for one batch by hand.
    """
    root = bytes.fromhex(batch["root"].removeprefix("0x"))
    instruction = chain.publish_root(
        idl,
        operator.pubkey(),
        Pubkey.from_string(sponsor),
        campaign_id,
        batch["root_index"],
        root,
        batch["total_amount"],
        batch["leaf_count"],
    )

    print(f"program   {idl['address']}")
    print(f"operator  {operator.pubkey()}")
    for meta, name in zip(instruction.accounts, ("operator", "campaign", "root", "vault", "system")):
        print(f"  {name:9} {meta.pubkey}")
    print(f"root {batch['root']} index {batch['root_index']} "
          f"total {batch['total_amount']} leaves {batch['leaf_count']}")
    # The leaves go on Solana with the root: the first eight in the same
    # transaction, any beyond that in memo-only transactions right after.
    memos = chain.leaves_memos(campaign_id, batch["root_index"], fetch_leaves(api, batch))
    for memo in memos:
        print(f"memo      {memo.data.decode()}")
    if dry_run:
        print(f"data      {instruction.data.hex()}")
        return None

    signature = chain.send_and_confirm(rpc_url, [instruction, memos[0]], operator, [operator])
    print(f"published in {signature}")
    # ponytail: the extra memo signatures are only printed; record them on the
    # batch if batches ever pass eight leaves (today they hold one to three).
    for memo in memos[1:]:
        print(f"leaves in {chain.send_and_confirm(rpc_url, [memo], operator, [operator])}")

    if token:
        mark_published(api, token, batch["batch_id"], signature)
        print("recorded on the batch")
    else:
        print("SETTLEMENT_OPERATOR_TOKEN is not set: signature not recorded on the appchain",
              file=sys.stderr)
    return signature


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish a reward root on Solana")
    parser.add_argument("--campaign", type=int, required=True, help="campaign_id on Solana")
    parser.add_argument("--batch", type=int, required=True, help="batch_id from /api/solana/batch")
    parser.add_argument("--dry-run", action="store_true", help="build and show, without sending")
    args = parser.parse_args()

    api = os.getenv("FAUCETCHAIN_API", "http://localhost:8000").rstrip("/")
    sponsor = os.getenv("SETTLEMENT_CAMPAIGN_SPONSOR")
    if not sponsor:
        raise SystemExit("SETTLEMENT_CAMPAIGN_SPONSOR is not set")
    operator = chain.load_keypair(
        os.getenv("SETTLEMENT_OPERATOR_KEYPAIR", "~/.config/solana/id.json")
    )
    batch = fetch_batch(api, args.campaign, args.batch)
    if batch["published_signature"]:
        raise SystemExit(f"Batch {args.batch} was already published in {batch['published_signature']}")
    publish(api, chain.default_rpc_url(), operator, chain.load_idl(), args.campaign, batch,
            sponsor, os.getenv("SETTLEMENT_OPERATOR_TOKEN"), args.dry_run)


if __name__ == "__main__":
    # From a terminal a failed RPC should read as one line, not a traceback.
    # solana_settlement raises ChainError rather than SystemExit so that a server
    # importing it can catch the thing with an ordinary `except Exception`.
    try:
        main()
    except chain.ChainError as error:
        raise SystemExit(str(error))
    except requests.exceptions.RequestException as error:
        # Nothing is listening. The likeliest way to run this is without the
        # validator up, and a stack trace is a poor way to say so.
        raise SystemExit(f"Cannot reach the node: {error}")
