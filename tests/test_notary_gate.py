"""The notary signs no epoch while check A finds a credit with no sealed row."""
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "legacy", "evm"))
import anchor_service as notary  # noqa: E402

db = os.path.join(tempfile.mkdtemp(), "chain.db")
conn = sqlite3.connect(db)
conn.executescript("""
    CREATE TABLE blocks (height INTEGER, hash TEXT, merkle_root TEXT);
    CREATE TABLE user_claims (user_address TEXT, amount REAL, tx_hash TEXT);
    CREATE TABLE mining_rewards (wallet_address TEXT, reward_amount REAL, tx_hash TEXT);
    CREATE TABLE transactions (hash TEXT, from_address TEXT, to_address TEXT, value REAL, tx_type TEXT);
""")
conn.executemany("INSERT INTO blocks VALUES (?, ?, NULL)",
                 [(h, "0x" + f"{h:064x}") for h in range(notary.ANCHOR_EPOCH_SIZE)])
conn.execute("INSERT INTO mining_rewards VALUES ('0xbb', 339.0, NULL)")  # uptime with no block
conn.commit()

notary.DB_PATH = db
notary.PRIVATE_KEY = "0x" + "11" * 32
notary.ANCHOR_RPC_URL = None

assert notary.notarize_pending_epochs() == [], "signed while a credit had no sealed row"

conn.execute("DELETE FROM mining_rewards")
conn.commit()
signed = notary.notarize_pending_epochs()
assert [e["epoch_id"] for e in signed] == [0], signed
conn.close()
print("test_notary_gate OK")
