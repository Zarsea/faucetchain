"""Proves the browser and the server build the same signed sentences.

A wallet signs bytes. If `utils/actionMessage.ts` and `settlement.py` disagree
about a single space, the signature verifies against a different sentence and
the server answers "invalid signature" — which sends you looking at keys and
encodings instead of at a typo. Nothing else in the test suite can catch that,
because each side is self-consistent.

The address a Solana wallet signs in as is derived on both sides too, and a
disagreement there is the same failure wearing a different hat: the browser
signs for one account, the server checks another.

So this runs the real TypeScript, transpiled by the esbuild that already ships
with the frontend, against the real Python, and compares byte for byte.

    python scripts/check_messages.py
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import settlement  # noqa: E402

TS = os.path.join(ROOT, "utils", "actionMessage.ts")
TS_WALLET = os.path.join(ROOT, "utils", "solanaWallet.ts")
ESBUILD = os.path.join(ROOT, "node_modules", ".bin", "esbuild.cmd" if os.name == "nt" else "esbuild")

def _derived_account(wallet: str) -> str:
    """Imported lazily: api_server pulls in the whole server, and this script is
    run from a shell where that should not be a prerequisite for checking a
    string format."""
    import api_server

    return api_server.address_from_solana_wallet(wallet)


# One fixed input per sentence. The values are arbitrary but frozen, so a
# failure points at the format rather than at whatever the caller passed.
TS_FIXED = 1789618329
USER = "0x7dda72ad9ad56ce3d031ee6a62b5b94dd40c6ef3"
WALLET = "75vW4HnhtMVcLuHLh3Tm8S1BuFvLVBoLqYoRxQT3SDnE"
FAUCET = "0x1b021998f6297936986bcc34f6fdc1cd5c82af06"
FAUCETPAY = "1BoatSLRHtKNngkdXEeobR76b53LETtpyT"  # a FaucetPay payout address
BOUNTY = 42    # a bounty id: a number on both sides
POSITION = 42  # a UTXO id: a number in the browser, an int on the server

CASES = {
    "claim": (settlement.claim_message(USER, "7777", TS_FIXED), f"claimMessage({USER!r}, {TS_FIXED})"),
    "withdraw": (
        settlement.withdraw_message(USER, FAUCET, "7777", TS_FIXED),
        f"withdrawMessage({USER!r}, {FAUCET!r}, {TS_FIXED})",
    ),
    "deposit": (
        settlement.deposit_message(USER, FAUCET, 12.5, "7777", TS_FIXED),
        f"depositMessage({USER!r}, {FAUCET!r}, 12.5, {TS_FIXED})",
    ),
    "apiKeyReveal": (
        settlement.api_key_reveal_message(FAUCET, "7777", TS_FIXED),
        f"apiKeyRevealMessage({FAUCET!r}, {TS_FIXED})",
    ),
    "faucetRegister": (
        settlement.faucet_register_message(FAUCET, "7777", TS_FIXED),
        f"faucetRegisterMessage({FAUCET!r}, {TS_FIXED})",
    ),
    "faucetSite": (
        settlement.faucet_site_message(FAUCET, "https://faucethunter.net", "7777", TS_FIXED),
        f"faucetSiteMessage({FAUCET!r}, 'https://faucethunter.net', {TS_FIXED})",
    ),
    "faucetSiteNone": (
        settlement.faucet_site_message(FAUCET, None, "7777", TS_FIXED),
        f"faucetSiteMessage({FAUCET!r}, null, {TS_FIXED})",
    ),
    "apiKeyRotate": (
        settlement.api_key_rotate_message(FAUCET, "7777", TS_FIXED),
        f"apiKeyRotateMessage({FAUCET!r}, {TS_FIXED})",
    ),
    "reserveDeclare": (
        settlement.reserve_declare_message(FAUCET, 2500.0, "7777", TS_FIXED),
        f"reserveDeclareMessage({FAUCET!r}, 2500.0, {TS_FIXED})",
    ),
    "faucetpayLink": (
        settlement.faucetpay_link_message(FAUCET, FAUCETPAY, "7777", TS_FIXED),
        f"faucetpayLinkMessage({FAUCET!r}, {FAUCETPAY!r}, {TS_FIXED})",
    ),
    "booster": (
        settlement.booster_message(USER, "TURBO", 25.0, "7777", TS_FIXED),
        f"boosterMessage({USER!r}, 'TURBO', 25.0, {TS_FIXED})",
    ),
    "bountyClaim": (
        settlement.bounty_claim_message(USER, BOUNTY, "7777", TS_FIXED),
        f"bountyClaimMessage({USER!r}, {BOUNTY}, {TS_FIXED})",
    ),
    "bountyApprove": (
        settlement.bounty_approve_message(USER, BOUNTY, "7777", TS_FIXED),
        f"bountyApproveMessage({USER!r}, {BOUNTY}, {TS_FIXED})",
    ),
    "bountyCreate": (
        settlement.bounty_create_message(USER, "Fix the drip", 100.0, "7777", TS_FIXED),
        f"bountyCreateMessage({USER!r}, 'Fix the drip', 100.0, {TS_FIXED})",
    ),
    "bountyCancel": (
        settlement.bounty_cancel_message(USER, BOUNTY, "7777", TS_FIXED),
        f"bountyCancelMessage({USER!r}, {BOUNTY}, {TS_FIXED})",
    ),
    "minigame": (
        settlement.minigame_message(USER, 12, "7777", TS_FIXED),
        f"minigameMessage({USER!r}, 12, {TS_FIXED})",
    ),
    "faucetCampaign": (
        settlement.faucet_campaign_message(FAUCET, 42, WALLET, "7777", TS_FIXED),
        f"faucetCampaignMessage({FAUCET!r}, 42, {WALLET!r}, {TS_FIXED})",
    ),
    "faucetBudget": (
        settlement.faucet_budget_message(FAUCET, 42, 5000000, "7777", TS_FIXED),
        f"faucetBudgetMessage({FAUCET!r}, 42, 5000000, {TS_FIXED})",
    ),
    "stake": (
        settlement.stake_message(USER, 1.5, "GOLD", "7777", TS_FIXED),
        f"stakeMessage({USER!r}, 1.5, 'GOLD', {TS_FIXED})",
    ),
    "unstake": (
        settlement.unstake_message(USER, POSITION, "7777", TS_FIXED),
        f"unstakeMessage({USER!r}, {POSITION}, {TS_FIXED})",
    ),
    "link": (
        settlement.link_message(USER, WALLET, "7777", TS_FIXED),
        f"linkMessage({USER!r}, {WALLET!r}, {TS_FIXED})",
    ),
    "wallet_proof": (
        settlement.wallet_proof_message(USER, WALLET, "7777", TS_FIXED),
        f"walletProofMessage({USER!r}, {WALLET!r}, {TS_FIXED})",
    ),
    # Not a sentence: the account a wallet signs in as. Same failure mode.
    "derived_account": (
        _derived_account(WALLET),
        f"accountFromWallet({WALLET!r})",
    ),
}


def run_typescript() -> dict:
    if not os.path.exists(ESBUILD):
        raise SystemExit("esbuild is missing — run npm install first")

    with tempfile.TemporaryDirectory() as tmp:
        bundle = os.path.join(tmp, "messages.mjs")
        entry = os.path.join(tmp, "entry.ts")
        # One entry point re-exporting both, so a single bundle carries the
        # sentences and the address derivation.
        with open(entry, "w", encoding="utf-8") as fh:
            for source in (TS, TS_WALLET):
                fh.write(f"export * from {json.dumps(Path(source).as_posix())};\n")
        subprocess.run(
            [ESBUILD, entry, "--bundle", "--format=esm", f"--outfile={bundle}"],
            check=True,
            capture_output=True,
        )
        calls = ",\n".join(f"  {name!r}: {expr}" for name, (_, expr) in CASES.items())
        driver = os.path.join(tmp, "driver.mjs")
        with open(driver, "w", encoding="utf-8") as fh:
            fh.write(
                # node needs a file:// URL, not a bare Windows path
                f"import * as m from {json.dumps(Path(bundle).as_uri())};\n"
                f"const {{ {', '.join(sorted({e.split('(')[0] for _, e in CASES.values()}))} }} = m;\n"
                "process.stdout.write(JSON.stringify({\n" + calls + "\n}));\n"
            )
        out = subprocess.run(
            ["node", driver], capture_output=True, text=True, encoding="utf-8"
        )
        if out.returncode != 0:
            raise SystemExit("node failed:\n" + (out.stderr or "").strip())
        return json.loads(out.stdout)


def main() -> None:
    from_ts = run_typescript()
    failures = 0
    for name, (expected, _) in CASES.items():
        actual = from_ts[name]
        if actual == expected:
            print(f"OK    {name}")
        else:
            failures += 1
            print(f"FAIL  {name}")
            print("      python:", repr(expected))
            print("      typescript:", repr(actual))
    print(f"\n{len(CASES) - failures}/{len(CASES)} sentences identical on both sides")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
