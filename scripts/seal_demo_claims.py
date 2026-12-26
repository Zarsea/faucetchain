"""Close the 13 `demo_` claims that no block ever saw, so check A can pass.

Check A pairs every user_claims row with a CLAIM transaction of the same hash,
address and units. Thirteen rows from April and May, with `demo_` hashes,
have none: they were credited outside the sealer. The migration checkpoint
pins old rewards but deliberately not claims, so until these are settled the
notary signs nothing.

What this does:
  - deletes the ones worth 0 (nobody's balance changes);
  - for each one with value, writes the CLAIM transaction it never got, same
    hash, address and amount, with block_height 0, so the next block seals it.
    The balance does not move: CLAIM rows are a mirror, the credit is the
    user_claims row that is already there.

It runs only when the next block is v2 (`--leaf-v2-from` <= tip + 1). In a v1
block the sealer hashes a pending CLAIM as a movement and verify_chain reads a
CLAIM as its bare hash, so the auditor would reject that block's root.

Order on the server (the API reads LEAF_V2_FROM_HEIGHT only at start):
  1. stop the API and back up blockchain.db;
  2. python scripts/seal_demo_claims.py --leaf-v2-from N            (dry run)
     python scripts/seal_demo_claims.py --leaf-v2-from N --apply
  3. start the API with LEAF_V2_FROM_HEIGHT=N.
"""

import argparse
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import reconcile  # noqa: E402

ZERO = "0x0000000000000000000000000000000000000000"


def plan(conn):
    """(rows to delete, rows to seal): demo_ claims with no CLAIM transaction."""
    rows = conn.execute(
        "SELECT uc.id, uc.tx_hash, uc.user_address, uc.amount, uc.timestamp, uc.source_platform "
        "FROM user_claims uc WHERE uc.tx_hash LIKE 'demo\\_%' ESCAPE '\\' AND NOT EXISTS "
        "(SELECT 1 FROM transactions t WHERE t.hash = uc.tx_hash AND t.tx_type = 'CLAIM')"
    ).fetchall()
    zero = [r for r in rows if reconcile._units(r[3]) == 0]
    valued = [r for r in rows if reconcile._units(r[3]) != 0]
    return zero, valued


def apply(conn, zero, valued):
    conn.executemany("DELETE FROM user_claims WHERE id = ?", [(r[0],) for r in zero])
    conn.executemany(
        "INSERT INTO transactions (hash, block_height, from_address, to_address, value, "
        "gas_price, timestamp, tx_type, source_platform) VALUES (?, 0, ?, ?, ?, 0, ?, 'CLAIM', ?)",
        [(h, ZERO, addr, amount, ts, src or "WEB3") for _, h, addr, amount, ts, src in valued])
    conn.commit()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--leaf-v2-from", type=int, required=True,
                    help="the LEAF_V2_FROM_HEIGHT the API will be started with")
    ap.add_argument("--db", default=os.path.join(ROOT, "blockchain.db"))
    ap.add_argument("--apply", action="store_true", help="write the changes")
    args = ap.parse_args(argv)

    conn = sqlite3.connect(args.db)
    tip = conn.execute("SELECT COALESCE(MAX(height), 0) FROM blocks").fetchone()[0]
    if args.leaf_v2_from > tip + 1:
        print(f"REFUSED: the tip is {tip}, so block {tip + 1} would be v1 and its root would not "
              f"verify. Use --leaf-v2-from {tip + 1} (or lower if v2 is already on).")
        return 1

    zero, valued = plan(conn)
    print(f"tip {tip}; next block {tip + 1} is v2 (LEAF_V2_FROM_HEIGHT={args.leaf_v2_from})")
    print(f"\n{len(zero)} demo_ claims worth 0, to delete:")
    for r in zero:
        print(f"  {r[1]:<18} {r[2]}")
    print(f"\n{len(valued)} demo_ claims with value, to seal as CLAIM:")
    for r in valued:
        print(f"  {r[1]:<18} {r[2]:<44} {r[3]}")

    if not args.apply:
        print("\nNothing written. Re-run with --apply.")
        return 0

    apply(conn, zero, valued)
    left = [f for f in (reconcile.tables_match_sealed_rows(conn) or [])
            if f.check in ("claim without its CLAIM row", "CLAIM row outside the balance")]
    conn.close()
    if left:
        for f in left:
            print(f"  STILL OPEN: {f}")
        print("\nCheck A still sees claims out of step. Restore the backup.")
        return 1
    print("\nApplied. Every claim now has its CLAIM row; start the API with "
          f"LEAF_V2_FROM_HEIGHT={args.leaf_v2_from}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
