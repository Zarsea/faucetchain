"""
FaucetChain — do the books close?

Every check here is a sentence about the ledger that must be true, written so
that a violation names the numbers rather than saying "failed". They are not
opinions about the accounting: each one is derived from the definitions
api_server already uses — `get_total_minted` for supply, and the same columns
`get_user_balance` sums — so a disagreement is a real one and not two
implementations of the same idea drifting apart.

Two of these would have caught defects this project actually shipped:

  - 777,877,877 $CLAIM locked in staking_positions by an account that had ever
    earned 6.26, against a supply of 99,000,000. Nothing ever asked whether the
    stake could exist.
  - A partner budget drained by the gross while the treasury's share of it was
    credited to nobody, so the difference went back to the partner.

Both sat in the tables for months. Neither broke a test, because no test was
looking at the books as a whole.

It is a pure function of a database connection: no clock, no network, nothing
to configure. That is what lets it run in CI against a database a test built,
and against production on demand.

    python reconcile.py                 # the live database
    python reconcile.py --db other.db
"""

import argparse
import os
import sqlite3
import sys
from collections import Counter

MAX_SUPPLY = 99_000_000.0

# Money is stored as REAL here, so sums of many rows drift in the last places.
# A cent is far below anything that matters and far above float noise.
TOLERANCE = 0.01


class Finding:
    """One broken invariant, with the numbers that broke it."""

    def __init__(self, check: str, detail: str):
        self.check = check
        self.detail = detail

    def __str__(self) -> str:
        return f"{self.check}: {self.detail}"


def _scalar(c, sql, params=()):
    c.execute(sql, params)
    row = c.fetchone()
    return (row[0] if row and row[0] is not None else 0) or 0


def total_minted(c) -> float:
    """Every $CLAIM that has ever come into existence.

    The same definition as api_server.get_total_minted: user_claims,
    mining_rewards and staking_rewards. Staking yield is minted, not moved --
    the unstake pays principal plus a yield that existed nowhere before -- so
    leaving it out made the cap check read less than was really issued.
    """
    try:
        staking = _scalar(c, "SELECT COALESCE(SUM(reward_amount), 0) FROM staking_rewards")
    except sqlite3.OperationalError:
        staking = 0.0  # database from before the staking pool
    return (_scalar(c, "SELECT COALESCE(SUM(amount), 0) FROM user_claims")
            + _scalar(c, "SELECT COALESCE(SUM(reward_amount), 0) FROM mining_rewards")
            + staking)


def supply_within_cap(c):
    """Nothing may mint past the cap the whitepaper states."""
    minted = total_minted(c)
    if minted > MAX_SUPPLY + TOLERANCE:
        return Finding(
            "supply above the cap",
            f"{minted:,.2f} minted against a cap of {MAX_SUPPLY:,.0f}",
        )
    return None


def stake_within_supply(c):
    """Nobody can lock tokens that were never created.

    This is the ghost-stake check. It reads active positions only: a voided one
    is recorded on purpose and is not a claim on anything.
    """
    try:
        staked = _scalar(
            c, "SELECT COALESCE(SUM(deposit_amount), 0) FROM staking_positions WHERE is_spent = 0")
    except sqlite3.OperationalError:
        return None  # no staking on this installation
    minted = total_minted(c)
    if staked > minted + TOLERANCE:
        return Finding(
            "more staked than exists",
            f"{staked:,.2f} locked against {minted:,.2f} ever minted",
        )
    return None


def no_negative_balances(c):
    """A balance below zero means something was spent twice.

    Balance is summed exactly as get_user_balance does it, including the
    exclusion of CLAIM, MINING_FEE, UPTIME and STAKE_YIELD rows from transactions — those mirror
    mints already counted, and counting them again doubles every claim.
    """
    try:
        addresses = [r[0] for r in c.execute(
            "SELECT user_address FROM user_claims "
            "UNION SELECT wallet_address FROM mining_rewards "
            "UNION SELECT from_address FROM transactions "
            "UNION SELECT to_address FROM transactions"
        ) if r[0]]
    except sqlite3.OperationalError:
        return None

    mirrors = "(tx_type IS NULL OR tx_type NOT IN ('CLAIM','MINING_FEE','UPTIME','STAKE_YIELD'))"
    for addr in addresses:
        balance = (
            _scalar(c, "SELECT COALESCE(SUM(amount), 0) FROM user_claims WHERE user_address = ?", (addr,))
            + _scalar(c, "SELECT COALESCE(SUM(reward_amount), 0) FROM mining_rewards WHERE wallet_address = ?", (addr,))
            + _scalar(c, f"SELECT COALESCE(SUM(value), 0) FROM transactions WHERE to_address = ? AND {mirrors}", (addr,))
            - _scalar(c, f"SELECT COALESCE(SUM(value), 0) FROM transactions WHERE from_address = ? AND {mirrors}", (addr,))
        )
        if balance < -TOLERANCE:
            return Finding("negative balance", f"{addr} holds {balance:,.4f}")
    return None


