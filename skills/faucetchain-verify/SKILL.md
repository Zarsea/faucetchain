---
name: faucetchain-verify
description: |
  Check FaucetChain from the outside before trusting it: whether a faucet covers
  what it owes, whether a campaign's vault on Solana backs what it promised, and
  whether a reward batch pays the people the server says it pays, rebuilt from
  Solana rather than taken from the API. Use before sending users to a faucet,
  funding or joining a campaign, reporting on a payout, or auditing a number
  FaucetChain publishes.
license: MIT
metadata:
  version: "1.0.0"
  base_url: "https://www.faucetchain.com.br"
  network: "public testnet, settles on Solana devnet"
  program_id: "64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm"
---

# Verifying FaucetChain

FaucetChain is a sequencer that settles on Solana. The sequencer keeps the
ledger; Solana holds the money and the roots that say who may take it. Weigh what
you read in that order:

1. **An account or transaction on Solana.** Proof.
2. **A number the API says it read from Solana** (`verifiedOnChain: true`). Good,
   but you are trusting the API's read; repeat it on Solana if it matters.
3. **A number only the sequencer holds.** A statement, not a proof. This
   includes every $CLAIM balance: $CLAIM does not exist on Solana.

Every route below is a public `GET`, no key. Base URL `https://www.faucetchain.com.br`.

## Does this faucet cover what it owes?

`GET /api/faucethub/proof-of-reserve` → `faucets[]`:
`name`, `wallet`, `reserve`, `obligations`, `coverageRatio`, `solvent`.

Faucet escrow is held in $CLAIM in the sequencer's ledger, so this is tier 3:
the sequencer's own account of itself. Use it to compare faucets with each other
and to spot one that owes more than it holds, not as proof of funds.

## Does a campaign's vault back its promises?

Same route, `assets[]`, one row per campaign mint:
`asset` (the mint), `verifiedOnChain`, `reserve`, `obligations`, `solvent`, `shortfall`.

When `verifiedOnChain` is true, `reserve` is the vault balance read from Solana
and `obligations` is what the published roots promised minus what was already
withdrawn, both in the mint's base units.

**`null` is not `true` and not zero.** `solvent: null` means the server could not
tell (the Solana read failed, or there was nothing to price). `allSolvent` is
`null` as soon as any asset is unknown. Never read `null` as solvent.

For one campaign, `GET /api/solana/ledger/{campaign_id}` gives its batches,
payouts and the `on_chain` state of its roots. `on_chain: null` means that read
failed this time, not that nothing is on chain.

**Older campaigns may list a mint that is not a token.** New registrations are
checked on Solana, but `GET /api/solana/campaigns` still carries campaigns
registered before that check, and some of their "mints" are not tokens at all. Before trusting a campaign, look its `mint`
up on Solana and confirm it is a token mint.

## Does a batch pay who the server says?

```bash
pip install pycryptodome     # keccak-256; the script needs nothing else
python verify.py batch 29
```

The script asks the API one thing, the transaction that published the batch,
and reads everything else from Solana: the root inside the `publish_root`
instruction, the leaves written in memos next to it, and the root those leaves
rebuild to. Then it compares the API's leaf list with the chain's.

| Exit | Meaning |
|---|---|
| `0` | Verified: the leaves rebuild the root the program stored |
| `1` | A check failed, or the batch was never published |
| `2` | Inconclusive: the cluster no longer returns the transaction (devnet prunes history). Retry with an archive RPC via `--rpc` |

Batches published before the leaves went on-chain have no memo. For those the
script checks the API's leaves against the on-chain root instead. That is still
a real check: no other leaf list hashes to the same root.

Some batches in `GET /api/solana/batches` have `published_signature: null`. They
were never published and nobody can withdraw from them. Count only published
ones when you report how much was settled.

### The tree, if you rebuild it yourself

- leaf = `keccak256(recipient pubkey 32 bytes | amount u64 LE | leaf_index u32 LE)`
- parent = `keccak256(left | right)`; a level with an odd count repeats its last node
- leaves are ordered by recipient address, and `leaf_index` is that position
- memo text: `faucetchain/leaves/v1 <campaign_id> <root_index> <base64 of 44-byte leaves>`,
  eight leaves per memo, on the Memo program `MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr`
- amounts are the mint's base units

## Other reads

| Route | What it answers |
|---|---|
| `/api/solana/batches` | Every batch: root, total, leaf count, publishing transaction |
| `/api/solana/batch/{id}/leaves` | Every leaf of a batch, enough to build any proof yourself |
| `/api/solana/proof/{address}` | A user's proofs, one per batch. `address` is the FaucetChain `0x` account; `404` if it has no linked Solana wallet |
| `/api/solana/relayer` | Whether withdrawals can be paid for: `alert` (`ok`, `low`, `critical`) and `new_recipients_affordable` |
| `/api/blocks/{height}/merkle-proof` | That a sequencer block is inside its epoch's root. This is the sequencer's chain, not Solana |

`/leaves` and `/proof` each allow 120 requests per hour per IP. A `429` clears on its own;
wait instead of retrying in a loop.

## Reporting what you found

Say which tier each number came from. "The vault holds X (read on Solana)" and
"the faucet declares X (FaucetChain ledger)" are different claims; a report that
merges them overstates what was verified.
