"""Opens a mint's ZK Compression pool, which compressed withdrawals need once.

    python scripts/open_compression_pool.py <MINT> --keypair payer.json

Reads SOLANA_RPC_URL. The payer spends the rent of one token account. Running it
again finds the pool and does nothing.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import solana_settlement as chain  # noqa: E402
from solders.pubkey import Pubkey  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mint", type=Pubkey.from_string)
    parser.add_argument("--keypair", required=True, help="who pays")
    args = parser.parse_args()

    url = chain.default_rpc_url()
    pool = chain.token_pool_address(args.mint)
    if chain.fetch_accounts(url, [pool])[0] is not None:
        print(f"already open: {pool}")
        return 0
    payer = chain.load_keypair(args.keypair)
    signature = chain.send_and_confirm(
        url, [chain.create_token_pool(payer.pubkey(), args.mint)], payer, [payer])
    print(f"opened {pool}: {signature}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