def no_claim_counted_twice(c):
    """One proof of claim, one credit.

    A duplicated tx_hash in user_claims is the same work paid for more than
    once, which the hourly quota would never notice: it counts what was minted,
    not what it was minted for.
    """
    try:
        c.execute(
            "SELECT tx_hash, COUNT(*) FROM user_claims WHERE tx_hash IS NOT NULL "
            "GROUP BY tx_hash HAVING COUNT(*) > 1 LIMIT 1")
    except sqlite3.OperationalError:
        return None
    row = c.fetchone()
    if row:
        return Finding("claim credited twice", f"{row[0]} appears {row[1]} times")
    return None


def treasury_share_is_accounted_for(c):
    """A budget that drained must have paid the treasury something.

    The drip debits the partner's budget by the gross and splits it. When the
    treasury's part is computed and credited nowhere, the budget still drains
    and withdraw_surplus hands the difference back to the partner -- which is
    exactly what happened. The check does not assume the ratio, only that the
    share exists, so changing 80/20 does not make it lie.
    """
    try:
        rows = list(c.execute(
            "SELECT campaign_id, spent_total, treasury_owed FROM campaign_budget WHERE spent_total > 0"))
    except sqlite3.OperationalError:
        return None  # campaigns not set up on this installation

    findings = []
    for campaign_id, spent, owed in rows:
        paid = _scalar(
            c,
            "SELECT COALESCE(SUM(amount), 0) FROM settlement_rewards "
            "WHERE campaign_id = ? AND user_address LIKE '0xfaucetchaintreasury%'",
            (campaign_id,),
        )
        if (owed or 0) + paid <= 0:
            users = _scalar(
                c,
                "SELECT COALESCE(SUM(amount), 0) FROM settlement_rewards "
                "WHERE campaign_id = ? AND user_address NOT LIKE '0xfaucetchaintreasury%'",
                (campaign_id,),
            )
            findings.append(Finding(
                "treasury share vanished",
                f"campaign {campaign_id} drew {spent:,.0f}, paid users {users:,.0f}, "
                f"and the treasury has nothing -- {spent - users:,.0f} unaccounted",
            ))
    return findings or None


def escrow_is_actually_held(c):
    """Every $CLAIM a faucet is shown as having locked must be in the treasury.

    `faucet_reserves.amount` is what the board prints as escrowed and what the
    withdrawal spends from the treasury. The money itself arrives by one
    RESERVE_LOCK transfer and leaves by RESERVE_RELEASE or by paying a user. If
    the column and the transfers disagree, the board shows a guarantee that is
    not there and a withdrawal draws on a treasury that cannot cover it --
    which mints $CLAIM out of nothing and pushes the treasury negative.

    It has happened once. The reserve began as a declaration that moved no
    money, and when locking arrived the rows written under the old rule kept
    their numbers: one faucet showed 1,000 escrowed against a treasury holding
    nothing. Nobody withdrew, so nothing was minted, and the only reason is
    that the amounts were below the withdrawal minimum.
    """
    try:
        declarado = _scalar(c, "SELECT COALESCE(SUM(amount), 0) FROM faucet_reserves")
    except sqlite3.OperationalError:
        return None  # nenhuma torneira caucionou nesta instalacao

    travado = _scalar(
        c,
        "SELECT COALESCE(SUM(value), 0) FROM transactions "
        "WHERE tx_type = 'RESERVE_LOCK'",
    )
    devolvido = _scalar(
        c,
        "SELECT COALESCE(SUM(value), 0) FROM transactions "
        "WHERE tx_type = 'RESERVE_RELEASE'",
    )
    # O que ja foi pago a usuarios saindo da caucao. A transferencia do saque
    # nao carrega o id da torneira, entao a origem e quem diz: se saiu da
    # tesouraria, saiu de uma caucao.
    pago = _scalar(
        c,
        "SELECT COALESCE(SUM(t.value), 0) FROM transactions t "
        "JOIN faucet_settlements s ON s.tx_hash = t.hash "
        "WHERE t.from_address LIKE '0xfaucetchaintreasury%'",
    )
    disponivel = travado - devolvido - pago

    if abs(declarado - disponivel) > 1e-6:
        return [Finding(
            "escrow not held",
            f"faucets are shown as having locked {declarado:,.4f} $CLAIM, but the "
            f"treasury holds {disponivel:,.4f} of reserve money "
            f"(locked {travado:,.4f}, released {devolvido:,.4f}, paid out {pago:,.4f})",
        )]
    return None


