"""
FaucetChain — the daily batch: close and publish every campaign that has someone to pay.

Run once a day by a scheduler (cron or a systemd timer). For each active
campaign it:

    1. publishes, oldest first, any batch closed earlier and never published --
       root indexes are sequential on Solana, so a stuck batch blocks the next;
       if one still fails, the campaign is left alone today;
    2. closes a new batch (POST /api/solana/batch). The server keeps out whoever
       is under the campaign's minimum withdrawal, so a campaign with nobody at
       the minimum gets no batch and spends no rent that day;
    3. publishes it with the same code as publish_root.py.

    python daily_batches.py             # close and publish
    python daily_batches.py --dry-run   # show what is pending, close and send nothing

Environment (read from .env, which the real environment overrides), as in publish_root.py:
    FAUCETCHAIN_API, SETTLEMENT_OPERATOR_TOKEN, SETTLEMENT_OPERATOR_KEYPAIR, SOLANA_RPC_URL

Exits 1 when any campaign failed, so the scheduler shows it.
"""

import argparse
import os
import sys

import requests

import publish_root  # loads .env on import
import solana_settlement as chain


def run(api: str, token: str, publish_batch, dry_run: bool = False) -> list:
    """One pass over every active campaign. Returns the problems, one line each.

    `publish_batch(campaign_id, batch, sponsor)` sends one batch; it is passed in
    so a test can stand in for Solana.
    """
    problems = []
    campaigns = requests.get(f"{api}/api/solana/campaigns", timeout=30)
    campaigns.raise_for_status()
    for campaign in campaigns.json()["campaigns"]:
        cid, sponsor = campaign["campaign_id"], campaign["sponsor"]
        listed = requests.get(f"{api}/api/solana/batches",
                              params={"campaign_id": cid, "limit": 200}, timeout=30)
        listed.raise_for_status()
        stuck = sorted((b for b in listed.json()["batches"] if not b["published_signature"]),
                       key=lambda b: b["root_index"])
        try:
            for batch in stuck:
                print(f"campaign {cid}: batch {batch['batch_id']} was closed and never published")
                if not dry_run:
                    publish_batch(cid, batch, sponsor)
        except (Exception, SystemExit) as error:  # publish_root raises SystemExit too
            problems.append(f"campaign {cid}: batch {batch['batch_id']} did not publish: {error}")
            continue
        if dry_run:
            print(f"campaign {cid}: would close a batch if anyone is at the minimum")
            continue

        closed = requests.post(f"{api}/api/solana/batch", json={"campaign_id": cid},
                               headers={"x-operator-token": token}, timeout=30)
        if closed.status_code == 400:  # nothing to pay today, or nobody at the minimum
            print(f"campaign {cid}: {closed.json().get('detail')}")
            continue
        if closed.status_code != 200:
            problems.append(f"campaign {cid}: closing failed ({closed.status_code}): {closed.text}")
            continue
        batch = closed.json()
        print(f"campaign {cid}: closed batch {batch['batch_id']}, {batch['leaf_count']} leaves, "
              f"{batch['total_amount']} promised, {batch['held_back_recipients']} still under the minimum")
        try:
            publish_batch(cid, batch, sponsor)
        except (Exception, SystemExit) as error:
            problems.append(f"campaign {cid}: batch {batch['batch_id']} closed but did not publish "
                            f"(tomorrow's run retries it first): {error}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description="Close and publish today's batches")
    parser.add_argument("--dry-run", action="store_true", help="show what is pending, change nothing")
    args = parser.parse_args()

    api = os.getenv("FAUCETCHAIN_API", "http://localhost:8000").rstrip("/")
    token = os.getenv("SETTLEMENT_OPERATOR_TOKEN")
    if not token and not args.dry_run:
        raise SystemExit("SETTLEMENT_OPERATOR_TOKEN is not set")
    rpc_url, idl = chain.default_rpc_url(), chain.load_idl()
    operator = None if args.dry_run else chain.load_keypair(
        os.getenv("SETTLEMENT_OPERATOR_KEYPAIR", "~/.config/solana/id.json"))

    def publish_batch(cid, batch, sponsor):
        publish_root.publish(api, rpc_url, operator, idl, cid, batch, sponsor, token)

    problems = run(api, token, publish_batch, args.dry_run)
    for line in problems:
        print(line, file=sys.stderr)
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except requests.exceptions.RequestException as error:
        raise SystemExit(f"Cannot reach the node: {error}")