def _units(v) -> int:
    """Amounts compared as integers of 1e-8: equal means equal, not 'within a cent'."""
    return round(float(v) * 10**8)


def leaf_v2(kind, tx_hash, from_addr, to_addr, value) -> str:
    """Block leaf from the first v2 height on: kind|hash|from|to|units.

    The v1 leaf took a claim by its hash alone and left the sealer fee out, so
    a claim's amount could change with no root noticing. Here every row carries
    its kind and its amount in units of 1e-8, and the fee is a leaf of its own.
    An untyped row has an empty kind. api_server seals with this and
    verify_chain recomputes with it.
    """
    return f"{kind or ''}|{tx_hash}|{from_addr}|{to_addr}|{_units(value)}"


def checkpoint_leaves(user_claims, mining_rows, staking_rows, first_v2) -> list:
    """What the CHECKPOINT leaf of block `first_v2` freezes.

    The credits the balance reads that no v2 leaf will ever pin: claims credited
    before that block (and those credited with no block at all), and the mining
    and staking rewards written before those tables had tx_hash -- every row
    since carries one. Freezing pins the value from here on; it does not prove
    the value was right before.

      user_claims  (tx_hash, address, amount, block_height)
      mining_rows  (epoch_id, wallet, amount, tx_hash)
      staking_rows (epoch_id, staker, amount, tx_hash)
    """
    return ([f"USER_CLAIM|{h}|{a}|{_units(v)}" for h, a, v, b in user_claims if not b or b < first_v2]
            + [f"MINING_REWARD|{e}|{w}|{_units(v)}" for e, w, v, h in mining_rows if h is None]
            + [f"STAKING_REWARD|{e}|{w}|{_units(v)}" for e, w, v, h in staking_rows if h is None])


def tables_match_leaves(user_claims, claim_rows, fee_rows, mining_rows,
                        yield_rows=(), staking_rows=(), frozen=False) -> list:
    """Check A: every amount the balance sums has an identical sealed row.

    The balance adds user_claims and mining_rewards; the block roots pin rows of
    transactions. Nothing tied the two, so a credit could exist with no row in
    any block, and a sealed row could disagree with the credit that is paid.
    Pure on purpose: reconcile feeds it from the database and verify_chain from
    the public export, so the rule cannot drift between them.

      user_claims  (tx_hash, address, amount)   claim_rows  (hash, to, value) of CLAIM
      fee_rows     (hash, to, value) of MINING_FEE and UPTIME
      mining_rows  (wallet, amount, tx_hash) -- tx_hash None on rows written
                   before mining_rewards had the column
      yield_rows   (hash, to, value) of STAKE_YIELD
      staking_rows (staker, amount, tx_hash) of staking_rewards, same rule

    A reward with a tx_hash pairs with that fee only, and only if wallet and
    units agree. Rows from before the column fall back to wallet and units.
    ponytail: the fallback can pair an old uptime row with an old fee of the
    same size; backfilling tx_hash on old rows would make every pair exact.

    frozen: a CHECKPOINT leaf (checkpoint_leaves) was verified, so old rewards
    with no transaction are pinned there and not reported. Old claims still
    are: a claim with no CLAIM row is a question for a person, not noise.
    """
    def counted(rows, key):
        out = Counter()
        for r in rows:
            out[key(r)] += 1
        return out

    def summary(check, keys, total, what):
        sample = ", ".join(list(dict.fromkeys(str(k[0])[:14] for k in keys))[:3])
        return Finding(check, f"{sum(keys.values()):,} {what} adding up to "
                              f"{total / 10**8:,.8f}" + (f" (e.g. {sample})" if sample else ""))

    findings = []
    credits = counted(user_claims, lambda r: (r[0], r[1], _units(r[2])))
    sealed = counted(claim_rows, lambda r: (r[0], r[1], _units(r[2])))
    for check, extra, what in (
        ("claim without its CLAIM row", credits - sealed, "user_claims rows with no CLAIM transaction"),
        ("CLAIM row outside the balance", sealed - credits, "CLAIM transactions with no user_claims row"),
    ):
        if extra:
            findings.append(summary(check, extra, sum(k[2] * n for k, n in extra.items()), what))

    def pair(tx_rows, credit_rows):
        by_hash = {r[0]: (r[1], _units(r[2])) for r in tx_rows}
        used, loose = set(), []
        credits = Counter()
        for r in credit_rows:
            key = (r[0], _units(r[1]))
            h = r[2] if len(r) > 2 else None
            if h is None:
                loose.append(key)
            elif by_hash.get(h) == key and h not in used:
                used.add(h)
            else:
                credits[key] += 1  # points at no row, or at a row that says otherwise
        rows = counted([r for r in tx_rows if r[0] not in used], lambda r: (r[1], _units(r[2])))
        loose = Counter(loose)
        matched = rows & loose
        # A verified checkpoint pins the old rows' values, so the old ones
        # left over are no longer findings. A row with a hash still has to
        # meet its transaction.
        return rows - matched, credits + (Counter() if frozen else loose - matched)

    # Uptime rewards paid before _distribute_epoch wrote an UPTIME row, and
    # staking yield paid before STAKE_YIELD rows, land in the second finding
    # of their pair: nothing of them is in any block.
    for tx_rows, credit_rows, row_check, row_what, credit_check, credit_what in (
        (fee_rows, mining_rows,
         "MINING_FEE or UPTIME outside the balance", "MINING_FEE/UPTIME transactions with no mining_rewards row",
         "mining reward without a transaction", "mining_rewards rows with no MINING_FEE or UPTIME"),
        (yield_rows, staking_rows,
         "STAKE_YIELD outside the balance", "STAKE_YIELD transactions with no staking_rewards row",
         "staking reward without a transaction", "staking_rewards rows with no STAKE_YIELD"),
    ):
        rows, credits = pair(tx_rows, credit_rows)
        for check, extra, what in ((row_check, rows, row_what), (credit_check, credits, credit_what)):
            if extra:
                findings.append(summary(check, extra, sum(k[1] * n for k, n in extra.items()), what))
    return findings


def tables_match_sealed_rows(c):
    """Check A against the live database."""
    try:
        uc = list(c.execute("SELECT tx_hash, user_address, amount FROM user_claims"))
        cl = list(c.execute("SELECT hash, to_address, value FROM transactions WHERE tx_type = 'CLAIM'"))
        fee = list(c.execute("SELECT hash, to_address, value FROM transactions WHERE tx_type IN ('MINING_FEE', 'UPTIME')"))
        try:
            mr = list(c.execute("SELECT wallet_address, reward_amount, tx_hash FROM mining_rewards"))
        except sqlite3.OperationalError:
            # a database the new server never opened has no tx_hash column yet
            mr = [(w, a, None) for w, a in c.execute("SELECT wallet_address, reward_amount FROM mining_rewards")]
    except sqlite3.OperationalError:
        return None
    yl = list(c.execute("SELECT hash, to_address, value FROM transactions WHERE tx_type = 'STAKE_YIELD'"))
    try:
        sr = list(c.execute("SELECT staker_address, reward_amount, tx_hash FROM staking_rewards"))
    except sqlite3.OperationalError:
        try:  # staking_rewards from before the tx_hash column
            sr = [(w, a, None) for w, a in c.execute("SELECT staker_address, reward_amount FROM staking_rewards")]
        except sqlite3.OperationalError:
            sr = []  # no staking pool on this installation
    return tables_match_leaves(uc, cl, fee, mr, yl, sr, frozen=_checkpoint_sealed(c)) or None


def _checkpoint_sealed(c) -> bool:
    """The block at LEAF_V2_FROM_HEIGHT exists, so it carries the CHECKPOINT
    leaf. ponytail: trusts that block's root; verify_chain is what recomputes
    the checkpoint from the export."""
    h = int(os.getenv("LEAF_V2_FROM_HEIGHT", "0"))
    if not h:
        return False
    try:
        return c.execute("SELECT 1 FROM blocks WHERE height = ? AND merkle_root IS NOT NULL",
                         (h,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


CHECKS = (
    supply_within_cap,
    stake_within_supply,
    no_negative_balances,
    no_claim_counted_twice,
    treasury_share_is_accounted_for,
    escrow_is_actually_held,
    tables_match_sealed_rows,
)


def reconcile(conn) -> list:
    """Every broken invariant, in the order they are checked. Empty means the
    books close.

    A check returns one Finding, a list of them, or None. The list matters: the
    treasury check used to stop at the first campaign it found, which reported
    one offender when the database held nine. A reconciliation that under-counts
    is worse than none, because it is believed.
    """
    c = conn.cursor()
    out = []
    for check in CHECKS:
        found = check(c)
        if found is None:
            continue
        out.extend(found if isinstance(found, list) else [found])
    return out


SCHEMA = (
    "CREATE TABLE user_claims (user_address TEXT, amount REAL, tx_hash TEXT)",
    "CREATE TABLE mining_rewards (wallet_address TEXT, reward_amount REAL, tx_hash TEXT)",
    "CREATE TABLE staking_rewards (staker_address TEXT, reward_amount REAL, tx_hash TEXT)",
    "CREATE TABLE transactions (hash TEXT, from_address TEXT, to_address TEXT, "
    "value REAL, tx_type TEXT)",
    "CREATE TABLE staking_positions (token_id INTEGER, staker_address TEXT, "
    "deposit_amount REAL, is_spent INTEGER DEFAULT 0)",
    "CREATE TABLE campaign_budget (campaign_id INTEGER, spent_total INTEGER, "
    "treasury_owed INTEGER)",
    "CREATE TABLE settlement_rewards (campaign_id INTEGER, user_address TEXT, amount INTEGER)",
    "CREATE TABLE faucet_reserves (faucet_wallet TEXT, amount REAL)",
    "CREATE TABLE faucet_settlements (tx_hash TEXT)",
)


def _books(rows=()):
    """A small ledger in memory, so each invariant can be shown catching the
    thing it exists for rather than asserted to."""
    conn = sqlite3.connect(":memory:")
    for statement in SCHEMA:
        conn.execute(statement)
    conn.execute("INSERT INTO user_claims VALUES ('0xaa', 1000.0, '0x1')")
    # The sealed row every credit has: without it check A rightly calls the
    # ledger broken, and every other case would be read against a dirty base.
    conn.execute("INSERT INTO transactions VALUES ('0x1', '0x0000000000000000000000000000000000000000', '0xaa', 1000.0, 'CLAIM')")
    for sql in rows:
        conn.execute(sql)
    return conn


def asset_solvency(rows):
    """Solvency one asset at a time, and a verdict that refuses to average.

    A reserve only answers for obligations in its own denomination. The report
    used to add every faucet's $CLAIM together, compare it against $CLAIM
    micro-claims, and publish one `systemSolvent` -- which said nothing at all
    about the campaign tokens users are actually owed, while looking like it
    had. A surplus of $CLAIM does not pay a shortfall of somebody's SPL mint,
    and no single boolean can mean both.

    `rows` are dicts with `asset`, `reserve` and `obligations`; a reserve of
    None means it could not be read, which is not the same as zero and must not
    resolve to solvent.

    Returns (rows_with_verdict, all_solvent) where all_solvent is None when any
    asset could not be evaluated: unknown is its own answer.
    """
    out, unknown, insolvent = [], False, False
    for row in rows:
        reserve, owed = row.get("reserve"), row.get("obligations") or 0
        if reserve is None:
            solvent = None
            unknown = True
        else:
            solvent = reserve + TOLERANCE >= owed
            insolvent = insolvent or not solvent
        out.append({**row, "solvent": solvent,
                    "shortfall": None if reserve is None else max(0.0, owed - reserve)})
    if insolvent:
        return out, False
    return out, (None if unknown else True)


def _self_check() -> None:
    # A ledger with one honest claim and nothing else closes.
    assert reconcile(_books()) == [], "a clean ledger was reported broken"

    # Each invariant catches the defect it was written for. The cases are the
    # real ones, scaled down: the numbers are this project's own history.
    cases = {
        "supply above the cap": (
            f"INSERT INTO mining_rewards VALUES ('0xbb', {MAX_SUPPLY * 2}, NULL)",),
        "more staked than exists": (
            "INSERT INTO staking_positions VALUES (4, 'ghost@x.io', 777777777, 0)",),
        "negative balance": (
            "INSERT INTO transactions VALUES ('0xh', '0xaa', '0xbb', 5000.0, NULL)",),
        "claim credited twice": (
            "INSERT INTO user_claims VALUES ('0xaa', 1.0, '0x1')",),
        "treasury share vanished": (
            "INSERT INTO campaign_budget VALUES (710364, 3204651, 0)",
            "INSERT INTO settlement_rewards VALUES (710364, '0xuser', 2563716)"),
        # A linha escrita quando declarar reserva ainda nao movia dinheiro. O
        # painel mostrava 1.000 caucionados contra uma tesouraria vazia, e um
        # saque teria pago com $CLAIM que nunca existiu.
        "escrow not held": (
            "INSERT INTO faucet_reserves VALUES ('0xfaucet', 1000.0)",),
        # Check A. The first is what the production export holds: demo_ credits
        # in user_claims that no block ever saw, three of them paying 18.28.
        "claim without its CLAIM row": (
            "INSERT INTO user_claims VALUES ('0xcc', 6.264, 'demo_0fyj90e')",),
        "CLAIM row outside the balance": (
            "INSERT INTO transactions VALUES ('0x9', '0x0000000000000000000000000000000000000000', '0xcc', 5.0, 'CLAIM')",),
        "MINING_FEE or UPTIME outside the balance": (
            "INSERT INTO transactions VALUES ('0xf', '0x0000000000000000000000000000000000000000', '0xbb', 1.398, 'MINING_FEE')",),
        # The uptime reward: mining_rewards with no transaction behind it.
        "mining reward without a transaction": (
            "INSERT INTO mining_rewards VALUES ('0xbb', 339.0, NULL)",),
        "STAKE_YIELD outside the balance": (
            "INSERT INTO transactions VALUES ('0xy', '0x0000000000000000000000000000000000000000', '0xbb', 2.5, 'STAKE_YIELD')",),
        # Staking yield written only to staking_rewards, as before STAKE_YIELD.
        "staking reward without a transaction": (
            "INSERT INTO staking_rewards VALUES ('0xbb', 2.5, NULL)",),
    }
    for expected, rows in cases.items():
        found = [f.check for f in reconcile(_books(rows))]
        assert expected in found, f"{expected!r} went unnoticed; got {found}"

    # Every offender, not the first. The live database held nine campaigns with
    # no treasury share and this reported one, which is how eight of them stayed
    # invisible through a check that was passing judgement on all of them.
    two = (
        "INSERT INTO campaign_budget VALUES (710364, 3204651, 0)",
        "INSERT INTO settlement_rewards VALUES (710364, '0xuser', 2563716)",
        "INSERT INTO campaign_budget VALUES (789356, 49999276, 0)",
        "INSERT INTO settlement_rewards VALUES (789356, '0xuser', 39999420)",
    )
    both = reconcile(_books(two))
    assert len(both) == 2, f"expected both campaigns, got {[str(f) for f in both]}"
    assert "710364" in str(both[0]) and "789356" in str(both[1])
    # The detail carries what is missing, so the repair does not have to be
    # worked out again by hand.
    assert "640,935 unaccounted" in str(both[0]), str(both[0])

    # Uma caucao de verdade fecha: o valor saiu da carteira numa transferencia,
    # e a coluna so repete o que a transferencia diz.
    com_lastro = (
        "INSERT INTO user_claims VALUES ('0xfaucet', 1000.0, '0x2')",
        "INSERT INTO transactions VALUES ('0x2', '0x0000000000000000000000000000000000000000', '0xfaucet', 1000.0, 'CLAIM')",
        "INSERT INTO faucet_reserves VALUES ('0xfaucet', 1000.0)",
        "INSERT INTO transactions VALUES ('0xlock', '0xfaucet', "
        "'0xfaucetchaintreasury00000000000000000000', 1000.0, 'RESERVE_LOCK')",
    )
    assert reconcile(_books(com_lastro)) == [], "uma caucao real foi acusada"

    # E a caucao gasta num saque tambem fecha: a tesouraria pagou 400, a coluna
    # desceu para 600, e as duas metades continuam batendo.
    gasta = (
        "INSERT INTO user_claims VALUES ('0xfaucet', 1000.0, '0x2')",
        "INSERT INTO transactions VALUES ('0x2', '0x0000000000000000000000000000000000000000', '0xfaucet', 1000.0, 'CLAIM')",
        "INSERT INTO faucet_reserves VALUES ('0xfaucet', 600.0)",
        "INSERT INTO transactions VALUES ('0xlock', '0xfaucet', "
        "'0xfaucetchaintreasury00000000000000000000', 1000.0, 'RESERVE_LOCK')",
        "INSERT INTO transactions VALUES ('0xpay', "
        "'0xfaucetchaintreasury00000000000000000000', '0xuser', 400.0, NULL)",
        "INSERT INTO faucet_settlements VALUES ('0xpay')",
    )
    assert reconcile(_books(gasta)) == [], (
        "um saque pago da caucao foi lido como caucao sumindo")

    # A claim edited in user_claims after sealing no longer matches its row:
    # both halves are reported, so the edit cannot hide on either side.
    edited = reconcile(_books(("UPDATE user_claims SET amount = 1100.0 WHERE tx_hash = '0x1'",)))
    assert {f.check for f in edited} >= {"claim without its CLAIM row", "CLAIM row outside the balance"}, (
        [str(f) for f in edited])

    # A sealer fee with its mining_rewards row closes, and float noise in the
    # stored amount (1.3980000000000001) is not a difference.
    fee = ("INSERT INTO transactions VALUES ('0xf', '0x0000000000000000000000000000000000000000', '0xbb', 1.3980000000000001, 'MINING_FEE')",
           "INSERT INTO mining_rewards VALUES ('0xbb', 1.398, NULL)")
    assert reconcile(_books(fee)) == [], "a paired sealer fee was flagged"

    # With tx_hash the pair is the hash, not a lookalike. A reward that names
    # its fee closes; one that names a fee saying another amount, or a fee that
    # does not exist, is reported even while a fee of the same size sits there
    # unclaimed -- the case wallet-and-units pairing let through.
    fee_row = "INSERT INTO transactions VALUES ('0xf', '0x0000000000000000000000000000000000000000', '0xbb', 1.398, 'MINING_FEE')"
    assert reconcile(_books((fee_row, "INSERT INTO mining_rewards VALUES ('0xbb', 1.398, '0xf')"))) == []
    for wrong in ("INSERT INTO mining_rewards VALUES ('0xbb', 5.0, '0xf')",
                  "INSERT INTO mining_rewards VALUES ('0xbb', 1.398, '0xg')"):
        found = {f.check for f in reconcile(_books((fee_row, wrong)))}
        assert found == {"MINING_FEE or UPTIME outside the balance", "mining reward without a transaction"}, (wrong, found)

    # An uptime reward with its UPTIME row closes, like a sealer fee.
    uptime = ("INSERT INTO transactions VALUES ('0xu', '0x0000000000000000000000000000000000000000', '0xbb', 339.0, 'UPTIME')",
              "INSERT INTO mining_rewards VALUES ('0xbb', 339.0, '0xu')")
    assert reconcile(_books(uptime)) == [], "a paired uptime reward was flagged"

    # Staking yield with its STAKE_YIELD row closes. A yield row and an uptime
    # reward of the same size are different things and do not pair.
    stake_yield = "INSERT INTO transactions VALUES ('0xy', '0x0000000000000000000000000000000000000000', '0xbb', 2.5, 'STAKE_YIELD')"
    assert reconcile(_books((stake_yield, "INSERT INTO staking_rewards VALUES ('0xbb', 2.5, '0xy')"))) == []
    crossed = {f.check for f in reconcile(_books((stake_yield, "INSERT INTO mining_rewards VALUES ('0xbb', 2.5, NULL)")))}
    assert crossed == {"STAKE_YIELD outside the balance", "mining reward without a transaction"}, crossed

    # The v2 leaf carries kind and units, so float noise does not move it and a
    # changed amount does.
    z = "0x" + "0" * 40
    assert leaf_v2("CLAIM", "0x1", z, "0xaa", 5.5920000000000005) == f"CLAIM|0x1|{z}|0xaa|559200000"
    assert leaf_v2(None, "0x2", "0xaa", "0xbb", 2.0) == "|0x2|0xaa|0xbb|200000000"
    # The checkpoint freezes claims before the switch and old rewards (no
    # tx_hash); what came later is pinned by its own leaf, not by this.
    frozen_leaves = checkpoint_leaves(
        [("0x1", "0xaa", 1000.0, 5), ("demo_x", "0xcc", 6.264, None), ("0x3", "0xaa", 1.0, 9)],
        [(1, "0xbb", 339.0, None), (2, "0xbb", 1.398, "0xf")],
        [(1, "0xdd", 2.5, None)], 9)
    assert frozen_leaves == ["USER_CLAIM|0x1|0xaa|100000000000", "USER_CLAIM|demo_x|0xcc|626400000",
                             "MINING_REWARD|1|0xbb|33900000000", "STAKING_REWARD|1|0xdd|250000000"], frozen_leaves
    # frozen drops the old uptime row, not a reward pointing at no row, and
    # not a claim with no CLAIM row.
    found = {f.check for f in tables_match_leaves(
        [("demo_x", "0xcc", 6.264)], [], [], [("0xbb", 339.0, None)], frozen=True)}
    assert found == {"claim without its CLAIM row"}, found
    found = {f.check for f in tables_match_leaves([], [], [], [("0xbb", 1.0, "0xnone")], frozen=True)}
    assert found == {"mining reward without a transaction"}, found
    # Against the database: the old uptime row stops counting once the block at
    # LEAF_V2_FROM_HEIGHT is sealed, and not before.
    old_uptime = ("INSERT INTO mining_rewards VALUES ('0xbb', 339.0, NULL)",
                  "CREATE TABLE blocks (height INTEGER, merkle_root TEXT)")
    os.environ["LEAF_V2_FROM_HEIGHT"] = "7"
    try:
        assert {f.check for f in reconcile(_books(old_uptime))} == {"mining reward without a transaction"}
        assert reconcile(_books(old_uptime + ("INSERT INTO blocks VALUES (7, '0xroot')",))) == []
    finally:
        del os.environ["LEAF_V2_FROM_HEIGHT"]

    # A voided position is recorded on purpose and is not a claim on anything.
    voided = ("INSERT INTO staking_positions VALUES (4, 'ghost@x.io', 777777777, 1)",)
    assert reconcile(_books(voided)) == [], "a voided position still counted"

    # And the treasury check does not assume the ratio: any share satisfies it,
    # so changing 80/20 does not make this lie.
    paid = ("INSERT INTO campaign_budget VALUES (1, 1000, 0)",
            "INSERT INTO settlement_rewards VALUES (1, '0xfaucetchaintreasury00', 1)")
    assert reconcile(_books(paid)) == [], "a treasury that was paid was flagged"

    print(f"reconcile.py OK — {len(CHECKS)} invariants, each shown catching its case")


def main() -> None:
    ap = argparse.ArgumentParser(description="Check that the FaucetChain books close")
    ap.add_argument("--db", default=os.getenv("FAUCETCHAIN_DB", "blockchain.db"))
    ap.add_argument("--self-check", action="store_true",
                    help="prove each invariant catches its case, without a database")
    args = ap.parse_args()

    if args.self_check:
        _self_check()
        return

    if not os.path.exists(args.db):
        raise SystemExit(f"No database at {args.db}")

    conn = sqlite3.connect(args.db)
    findings = reconcile(conn)
    c = conn.cursor()
    minted = total_minted(c)
    conn.close()

    print(f"{minted:,.2f} $CLAIM minted of {MAX_SUPPLY:,.0f}\n")
    for finding in findings:
        print(f"  BROKEN  {finding}")
    if not findings:
        print(f"  {len(CHECKS)}/{len(CHECKS)} invariants hold. The books close.")
    sys.exit(1 if findings else 0)

    # Solvencia nao se soma entre ativos. Um excedente grande de $CLAIM ao lado
    # de um deficit num token de campanha era publicado como "solvente".
    rows, verdict = asset_solvency([
        {"asset": "CLAIM", "reserve": 1_000_000.0, "obligations": 10.0},
        {"asset": "So1ana...mint", "reserve": 1.0, "obligations": 500.0},
    ])
    assert verdict is False, "a shortfall in one asset was covered by another"
    assert rows[0]["solvent"] is True and rows[1]["solvent"] is False
    assert rows[1]["shortfall"] == 499.0

    # Nao conseguir ler uma reserva nao e o mesmo que ela ser zero, e nao pode
    # virar "solvente" nem "insolvente".
    rows, verdict = asset_solvency([
        {"asset": "CLAIM", "reserve": 10.0, "obligations": 1.0},
        {"asset": "unreadable", "reserve": None, "obligations": 5.0},
    ])
    assert verdict is None, f"unknown resolved to {verdict}"
    assert rows[1]["solvent"] is None and rows[1]["shortfall"] is None

    # Um deficit conhecido decide, mesmo com outro ativo ilegivel ao lado.
    _, verdict = asset_solvency([
        {"asset": "a", "reserve": 0.0, "obligations": 5.0},
        {"asset": "b", "reserve": None, "obligations": 5.0},
    ])
    assert verdict is False

    assert asset_solvency([]) == ([], True)


if __name__ == "__main__":
    main()
