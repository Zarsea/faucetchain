# Architecture

The document of record for how FaucetChain is put together. It is updated
whenever the infrastructure changes — the log at the bottom says when and why.

## Two layers, one root between them

FaucetChain used to be a single appchain that both distributed rewards and
promised to pay them. The promise was the weak half: a user could earn a balance
for weeks and find out at withdrawal that the operator never held the money.

The Solana integration splits those jobs.

| | The appchain (`api_server.py`) | The Solana program (`faucetchain/`) |
| --- | --- | --- |
| Runs | one sequencer, FastAPI + SQLite, chain id 7777 | Solana, program `64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm` |
| Handles | thousands of tiny claims an hour, proof of claim, hourly quota, IP caps, Sybil detection | custody of the partner's budget and every payout |
| Cost per action | none | a transaction, paid by a relayer |
| Can be wrong about | who earned what | nothing that moves money it was not shown a proof for |

The only thing that crosses between them is a 32-byte Merkle root. Partner funds
never traverse a bridge: they enter the campaign vault and leave it to users.
There is no wrapped asset, no custodian in the middle, and no message that, if
forged, mints anything.

## The payout, step by step

1. **`create_campaign(campaign_id, operator)`** — a partner opens a campaign.
   The campaign PDA records the sponsor, the operator allowed to publish roots,
   the mint, and the running totals. A vault token account is created with the
   campaign PDA as its authority.

   **A campaign's name is not on the chain, deliberately.** The PDA is derived
   from `[CAMPAIGN_SEED, sponsor, campaign_id]`, so on chain a campaign is a
   number under a sponsor — which is what the program needs to pay and nothing
   more. The display name lives in `settlement_campaigns.name` here, because a
   name is a label and not a guarantee: putting it in the `Campaign` account
   would mean a program upgrade and an account migration every time a partner
   renamed something.

   The sponsor in the seeds is load-bearing and should not be removed: it is
   what lets two partners both pick campaign 42 without colliding. Without it
   campaign ids would have to be globally unique, which needs a registry
   somebody has to run.

   **The token program is pinned to classic SPL here, and that is enforced, not
   advised.** `#[account(address = anchor_spl::token::ID)]` on `token_program`
   rejects a Token-2022 mint at campaign creation, before any value reaches the
   vault. `TokenInterface` would accept Token-2022, and such a mint may carry a
   `TransferFee`: the vault would be debited what the leaf says while the
   recipient receives less. A root that pays 98 where it published 100 is not a
   rounding problem, it is the guarantee failing quietly. The vault is created
   under this program and never changes program afterwards, so pinning it once
   at creation is enough — a Token-2022 mint can never reach `claim_reward`.

   What this admits and refuses, verified on chain rather than from memory on
   2026-10-24: USDC is classic SPL on both devnet
   (`4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU`, six decimals) and mainnet,
   so a stablecoin campaign needs no change to this program. PYUSD is
   Token-2022 and is refused.

   There is no mint allowlist above that: campaign registration validates the
   mint as an address, and the token program constraint does the rest.

   One label, composed in one place — `campaign_label()` in api_server.py:
   the campaign's own name, else the token's name, else its symbol, else
   `#652608`. The last rung carries no word on purpose, so a trilingual
   interface needs no translation for it, and the chain of fallbacks cannot
   drift between screens.
2. **`fund_campaign(amount)`** — the partner moves tokens into the vault. Only
   the sponsor's own token account is debited.
3. Users earn on the appchain. Rewards owed in a campaign are rows in
   `settlement_rewards`, credited through `POST /api/solana/reward` by the
   operator.
4. A user links the Solana wallet that will receive the payout
   (`POST /api/solana/link`). This takes **two** signatures over two different
   sentences: the FaucetChain key signs `Link Solana` under the same EIP-191
   scheme every other action uses, saying which wallet was chosen, and the
   Solana wallet signs a second, different sentence with ed25519, saying who
   holds its key. Neither signature can stand in for the other, and the
   wallet proof carries its own timestamp — a custodial account signs no EIP-191
   message at all and would otherwise arrive with none.

   That second sentence is written to be read, not parsed, because the wallet
   shows it verbatim to whoever is approving it:

   ```
   FaucetChain: prove you control this wallet

   Signing links your FaucetChain account to this Solana wallet so rewards can
   be paid to it. It costs nothing and authorises no transaction.

   Account: 0x...
   Wallet: ...
   Chain: 7777
   Issued: 2026-09-17T04:12:09Z
   ```

   Both sentences come from the shared builders described below.
5. **`POST /api/solana/batch`** closes a batch: every unbatched reward from a
   user with a linked wallet goes into one Merkle tree, summed per wallet. The
   wallet each reward was built for is written onto the row, so the batch is
   frozen against later relinking. Whatever the treasury is owed on that
   campaign joins as one more leaf — one per batch, not one per click — so it
   travels under the same root, the same proof and the same reserve check as any
   user's reward.

   **A campaign can set a floor.** `settlement_campaigns.min_withdraw` keeps a
   recipient out of the batch until their total reaches it; their rows stay
   unbatched and accrue into the next one. Delivering to someone new costs rent
   once per person per token — 754,475 lamports on 28 December 2026, falling as
   Solana cuts rent (SIMD-0437) and read from the network — so under some
   figure the delivery costs more than it delivers. Only the sponsor knows what
   their token is worth, so only the sponsor sets the number.

   **Closing a batch used to be a door with no handle.** A reward took a
   `batch_id`, the next close only looked at `batch_id IS NULL`, and no path
   ever cleared that field, so a batch closed and never published froze its
   value for good. Measured on 2026-10-23: fifteen batches had been in that
   state for thirty-five days, holding 78% of everything this network had ever
   batched. The bridge was crediting correctly on one side and not delivering on
   the other.

   `POST /api/solana/batch/{batch_id}/reopen` releases them, and it is safe
   precisely
   because nothing on chain points at the batch. It refuses on four counts: a
   published signature; a root account that exists on chain even with no
   signature recorded here, because the chain is the authority and not our
   database; a batch that is not the campaign's last, because `root_index`
   comes from `COUNT(*)` and deleting from the middle would make the next close
   reuse an index that already has a published root; and a chain it could not
   read at all. Silence from the chain is not absence, and it is absence that
   authorises the delete.

   Reopening is an operator decision, never automatic. Nine tests cover it, and
   six of them are the refusals.

   **What `reopen` does not fix, and was wrongly said to fix here:** the fifteen
   batches that prompted it all belong to campaigns that never existed on chain,
   so returning their rewards to `batch_id = NULL` leads to a root that cannot
   be published. Those rewards are unpayable rather than frozen, for a reason
   that sits upstream of this step entirely. Known gaps carries it.
6. **`publish_root(index, root, total_amount, leaf_count)`** — the operator
   publishes the root. The program refuses it unless
   `vault.amount >= committed - paid + total_amount`. Proof of reserve is
   enforced here, not reported by the server. A second refusal covers pace:
   the reserve check proves the vault can pay but says nothing about how fast,
   so one root could promise everything the vault holds and still pass. If the
   sponsor set a period ceiling, `total_amount` must fit inside what that
   period has left.
7. **`claim_reward(leaf_index, amount, proof)`** — the user withdraws. The
   leaf's bit is set in the root's bitmap, so a replay fails on a bit that is
   already set. `payer` is a separate signer from `recipient`, so a relayer
   covers the fee for a user holding no SOL.
   **A withdrawal gets its date from the chain, not from us.** `varrer_saques()`
   reads the published roots every `COLLECTION_SCAN_SECONDS` (300 by default)
   and records newly-set bits in `settlement_collections`. The column is called
   `first_seen_at` rather than `collected_at` because it is honest about what it
   knows: when this server noticed, not when Solana executed. The first pass
   after deployment writes many rows carrying the same timestamp, which looks
   wrong and is not.
   **`claim_reward_compressed`** takes the same arguments and delivers a
   compressed balance (ZK Compression) instead of opening a token account.
   Both share one check and one bitmap, so a leaf paid one way cannot be paid
   again the other way. On devnet, on 29 December 2026, a new wallet's
   withdrawal cost the relayer 15,003 lamports before any priority fee
   (`3eWLpPgzGgge62CtcoPdXNiJwo6XQoKo2TDzzQFur16s9uUW7HqdfvsF2ysaMouppefQveeycJPosLQEgSuVkR9Y`),
   where the plain one, in the same batch, cost 764,475
   (`2YWxQCnZjzN7fzN8nkAqctsKPg8z5DXAE41rWXcMCAiQumMeoHAB89SUtkTg3pNfipNJersrBnqJuZMeWMV9S5mR`). For a wallet that already holds a token account
   the plain one is cheaper (10,000). It needs the mint's compression pool to
   exist, and a proof longer than 12 does not fit an ordinary transaction. The
   campaign signs a call into a program Light can upgrade, so the withdrawal is
   undone unless the vault fell by exactly the amount.
   The program on devnet has it since 29 December 2026. It is offered
   behind `COMPRESSED_CLAIMS_ENABLED`, off by default, and picked by the person
   withdrawing, because converting it later is paid by them: `relay/prepare` uses it
   only if the request says `compressed: true`, the wallet has no token account, the mint's pool exists
   (`scripts/open_compression_pool.py`) and the proof fits. Any doubt falls back
   to the plain withdrawal. `relay/submit` checks whichever one was signed.
   On devnet, on 29 December 2026, Phantom did not list a compressed balance, so
   the switch also requires `COMPRESSION_RPC_URL`, an RPC with an indexer.
   `GET /api/solana/compressed/{wallet}` shows what a wallet holds that way, of
   campaign tokens only, and `POST /api/solana/compressed/prepare` builds the
   conversion into an ordinary token. The owner signs, sends and pays it, and the
   destination is always their own account. Converting four balances at once
   cost 764,475 lamports, 754,475 of them the deposit of the new account
   (`5wqRByVxnfM5uL6QJdMQKmwBTqEoSF4uNQTWaA2nAatTnhW1CQ4YxgFjgiN4Zb7bGZxpZ7Nrg6EBQ6AR3KUpL1y9`),
   and 10,000 when the account was already open. So compression saves money for a
   balance left to accumulate, not for one converted after every withdrawal.
8. **`withdraw_surplus(amount)`** — the partner takes back what the vault holds
   above `committed - paid`. A reward inside a published root was never part of
   the surplus. **`close_campaign()`** stops new roots without touching the
   vault.

## What a wallet asks you to sign

Fifteen actions need a signature: claim, withdraw, stake, unstake, linking a
Solana wallet, showing a faucet's API key, rotating one, declaring a faucet's
reserve, naming a FaucetPay account, buying a booster, posting a bounty,
cancelling one, taking one on, approving one, and claiming a minigame bonus. Two
more sentences are signed by the Solana wallet itself -- the wallet proof and
the derived account. All seventeen share one shape, because a wallet displays
the message verbatim and the person approving it deserves to know what they are
agreeing to:

```
FaucetChain: <what this does>

<one plain sentence on what signing does, and what it does not do>

<Label>: <value>          one per fact
Chain: 7777
Issued: 2026-09-17T04:12:09Z
```

Each action used to build its own pipe-separated line at the call site, which
read as jargon in the wallet and gave five separate chances for the browser and
the server to disagree about a byte.

That disagreement is the danger worth designing against: the signature then
verifies against a different sentence, and the server answers *invalid
signature*, which sends you hunting through keys and encodings instead of
looking at a missing space. No ordinary test catches it, because each side is
self-consistent.

So there is one builder per side — `settlement.py` and `utils/actionMessage.ts`
— and two guards. `settlement.py`'s self-check pins the sha256 of the wallet
proof sentence. `scripts/check_messages.py` transpiles the real TypeScript with
the esbuild the frontend already ships, runs it, and compares all seventeen sentences
against the Python ones byte for byte.

That guard earns its keep. The reserve sentence was written with an em dash in
TypeScript against `--` in Python, which is invisible on both screens and is
exactly the byte disagreement described above; `check_messages.py` failed on it
before the code was ever run. Signed sentences are ASCII on both sides for that
reason.

## The relayer

A user who earned fractions of a cent does not hold SOL, and telling them to buy
some before they can collect defeats the point. `claim_reward` therefore takes
the fee payer as a signer separate from the recipient, and the sequencer runs
the service that signs as that payer.

It only ever signs a transaction it built itself:

1. `POST /api/solana/relay/prepare` returns the unsigned withdrawal, with the
   relayer already in the fee payer slot.
2. The user's wallet adds their signature. Nothing else about the transaction
   is theirs to change.
3. `POST /api/solana/relay/submit` rebuilds what it expects — one instruction,
   for this program, this data, these accounts, this fee payer — and compares
   byte for byte before adding its own signature.

Before either step, it reads the reward root and tests that leaf's bit. If it is
set, the reward was collected and the program would reject the transaction —
refusing here means not paying a fee to be told so. The
same answer is what tells the screen a reward reads as collected. When the chain
cannot be reached the withdrawal goes through anyway: the program is the real
guard, so an unreachable RPC costs a wasted fee at worst and must not stop
anyone from collecting.

So the relayer's key cannot be turned into a general-purpose payer: a forged
instruction, a tampered amount, a second instruction smuggled behind the
withdrawal, an unsigned transaction and a batch belonging to someone else are
each refused before anything is sent. Those five refusals are tests, not
claims.

### What the subsidy actually costs

`GET /api/solana/relayer` prices it from what has been spent, not from an
estimate. Measured on 2026-10-24, over four withdrawals to three first-time
recipients:

| | lamports | share |
| --- | ---: | ---: |
| Rent for the recipients' token accounts | 4,465,320 | 92.9% |
| Priority fee | 300,000 | 6.2% |
| Base signature fee | 40,000 | 0.8% |

**Rent is a one-time deposit per person per token, not a cost per withdrawal,**
and that changes the shape of the whole subsidy. The same balance pays for about
2,335 new recipients or roughly 43,750 withdrawals by people who already have an
account: the cost scales with *new users*, not with traffic, and a returning
user costs under 6% of a first-time one. It is also recoverable in principle —
closing a token account returns the rent — and never recovered in practice,
because nobody closes one. On devnet that is irrelevant. On mainnet it is a
deposit the project puts up and does not see again.

Since then Solana has cut rent (SIMD-0437): the same account cost 1,488,440
lamports when this was measured and 754,475 on 28 December 2026. The API reads
the price from the network, once an hour, instead of carrying a constant.

This is the number that decides a campaign's `min_withdraw`, and the two are
easy to set independently and wrongly.

### The alarm, and what it does not do

`conferir_saldo_do_relayer()` runs every `RELAYER_CHECK_SECONDS` and shouts when
the balance crosses `RELAYER_ALERT_LOW` (500 affordable new recipients) or
`RELAYER_ALERT_CRITICAL` (100). It shouts **on the change of state**, keeping
one row per alarm in `alert_state`: the same line repeated every five minutes
teaches whoever reads it to ignore the line that matters.

It exists because the failure does not look like its cause. When the relayer
runs dry, withdrawals stop and the screen shows a transaction error — nothing in
that error says anything about a balance.

**It writes only to `audit_logger`.** No mail, no webhook, no banner. Whoever
needs to know finds out by reading the server log, which means finding out late.
The `webhooks` module already has signing and a retry queue, but it is aimed at
the partner faucet, which is the wrong recipient for an operations alert about
this network's own wallet. Open, and listed under Known gaps.

## The tree

Both sides build the same tree or nothing works:

```
leaf   = keccak256(recipient_pubkey ‖ amount u64 LE ‖ leaf_index u32 LE)
parent = keccak256(left ‖ right)      direction from the index bit
odd level duplicates its last node
```

The combination rule is the one `compute_merkle_root_and_proof` already used in
`api_server.py`; only the leaf is new, because it carries the amount. The Rust
(`programs/faucetchain/src/merkle.rs`) and Python (`settlement.py`)
implementations each pin the same fixed vector in their own tests, so a change
to either rule breaks both test suites rather than breaking withdrawals in
production.

Leaves are ordered by recipient address, not by insertion, so anyone auditing a
batch rebuilds the same tree without knowing the order rows were written in.

## Addresses

Every account the program owns is a PDA, so nothing depends on a key someone
has to keep.

| Account | Seeds | Holds |
| --- | --- | --- |
| Campaign | `"campaign"`, sponsor, campaign_id LE | sponsor, operator, mint, funded, paid, committed, root_count, closed, period ceiling (cap, length, start, spent) |
| Vault | `"vault"`, campaign | the partner's tokens, authority is the campaign |
| RewardRoot | `"root"`, campaign, index LE | root, total_amount, claimed, leaf_count, published_at, one bit per leaf |

## What the operator can and cannot do

The operator key signs `publish_root`. It is the sharpest thing in the system,
so it is worth being exact about its blast radius.

**It can**: publish a root that pays anyone it likes, up to the reserve the
vault covers. A compromised operator key can therefore redirect rewards that
have not been published yet.

**It cannot**: withdraw from the vault, pay more than the vault covers, pay the
same leaf twice, change a root once published, or touch a campaign it is not the
operator of. The sponsor cannot do any of those either, and cannot take back a
token already inside a published root.

Every limit above holds only while the deployed code is the code described here,
and the upgrade authority is what decides that. Whoever holds it can replace the
program, including the checks that guard the vault — it outranks the operator
key by a wide margin. **Decided 2026-09-16: it stays with the team through the
event, so a bug found during judging can be fixed, and the README says plainly
that it will be revoked or moved to a multisig afterwards.** An authority that
is documented can be reasoned about; one that is quietly held cannot.

Nothing about that has to be taken on faith. `GET /api/solana/ledger/{id}`
reads the campaign account, its vault and every published root straight from
Solana and returns what they say — the sequencer only supplies the addresses,
which are derived from public seeds. When the chain cannot be read the endpoint
says so instead of falling back to its own numbers, and the screen says the
figures are a claim rather than proof.

The appchain database is not a trust boundary for money. If it is lost or
tampered with, the roots already on Solana still pay exactly what they promised,
to exactly the wallets they were built for — the proofs can be rebuilt from the
chain and any copy of the reward rows.

## Who is allowed to act without signing

Every action that moves value passes `require_action_signature`, which demands
an EIP-191 signature from the wallet that owns the acting address. One group is
exempt: **custodial accounts**, whose keys this server holds, created by
`/api/auth/register` or `/api/auth/guest`. They are rows in `users` with a real
`0x` address, and the exemption is sound because the server is the signer.

Membership in that group is decided by `is_custodial_address`, and it is a trust
boundary rather than a convenience. It answers True only for an address found in
`users`. Anything that is not a well-formed address answers **False** — not an
account at all. It used to answer True, which meant sending a string in place of
an address skipped every check; the fake "Sign in with Google" button minted
exactly such strings in the browser. A regression test now sends an invented
identity and a well-formed address nobody registered, and expects 401 from both.

## Data on the appchain

| Table | Purpose |
| --- | --- |
| `settlement_campaigns` | campaign_id -> sponsor and mint, plus the display name and the withdrawal floor, so one sequencer can serve several partners |
| `solana_links` | FaucetChain account -> Solana wallet, one row per user |
| `settlement_rewards` | campaign, user, amount, batch_id, the wallet the batch was built for, and `faucet_wallet` |
| `settlement_batches` | campaign, root_index, root, totals, and the signature that published it |
| `settlement_collections` | which leaf was seen collected on chain, and when this server first saw it |

**`faucet_wallet` answers a question the user was already asking.** Which faucet
credited this reward was always in scope inside `_campaign_drip` — the cooldown
table beside it recorded the faucet — and the reward row threw it away. The
result was a dashboard that could say how much a campaign paid and never which
tap it came through. Rows written before the column exists stay `NULL`, and the
screen says "not recorded" rather than guessing.

`solana_links` has `user_address` as its primary key, which is to say **one
settlement wallet per user, globally**. That is the constraint that would have
to change first if this ever settled on more than one chain — see below.

A closed batch is immutable, so the tree rebuilt for a proof request is cached.
Only a tree that matched its published root is ever cached: serving a proof from
a different tree would make a user spend a fee on a transaction the program
rejects.

## Tooling

- `settlement.py` — builds a batch: leaves, root, proofs. No dependencies beyond
  keccak.
- `solana_settlement.py` — every instruction encoder and the RPC plumbing, keyed
  off the IDL the build emits, so a client cannot drift from the compiled
  program.
- `publish_root.py` — the operator's command for step 6.
- `scripts/demo_settlement.py` — the whole flow against a running program;
  nothing mocked.
- `scripts/demo_drip.py` — the half in front of it: a partner budget draining
  through a faucet as people click. Appchain only, so it needs no validator.
- `reconcile.py` — five sentences about the ledger that must be true, checked
  against the same definitions api_server uses. Runs on a live database, and in
  CI as a self-check where each invariant is shown catching the defect it was
  written for. The API suite ends by reconciling the database it just built.
- `scripts/check_messages.py` — transpiles `utils/actionMessage.ts` with esbuild
  and compares all six signed sentences against the Python ones, byte for byte.
- `scripts/build-program.sh` — carries two toolchain quirks: Agave 4 refuses
  SBPF v0, so the build targets Anchor's v3 default, and `cargo-build-sbf`
  breaks when it finds its SBF toolchain already linked.

## Known gaps

These are open on purpose, not oversights:

- **The ledger still carries the address-login era, and nobody has decided what
  to do with it.** This entry used to open by saying thirteen of seventeen
  registered faucets were named "Demo Partner Faucet". **That was cleaned up and
  the entry was not:** `GET /api/faucethub/faucets` returns six faucets on 25
  October and none of them carries that name. What a visitor meets instead is
  three rows all called "FaucetInternal" and one called "Test Faucet", four of
  the six with zero liquidity — on a board whose own card invites the reader to
  audit it. Smaller than thirteen placeholders, same kind of problem.

  The rest of this entry was written in the same period and has **not** been
  re-verified against production: seven of the ten addresses holding a balance
  are not rows in `users` — they were reachable while pasting an address was a way in, which
  it stopped being on 24 September. Those seven hold
  1,196,254 $CLAIM, which is most of everything ever emitted. Nothing is broken:
  the books close, and `reconcile.py` counts those balances as real because they
  are. But a visitor reading the supply meets a number almost nobody can spend.

  Three ways out, none of them urgent. **Leave it**, as the honest record of a
  system that was tested and then changed. **Branch a demonstration database**,
  cleaned, leaving this one untouched as the record. Or **retire the rows for
  good**, with a script that says what it removed, the way
  `scripts/void_ghost_stake.py` and `scripts/credit_lost_treasury.py` did.
  Awaiting a decision; whoever makes it should write which and why here.

  Closing the door did not settle this. The login is gone; the balances it
  created are still here, and what to do with them is still open.

- **A custodial account has no per-request authentication.** Since external
  wallets were dropped as a login method, every account is custodial, and
  `require_action_signature` waves those through because the server holds their
  key. But nothing proves the caller *is* that account: knowing the address is
  enough. Demonstrated against a running server — a withdrawal posted for
  somebody else's guest account, to a faucet address of the caller's choosing,
  passed authentication and stopped only at the balance check. The fix is a
  session token issued by `/api/auth/guest`, `/register` and `/login`, and
  required on every balance-moving route. **This is the sharpest open item in
  the system.**

- **Unclaimed rewards sit in the vault forever.** `withdraw_surplus` cannot
  touch them, by design. **Decided 2026-09-16: a claim deadline goes in the
  whitepaper now, the on-chain expiry after the event.** Writing the policy
  first is deliberate — the answer is what gets asked about, and shipping an
  expiry path would mean reopening the one part that is already proven end to
  end.
- **Nobody is told when the relayer runs low.** The alarm fires correctly and
  writes only to the server log. The day it matters, withdrawals fail with a
  transaction error that says nothing about a balance, and whoever could have
  refilled it reads about it afterwards. The missing piece is a decision, not
  code: the existing `webhooks` queue points at the partner faucet, which is the
  wrong recipient for an alert about this network's own wallet.

- **Fifteen closed batches hold rewards that no instruction can pay, and
  `reopen` is not the answer to it.** This entry said the opposite on 24
  October, and the correction matters more than the original claim.

  All fifteen belong to campaigns that have been retired, each with a different
  mint, and **fourteen of those fifteen mints do not exist on devnet at all**;
  the fifteenth is the Clock sysvar, which is not a mint either. `getProgramAccounts`
  returns five Campaign accounts for this program — the five live ones. None of
  the retired campaigns was ever created on chain.

  So the 3,400,210,048 units are not frozen awaiting a decision. `reopen` would
  return the rewards to `batch_id = NULL` correctly, and they would then wait
  for a root that cannot be published: `publish_root` needs a Campaign account
  and a vault that covers the amount, and these campaigns have neither, nor a
  real mint to pay in. **The value is unpayable, not frozen**, and calling
  `reopen` on these fifteen changes nothing except which column the rows sit in.

  The cause is upstream, in `POST /api/solana/campaign`: it validates that
  `sponsor` and `mint` decode as base58 and asks the chain nothing. A mint that
  does not exist registers happily, rewards accrue against it, and a batch
  closes over them. Twenty-three of the twenty-eight campaigns were later
  retired for exactly this, with reasons recorded verbatim as "nao existe conta
  nenhuma neste endereco" and "a conta existe mas pertence a Sysvar1111" — so
  the diagnosis was made and the registration was never tightened.

  **Open, and the open part is a decision, not a patch:** what to tell the
  people holding credited balances that no vault backs. Validating the mint at
  registration stops the next one and does nothing for these.
Two entries used to sit here claiming the proof endpoint and the relayer had no
rate limit. **Both have had one for some time** — `PROOF_HOURLY_PER_IP` (120,
applied in `/api/solana/proof`) and `RELAY_HOURLY_PER_ADDRESS` (12, applied in
both `relay/prepare` and `relay/submit`), and the README documents both. A
known-gaps list that understates its own system is worse than one that is
merely incomplete, because the next reader trusts it and builds the guard twice.

What remains true of the relayer is narrower, and is about pace rather than
access: a caller with many unclaimed leaves can still spend their hourly
allowance all at once.

## How a partner budget is dripped

A partner project funds a campaign and the budget is spread through the faucets
on the network instead of dropped at once. An airdrop is a single event, which
is why people farm it and leave; a drip is a reason to come back. The same click
pays twice — `$CLAIM` for the work, and the partner's token from their budget.

`distribution.py` holds the arithmetic and nothing else: no database, no clock
beyond what the caller passes. Three rules carry it.

**The floor.** The rate is computed against at least 30 users however few are
present. Without it a new faucet with five users hands each a fifth of the
month, which ruins the partner and draws anyone farming an empty faucet.

**The rollover.** What a month does not spend joins the next. A budget that
expires pushes an operator to inflate clicks on the last day.

**The ceiling binds at credit time, not at publication.** The program refuses a
root the vault cannot cover, and a refused root pays nobody in the batch. So
`credit()` never returns more than the budget still holds.

Participation — the share of possible claims people actually make — is measured
from yesterday's traffic rather than assumed, because a campaign whose users
claim twice a day and one whose users claim hourly cannot share a constant.

It sits in the **divisor**, which is the part worth saying out loud: thin
traffic does not lower the rate, it raises it, and `PARTICIPATION_FLOOR` bounds
how far. At the devnet setting of 0.01 a day with one click in it pays ten times
what the default would, and the two floors multiply — one person on an otherwise
empty campaign can take 2.67 times a day's allowance. Deliberate while this is a
simulator, wrong for real money, and listed under "Before mainnet" in
[BEFORE_MAINNET.md](BEFORE_MAINNET.md) so it cannot be inherited by accident.

Enrolment belongs to the campaign: `POST /api/solana/campaign/{id}/faucets`
declares where it wants to appear. A faucet cannot opt itself into somebody
else's budget.

**A funded campaign and a deferred one are different things.** `funding` is
either `vault`, meaning the money is already there and withdrawable, or
`deferred`, meaning the project settles at mainnet and the user holds a record
of work rather than money. The second is the failure mode this project exists to
fix, so the two must never be presented alike.

## Where the bridge lives, and why that is not a detail

The partner side of the drip is one HTTP call from the faucet's own claim
handler. `faucetchainNotifyClaim()` in the FaucetHunter tree is the reference
implementation, and the whole design of it is about what happens when we fail:
it runs **after** the partner's `commit()`, has a four-second timeout, and
swallows its own error. If this appchain is down, their user is paid and nobody
finds out. A payment cannot depend on somebody else's uptime, and the partner
took the reputational risk of integrating — they do not also get to absorb our
outages.

Two things about it were wrong until 24 September and are worth writing down,
because both are the kind of mistake that looks like nothing.

**The file was in a build output directory.** `dist/api/faucetchain.php` — and
`dist/` is Vite's `outDir`, emptied on every `npm run build`. The bridge would
have vanished on the partner's next deploy, silently, and the claim handler
calling a function that no longer exists is a fatal error inside a **paid**
claim path. It now lives in `public/api/`, which is the publicDir Vite copies
*into* dist, so a build reproduces it instead of deleting it.

**The wallet column was not in the SELECT.** `getAuthenticatedUser()` lists its
columns explicitly, so `$user['solana_address'] ?? null` was reliably null and
the bridge did nothing at all — no error, no log, no reward, on every claim.
This is the failure mode to look for first in any integration that appears to
do nothing: the guide now says so in the install steps.

`test_bridge_contract.py` holds the shape the PHP depends on. It reads
`user_address` and `campaigns` off the response, and `campaign_id`, `amount`
and `funding` off each entry; renaming any of those here would leave the
partner's page quietly showing nothing. The same test pins the derivation:
`faucet_user_address()` and `/api/auth/solana` must land on the same account,
or the reward sits somewhere the user cannot reach and nothing else in this
repository would notice.

## If this ever settles on a second chain

Not planned, and worth deciding before it is, because the cheap version and the
expensive version look alike until one of them has shipped.

Moving roots instead of money is what makes a second chain cheap at all. A root
is thirty-two bytes; the sequencer, the leaf, the batch and the proof do not
know what Solana is. A second chain needs a second verifier and a second link
table, not a second ledger.

**The danger is not the code, it is the guard.** `claimed_bits` is the
anti-double-claim bitmap and it lives in one account on one chain. If the same
leaf could be claimed on two chains, the project pays twice — and the leaf is
the promise the program exists to keep. So either a leaf is bound to exactly one
chain when the batch closes, or there has to be coordination across chains,
which is where bridges lose money.

**The economics also invert, which is less obvious.** Here, 93% of the relayer's
cost is rent: a one-time deposit per person, so cost scales with new users. On a
chain with gas and no rent, cost scales with withdrawals instead. The
`min_withdraw` that makes sense on one is wrong on the other, and "the user
never needs the native token" gets much more expensive where every claim is
paid for.

**Decided, if it happens: bind the chain to the campaign, not to the user.**
`settlement_campaigns` takes a `chain` column and the sponsor chooses where
their campaign settles. That keeps one root on one chain, keeps the bitmap
authoritative over the whole of it, requires no cross-chain coordination, and
changes `root_index` not at all — it already counts per campaign. The batch
close joins on the wallet for that campaign's chain, and whoever has no wallet
there simply does not enter the batch, which is the behaviour that already
exists and already recovers by itself on the next close.

The expensive version — the user picks a chain at withdrawal time — spreads one
tree across several chains, and then no chain can verify the whole of it. That
one should not be built.

Either way, `solana_links.user_address` being a primary key is the first thing
that has to give: today a user has exactly one settlement wallet.

## The FaucetPay link, and what it is not

A partner faucet's developer can name the FaucetPay account behind their
faucet. `faucetpay.check_address` asks FaucetPay whether a payout address
belongs to a registered account and gets back that account's **user hash** —
which is the join key nothing here had before. Twenty-three API keys said
nothing about how many people stood behind them; a hash groups them.

The link has two states, and collapsing them would be the whole bug:

- **Named.** check-address recognised the address. That is all it means.
  Anybody can type anybody's payout address, so a named account proves nothing
  and pays nobody.
- **Proved.** A payment arrived from that account carrying an amount nothing
  else had open, inside the window. FaucetPay has no escrow and no delegated
  authorisation, so an incoming payment is the one thing a third party cannot
  forge. `faucetpay_proved_at` is null until then, and `/faucetpay/devs` counts
  only proved accounts, reporting the named ones separately.

Two things this deliberately does not do:

- **It never holds a developer's FaucetPay API key.** A v1 key carries no
  scope at all: it would drain their whole balance, in every currency, to any
  address. FaucetPay's v2 keys do carry scopes — read, send, manage, admin — so
  a read-only one is far less dangerous than this first said, and that is worth
  knowing when choosing our own key. It does not change the rule, because
  holding somebody else's credential is custody whatever it is scoped to, and
  paying on their behalf would need the send scope. If FaucetChain ever pays
  out through FaucetPay, it pays from an account of its own.
- **A FaucetPay balance is never a proof of funds.** `/balance` is read with
  our own key, so publishing it is a self-report, and the balance is neither
  segregated nor encumbered — it can be spent a second after it is shown. The
  guarantee stays where it can be checked by someone else: the root on Solana,
  which the vault refuses to publish if it cannot cover it.

The one seam not yet run against the live service is the incoming payment.
FaucetPay takes money in through merchant checkout, whose callback is not wired
here, so `/faucetpay/prove` takes the observed payments from the operator and
runs the same `match_proof` the callback will call. Wiring it later changes who
supplies the list and nothing else.

## Every route that changes state, and what it trusts

`test_endpoint_inventory.py` walks the routes the app declares and fails on any
POST, PUT, PATCH or DELETE that trusts nothing. Fixing endpoints one at a time
does not keep them fixed -- the next one ships open and nothing notices until
somebody audits again -- so the inventory is the thing that stays, not the list
of fixes.

Four kinds of guard are recognised, and a route needs one of them:

- **the acting wallet signs** it, through `require_action_signature`
- **the operator token**, for actions that are nobody's in particular: sealing
  a batch, distributing an epoch, writing to the knowledge base
- **a partner API key**, for a faucet acting as itself
- **a node token**, issued once at `mining/register` and carried by every later
  call from that node

A route may be open only by being named in `OPEN_BY_DESIGN` with its reason.
That list is short and each line argues for itself: the four auth routes issue
the session and cannot require one; faucet and node registration create the
identity that later calls authenticate against; the two relayer routes cannot
redirect a cent, because the relayer only signs a withdrawal it built and
verified and that withdrawal can only pay its own leaf's recipient; the
watchlist is a shared public list with nothing of value attached; and
`vector-search` is a POST because the query rides in the body, but it only
reads.

Everything on that list is also paced, which is the second column the inventory
checks. An open route carries an unsigned request all the way to the database,
so a ceiling is the only thing between it and a loop.

### The node token

A `node_id` is not a secret: it rides in every heartbeat and appears in the
public miner list. Before the token, `heartbeat`, `disconnect` and `explore`
accepted any node id at all -- so anybody could inflate or zero another miner's
uptime share, and that share is what divides the epoch's reward. Worse,
registering under an existing node id *repoints where that node is paid*, which
turned knowing an id into taking the earnings.

The token is issued at registration, returned once, and stored beside the id in
`.node_token`. Both have the same lifetime on purpose: keeping one without the
other locks a miner out of its own node. A node that registered before tokens
existed is issued one on its next registration rather than being shut out.

### What a signature still does not fix

The minigame score is computed in the browser and believed by the server.
Signing it ends crediting the bonus to a wallet that never played, which anybody
could do to anybody; it does not make the score true. Server-side game state is
the real fix, and it is a feature rather than a patch.

## Solvency is per asset

A reserve answers only for debts in its own denomination. `proof-of-reserve`
used to add every faucet's $CLAIM, compare it with the $CLAIM owed in
micro-claims, and publish one `systemSolvent`. That number was true about
$CLAIM and silent about everything else, while looking like it covered the
lot -- and what a campaign owes is denominated in that campaign's mint, sitting
in that campaign's vault on Solana. A million spare $CLAIM settles none of it.

So the report names an asset per row and gives a verdict per row.
`reconcile.asset_solvency` refuses to average them, and `allSolvent` is `null`
when any row could not be read: not knowing is its own answer, and rounding it
to "solvent" is how a reserve report becomes a liability. The panel in
FaucetHub reads that endpoint. It used to print `100%` as a literal under the
words "todas as reservas verificadas on-chain", on a screen titled Proof of
Reserve -- a number that could not be wrong because nothing measured it.

Each row also says whether it was read from Solana or from the sequencer's own
book, because those are different claims and only one of them is a proof.

## What a faucet locks for its users

The liquidity board showed each faucet's $CLAIM balance and nothing to read it
against. A faucet sitting on 500 $CLAIM looked identical whether it had promised
its users 100 or 50,000, and the tile above it summed those balances under the
heading *Proof of Reserve (PoR)* with the label "$CLAIM em reservas" -- three
words that were each wrong: nothing was proved, none of it was a reserve, and
the sum was of balances.

It began as a declaration, which lasted a day. The owner typed a number, the
board printed the real balance beside it, and nothing stopped the owner spending
that balance -- so a faucet showing full coverage and a faucet showing none were
the same faucet with different typing.

Now the number leaves the wallet. `POST /api/faucethub/reserve` moves that much
$CLAIM from the faucet to `TREASURY_ADDRESS` as a `RESERVE_LOCK` transfer,
behind `require_action_signature` on the wallet that registered the faucet,
because that address is published in the directory and an address authorises
nothing.

**Moving the money is the isolation.** There is no second ledger of what is
locked that could drift from the balance: the transfer leaves the wallet by the
same arithmetic `get_user_balance` already does, so what remains is, by
construction, what the faucet may still spend. The owner's dashboard reads the
locked figure back from the public board and says where it went, because a
balance that shrinks with nothing on screen explaining it is indistinguishable
from a bug.

Three rules hold it together, and each exists because breaking it has a victim:

- **You cannot lock what you do not hold.** Otherwise the treasury shows a
  guarantee that never arrived.
- **You cannot release below what you owe.** Otherwise the owner withdraws the
  guarantee the night before the user withdraws the money.
- **A withdrawal draws on the escrow before the free balance, and the escrow
  shrinks.** Without the second half the treasury pays while the faucet still
  displays the whole guarantee, which is the old lie under a new name.

Coverage changed with it. It used to be the faucet's balance over the number its
owner had typed; both halves were wrong, because the balance was free to be
spent and the typed number was not the debt. The debt was in
`microclaims_ledger` the whole time -- the sum of what that faucet's users can
still withdraw -- so `settlement.reserve_coverage(held, owed)` now compares
money that is actually held against money that is actually owed. It returns
`None` when nothing is owed: a faucet nobody has claimed from is not uncovered.

`reconcile.escrow_is_actually_held` keeps the column honest. Everything shown as
escrowed must equal what the treasury holds from reserve activity -- locks,
minus releases, minus what has already been paid out of it. It caught its own
case on the first run: rows written while the reserve was still a sentence kept
their numbers when locking arrived, and one faucet showed 1,000 escrowed against
a treasury holding nothing. Nobody withdrew, so nothing was minted from thin
air, and the only reason is that the amounts owed were below the withdrawal
minimum. `scripts/retire_unbacked_reserves.py` reset those rows to what had
actually been transferred rather than converting them, because converting would
move somebody's $CLAIM without their signature, and the signature is the only
thing that authorises moving money here.

Still missing: no bond beyond the escrow, no reputation, and no warning on the
user's own screen when the faucet they claimed from cannot cover them. The board
knows; the user does not.

## Change log

**2026-11-22 - the chain moves again, and the draw it runs is lopsided.** The
2026-09-27 entry below describes a tip stuck at block 21. On 22 November the
tip was block 182, sealed at 00:22, with four mining nodes online. Three of
them have no stake. The team's own node has 193,300 $CLAIM staked, so its weight
is 1 + min(stake, `SEALER_STAKE_CAP` = 10,000) = 10,001 against 1 for each of
the others, and it wins 99.97% of the draws. That share is paid: whoever seals a
block takes `MINING_FEE`, 20% of each claim in it. The epoch reward is split
separately. Its 1,695 $CLAIM an hour (`MINING_CONFIG.epoch_reward`, inside the
2,000 `TOKENS_PER_HOUR` quota) goes out by each node's share of uptime, so stake
does not move it. Two changes are open and touch production: take the team's
node out of the draw or lower the cap, and require a minimum stake per node
before it earns from the epoch (the anti-Sybil gap noted in `register_miner`).
Neither is made here.

The same day the miner stopped sending a heartbeat right after it registered.
Registration already records `last_heartbeat`, and the server answers 429 to any
heartbeat under `min_heartbeat_gap` (10 s), so the first one always failed. And
the labels that still promised a hybrid consensus came down: the tab title, the
"Hybrid Evolution" card on the overview, the "PoC consensus" chat suggestion,
and the miner's banner, which also claimed 2,000 $CLAIM an hour for miners
instead of the 1,695 they share. Still promising it: the in-app whitepaper page
(`components/Whitepaper.tsx`) and the simulation's "PoC Hybrid Weight" chart.

Later that day the chat ("Ask Sentinel") left the interface: the tab, its
keyword answers (`KnowledgeBase.ts`, `LocalIntelligence.ts`), the unused
`HybridIntelligence.ts` example and `test_chat_answers.mjs` with its CI step.
`POST /api/vector-search` and `VectorKnowledgeBase.py` stay on the server, since
the fraud detector loads the same knowledge base. The Sentinel fraud checks on
`/api/claim` are a different thing and are untouched.

**2026-11-15 - the leaves go on Solana with the root.** `publish_root.py` now
fetches the batch's leaves, refuses to send unless they rebuild to the root,
and adds a Memo instruction (`MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr`) to
the same transaction: `faucetchain/leaves/v1 <campaign> <root_index> <base64>`,
where the base64 is each leaf as the hash takes it, recipient 32 bytes | amount
u64 LE | index u32 LE. Eight leaves fit in one memo and the whole transaction
stays under 1232 bytes; a larger batch sends the rest in memo-only transactions
right after. Anyone reading the root's transaction (`published_signature`) gets
every leaf and can build a proof with this server gone;
`solana_settlement.decode_leaves_memo` reads one back. The program is unchanged.
First run on devnet: transaction
`2rnYAm2KrWZHLrMcyZqAtu62fYWpqBDNFLSdLcMKCeCAgcn5dJh1Nf2cRkbecCoNn5kewJbtBop25ypiFoqPjhEE`,
two leaves read back from the chain rebuilt the root, and a withdrawal paid.
Limits: the memo lives in transaction history, which a public RPC may not keep
for old slots, and the 29 batches published before this carry no memo.

**2026-11-14 - a spend is paid from the faucet's escrow.** A purchase through
`/microclaim/spend` used to lower the user's balance at that faucet and nothing
else: the debt fell, the escrow stayed, and the movement showed nowhere. Now
the same amount leaves the escrow for the faucet's wallet as a `FAUCET_SPEND`
transaction, so debt and escrow fall together and the slack (and the click
price) is unchanged. A spend the escrow cannot cover is refused with `402`. A
refund reverses the payment (`FAUCET_SPEND_REFUND`); a spend from before this
change has no payment and its refund moves no escrow.

**2026-11-14 - a batch publishes its leaves.** `GET /api/solana/batch/{id}/leaves`
lists every leaf of a closed batch in tree order: Solana wallet, amount and
index, never the account behind the wallet. With it anyone rebuilds the tree,
checks it against the root on Solana and builds their own proof, so a withdrawal
no longer depends on `/api/solana/proof` answering. The list still lives on this
server; it is not posted to the chain.

**2026-10-25 - three things this document asserted and the system contradicted.**
Yesterday's entry brought the record up to date and introduced one error of its
own, which is the first of these.

**The fifteen frozen batches are not frozen, they are unpayable, and `reopen`
does not reach them.** Yesterday this document said the door existed and the
only thing missing was an operator's decision. All fifteen belong to retired
campaigns; fourteen of their fifteen mints do not exist on devnet and the
fifteenth is the Clock sysvar. `getProgramAccounts` returns five Campaign
accounts, the five live ones, so none of those campaigns was ever created on
chain. `reopen` would move the rows correctly and leave them waiting for a root
`publish_root` cannot accept. The cause is that campaign registration validates
`mint` as base58 and asks the chain nothing — which is also why twenty-three of
twenty-eight campaigns were retired with reasons that say, in so many words,
that the address holds no account.

**Two known gaps claimed a control was missing that exists.** The proof endpoint
and the relayer were both listed as having no rate limit; both have had one,
`PROOF_HOURLY_PER_IP` and `RELAY_HOURLY_PER_ADDRESS`, applied and documented in
the README. A gaps list that understates the system gets the guard built twice.

**The faucet directory entry described a cleanup that already happened.** It
said thirteen of seventeen faucets were named "Demo Partner Faucet"; the live
endpoint returns six faucets and none of them is. What it should have said is
that three of the six share the name "FaucetInternal" and a fourth is called
"Test Faucet", on a board that invites the reader to audit it.

Also fixed: the root count in `merkle.rs`, which had gone stale twice (19, then
6, now 7 on chain) and now names `verify_published_roots.py` instead of a
number. Dated change-log entries are left as they were written, including their
counts — a log that is edited to stay true stops being a log.

**2026-10-24 - this document catches up with sixteen days, and says what is
still frozen.** It had not been touched since 8 October while the settlement
half kept moving, so it was missing `settlement_collections`, `faucet_wallet`,
`min_withdraw`, `varrer_saques`, the relayer's measured economics and the
reopen door. Six things the document of record did not record.

The sharpest of them: **closing a batch was a door with no handle.** A reward
took a `batch_id` and nothing ever cleared it, so a batch closed and never
published froze its value permanently. Fifteen batches had been in that state
for thirty-five days, holding 78% of everything this network had ever batched —
the bridge crediting correctly on one side and not delivering on the other.
`reopen` gives them a way back, with four refusals, nine tests, and no
automation: calling it is an operator decision, and it has not been made.

**Two corrections this document was carrying.** Token-2022 was listed as an open
gap to be handled by restricting campaigns to plain SPL mints; the program has
been enforcing exactly that at `create_campaign` with an `address` constraint,
so the gap was closed and the text understated the system. And the relayer's
cost had never been written down at all: measured, 92.9% of it is rent, a
one-time deposit per recipient, which means the subsidy scales with new users
rather than with traffic. That number is what should set a campaign's
`min_withdraw`, and nothing said so.

**A chart was naming a bucket it did not draw.** The Network Status title came
from a fixed table of range to word while the API already returned
`bucket_seconds`, which the component fetched and discarded. In "all time" the
backend grows the bucket past sixty days of history, so five months of blocks
drew three-day columns under a title that said "by day". Fixed by reading the
number from whoever grouped the rows; `test_bucket_legend.mjs` pins both the
conversion and the source, because a new fixed table would pass a test that only
checked the conversion.

**A decision recorded before it is needed:** if this ever settles on a second
chain, the chain binds to the campaign, not to the user. The reasoning is in its
own section above, and the short version is that `claimed_bits` is per chain, so
a leaf has to belong to exactly one.

Twenty-seven commits were waiting on deployment as this was written, since
`9837b82` on 22 October. Everything above exists in the repository; the running
site is older than all of it.

**2026-10-08 - batch 21, published so the demo has a withdrawal to film.** The
shot list had been built around campaign 479079's 347,221 units, which were
withdrawn on 5 October while we were proving the Phantom path worked. A query
then said eight rewards were still unspent in published roots; the chain said
otherwise — campaigns 687389, 711670 and 478840 all read `committed == paid`
with an empty vault, so those eight were long since collected. The query had
looked for a missing row in `relayer_spend` and called that proof of a missing
withdrawal, which is the same mistake as counting roots in the database.

Nothing was fabricated to fix it. `0xb3dff5d3` already held four credited,
unbatched rewards on 479079 from 4 and 7 October; closing the batch summed them
into one leaf of 15,424,575 against `75vW4Hnh…`, the wallet that signed the
5 October withdrawal. Root `BixqB6e5…` published in
`5SDDQNQWFhRwW8z4zeGahrfXN3m8pRHXX5Sh6fLHLd3pFKVma7JoB2LabbPQvqj97ANCtyEwkSatDwNev2p86ZrQ`.

Six roots now, all six confirmed by their account on chain. The withdrawal was
rehearsed as far as `relay/prepare` — the transaction builds and asks for the
relayer plus `75vW4Hnh…` — and deliberately not submitted. Every document that
said five says six.

**2026-10-08 - the four findings the September audit left open.** All four are
closed; three were defects and one was a tradeoff the owner chose to stop
paying for.

*Passwords.* `hash_password` was `hmac.new(PASSWORD_SALT, password, sha256)`.
SHA-256 is fast by design, so a database leak was a password list; and with one
global salt, two accounts with the same password stored the same hash. Now
bcrypt, which generates and embeds a salt per row. `verify_password` returns
`(matches, needs_rewrite)` and login rewrites the old format in place, with the
password in hand -- there is no batch migration, because a legacy hash cannot
be converted without it. A sha256+base64 pre-hash feeds bcrypt: the installed
bcrypt 5.0 *refuses* a password over 72 bytes, so without it a long password
was a 500 at registration. `test_password_hashing.py` pins all of it.

*API keys.* The column held them in plaintext, so one database read handed over
the right to distribute for every faucet. It now holds `sha256` and is named
`api_key_hash`; an arriving key is hashed before the lookup, so every key
already in the wild keeps working -- verified against all 13 before and after.
sha256 rather than bcrypt because the key is `fch_` plus 32 random bytes, with
no dictionary to try and a lookup that has to stay indexed. `POST
/api/faucethub/reveal-key` is gone with the plaintext it needed; the key appears
once at creation and once at rotation, which is what the panel already told
people. The migration is idempotent and runs in `init_faucet_api_keys_table`.

*The reverse identity map.* `GET /api/solana/link/{address}` answered for any
address. The account derives from the Solana wallet by keccak, which does not
invert, so this endpoint was the only way back -- and beside `/holdings` it
turned a profile into a wallet. It now requires the session of the account it
describes. The ledger stays public; the bridge between the two identities does
not.

*Leaked exception text.* Thirteen sites raised `HTTPException(500,
detail=str(e))`. Fixing the global handler never reached them, because
`HTTPException` does not pass through it. They now call `falha_interna(e)`,
which logs the traceback and returns an incident id.

Two stale tests were failing before any of this and are fixed in the same pass:
`/api/auth/solana` had gained `derived` and `links`, and a reserve message had
been reworded away from the word the assertion searched for.

**2026-09-28 - the reserve stopped being a sentence and became money.** Declaring
now moves the $CLAIM out of the faucet's wallet into the treasury, the withdrawal
is paid from there before it touches the faucet's free balance, and the escrow
shrinks as it is spent. Coverage is escrow over the debt measured in
`microclaims_ledger`, not balance over a number somebody typed. The signed
sentence had to be rewritten and re-pinned: it told the signer the money stayed
theirs, which is now the opposite of what signing does.

The change broke its own history, and a new invariant caught it.
`faucet_reserves` rows written under the old rule kept their numbers, so one
faucet read as holding 1,000 in escrow against a treasury of nothing -- a
withdrawal there would have minted $CLAIM and pushed the treasury negative.
`reconcile.escrow_is_actually_held` now fails the build on any such gap, and
`scripts/retire_unbacked_reserves.py` reset the orphan row rather than
converting a declaration into a transfer nobody signed.

**2026-09-28 - the browser was not sending the thing that stands in for a
signature.** A custodial account -- which is every account this product creates
-- cannot sign an action, so `X-Session-Token` takes the place of the signature
and `require_action_signature` accepts it. Four calls in FaucetHub and two in
BountyBoard never sent it. They compile, the button renders, the click leaves,
and the server answers 401 with *"This account acts through a session. Sign in
again"*, which sends the person hunting through their own login.

It surfaced the day a faucet first belonged to an account somebody controlled:
before that, no faucet was custodial, so the reveal and rotate paths for an API
key had been broken since they were written without anyone reaching them.

`test_session_headers.py` is the mirror of `test_endpoint_inventory.py` on the
other side of the wire. That one proves no state-changing route trusts a caller
for no reason; this one proves the reason arrives. It reads the routes that call
`require_action_signature` straight out of `api_server.py`, so a new one enrols
itself, and a call that legitimately acts for nobody has to be named in
`SEM_SESSAO` with its reason -- the same deliberate-exception shape as the route
inventory. It found the two BountyBoard calls on its first run.

**2026-09-27 - the liquidity board got the other half of its own number.** It
showed each faucet's $CLAIM balance with nothing to compare it to, and summed
those balances into a tile headed "Proof of Reserve (PoR) / $CLAIM em reservas".
A faucet now declares what it is holding for its users, signed by the wallet
that registered it (`POST /api/faucethub/reserve`, `faucet_reserves`), and the
board prints balance, declaration and coverage side by side. Undeclared reads as
undeclared, not as 0%. The declaration is a statement, not an escrow, and the
sentence signed says so.

Two things surfaced while wiring it. `GET /api/faucethub/faucets` answered 500
on any database the indexer had not populated, because its `transactions` query
was unguarded while the `faucet_settlements` query two lines below it was not.
And none of the six registered faucets can use the new endpoint at all: each was
enrolled by typing an address, so no private key and no session exists for any of
them -- the same reason FaucetHunter cannot rotate its API key.

**2026-09-27 - the header stopped promising consensus over a chain that has not
moved since 18 September.** It read "Hybrid PoC-V3 Consensus". The consensus
exists and the election is recomputable from the parent hash, but nothing is
being sealed: `pending_claims` is zero, the tip is block 21 from nine days ago,
and only the browser Proof of Claim ever queues one -- the partner bridge
credits off-chain by design and never will. A visitor who opens the explorer
and reads the height does that arithmetic themselves. The header now says
**Micro-Distribution Rail**, which is what runs.

The mining screen gained the whole picture instead of a slogan, served by
`GET /api/mining/sealer`: each online node with its stake, its weight and its
share of the draw, who is elected for the current tip, how many claims are
queued, and the sentence that matters -- with an empty queue the elected node
has nothing to seal, so the election decides nothing. With no node online it
says *bootstrap, no consensus running*, because that is what `None` from
`select_block_sealer` means.

The numbers it shows are not flattering: one node with 5,500 staked and one
with none split the draw 99.98 / 0.02. Balancing the stake to fix the picture
was considered and refused -- with 11,934 $CLAIM in existence it would have
meant minting some so a chart read evenly, which is the staging this repository
spent a week removing. The screen says the real split instead.

**2026-09-24 — the simulator now simulates the consensus that runs.** Three
screens described a three-term sealer weight — merit, capital and reputation.
`select_block_sealer` has one term: `1 + stake`. The simulator's `Math.random()`
was never the problem; a Monte Carlo simulator is supposed to draw synthetic
validators, and that one writes nothing and calls nothing. The problem was that
it modelled a formula the server does not have, while `Overview.tsx` presented
the same three weights as the live architecture at 40/40/20, and
`GeneralArticle.tsx` printed a code sample titled `sentinel/reputation_engine.py`
under a pulsing "IA Monitorando Camada L1" — a file and a directory that do not
exist, with a live-status indicator over them.

The simulator keeps both formulas and now asks which one you want: **Running
today** reproduces `select_block_sealer` and says in the panel that there is no
cap on stake, and **Proposed** keeps the sliders under a heading that says it is
not implemented. The difference between the two screens *is* the proposal, so
showing them side by side is worth more than either alone. Overview now reads
0/100/0, which is what the server does, and the article's code sample is titled
as a proposal.

Nothing in the consensus changed. What changed is that the screens stopped
claiming otherwise, which is the same defect as the removed DeFi staking, one
floor up: that one lied about a user's money, this one about the architecture.

**2026-09-24 — pasting an address stopped being a way in, which this document
already claimed it was.** The Known gaps entry above said those balances
"stopped being reachable when that login was dropped". The login had not been
dropped: `Header.tsx` still offered "Or paste your address" under the Phantom
and email buttons, and a pasted address signed nothing and proved nothing.

The damage was bounded and worth stating exactly, because it explains why this
sat so long. A pasted session never received a token, so `sessionHeaders()` sent
nothing and every acting route answered 401 -- nobody could move a balance that
way. What it could do is *look*: open any address and read it as though signed
in. Read-only impersonation, in the same modal a visitor opens first, next to a
button that is a real cryptographic proof.

Removing the field is not enough on its own, and that is the part worth
remembering. The session lives in `localStorage` and restores itself on load, so
everyone already through the door stays through it. `AuthContext.tsx` now evicts
a stored `MANUAL` session at import, before any component reads the state. The
`MANUAL` member is gone from `AuthMethod`, and with it the branch in
`SolanaPayouts.tsx` that existed to explain to a pasted session why it could not
act.

The server needed no change: it never trusted any of this.

**2026-09-24 — the bridge is connected, and it was in the wrong directory.**
`faucetchain.php` had sat in the FaucetHunter tree since 19 September with
nothing calling it. Wiring it took four changes, not the two its own comment
promised: the `require`, the call after `commit()` in its own `try` so a
surprise cannot turn a committed claim into a 500, `solana_address` added to the
session `SELECT` that would otherwise have made the call a silent no-op, and the
column itself. The file also moved from `dist/api/` to `public/api/`, because
`dist/` is a Vite build output and the next build would have deleted it. The
partner guide gained the section describing all of this, which never existed --
it documented `/settle` and the faucet's own $CLAIM, and said nothing about the
call that reaches campaign money. `test_bridge_contract.py` now fails if any
field the PHP reads is renamed, or if the two address derivations diverge.

**2026-09-20 — campaigns take classic SPL mints only.** `TokenInterface`
accepts Token-2022, and a Token-2022 mint may carry a TransferFee: the vault
would be debited exactly what the leaf published while the recipient received
less. A root that pays 98 where it said 100 is not rounding, it is the
guarantee failing quietly, and the guarantee is the product. `create_campaign`
now pins the token program, and `a_campaign_cannot_open_under_token_2022`
proves it on the SVM -- along with the classic program still opening one, so
the constraint refuses the right thing rather than everything. The vault never
changes program after creation, so refusing at the door is enough.

**2026-09-20 — the external hub stopped being a browser variable.** Clicking
"travar 10k $CLAIM" subtracted 10,000 from the local copy of the balance and
lit a label. Nothing was locked, and the next page load undid both -- but until
then the screen told the user they had committed 10,000 $CLAIM. Hub status is
now read from the server: whoever has a registered faucet runs a hub. Whether
registering one should cost a real stake is a question about the economics, and
it is still open.


**2026-09-20 — the second staking system was removed, because it never was
one.** `/api/defi/stake` debited no balance: it added to a table of its own,
invisible to `reconcile.py`, and answered "Successfully staked". The catalogue
behind it was named `MOCK_DEFI_STRATEGIES` and presented invented treasury
allocations in Lido, Aave and Curve as fact. Signing that would have produced an
authenticated false number, which is worse. The table was empty, so nothing was
lost. `patch_defi.py`, the committed script that installed it, went too -- it
would have put the whole thing back.

**2026-09-20 — the endpoint inventory replaced the endpoint list.** Twenty-two
state-changing routes had no guard. Bounties, the minigame and the booster now
sign; the knowledge base takes the operator token; mining takes a node token.
The rest are named in `OPEN_BY_DESIGN` with their reasons and all of them are
paced. `check_rate_limit` also stopped exempting 127.0.0.1 unconditionally:
behind a reverse proxy on the same host every caller arrives as localhost, so
that exemption switched rate limiting off for the whole internet at exactly the
moment the API stopped being local.


**2026-09-20 — four endpoints stopped taking the caller's word.** Buying a
booster debited the wallet named in the request body, so anyone could spend
anyone's balance on a booster that then belonged to their victim. Claiming a
bounty wrote the hunter address it was handed. Approving one compared the
creator address in the request against the one on the record -- both supplied
by the caller, which made it a comparison of a value with itself. Triggering an
epoch distribution asked for nothing at all. The first three now sign; the
fourth is an operator action, because it mints for every online miner and no
single account's permission is the right shape. `test_authorization.py` pins
all four, and checks that an unknown booster still answers 400 while a known
one without a signature answers 401 -- if those swap, the gate has moved behind
the catalogue lookup.

**2026-09-20 — the treasury got back what three campaigns drew.** Before
`treasury_owed` existed, `_campaign_drip` computed the split, returned it in
the response and credited it nowhere, while the budget drained by the gross.
`scripts/credit_lost_treasury.py` credited 1,495,538 $CLAIM across campaigns
710364, 710775 and 714482, deriving each amount as `spent_total` minus rewards
already paid to users rather than assuming 80/20 -- and refusing to write at
all unless that formula reproduces, exactly, what the nine campaigns that *did*
record a share recorded. `reconcile.py` was reporting one of the three, because
the check returned on its first offender; it now returns them all. A
reconciliation that under-counts is worse than none, because it is believed.


**2026-09-20 — an API key stopped being public.** `GET /api/faucethub/my-key`
returned a faucet's live API key to anyone who knew its wallet address, and
`GET /api/faucethub/faucets` publishes that address; `POST /regenerate-key`
issued a fresh one on the same terms, cutting the real owner off in the
process. Both now go through `require_action_signature`, the key moved to
`POST /reveal-key` so it never sits in a URL, and `my-key` returns counters
only. `test_faucetpay_identity.py` fails if either gate is removed. Phase one
of the FaucetPay work lands with it: identity, and not a cent of movement.
(`reveal-key` was removed on 2026-10-08; only the key's hash is stored now, so
there is nothing left to reveal.)


**2026-09-18 — a click draws the campaign budget.** `distribution.py` prices a
claim from the budget, the days left, the active users and measured
participation, with the 100-user floor and month rollover. `_campaign_drip`
credits every campaign the faucet is enrolled in, splitting 80/20 between the
user and the treasury, which stakes its share rather than selling it. The two
halves that had never met — micro-claims on the appchain, rewards on Solana —
are now joined at the click.


**2026-09-17 — the documentation stopped saying Solidity.** A sweep found the
EVM story surviving in places a reader meets before any markdown file: the
in-app whitepaper called the stack "Solidity ^0.8.24, OpenZeppelin" and listed
seven contracts; the L1 Contract tab showed a Solidity snippet as the core
protocol logic; the staking screen claimed each deposit mints an ERC-721; the AI
assistant's system prompt named Solidity as the architecture it advises on. All
now describe the two layers that exist. The master whitepaper was rewritten in
English, including how the network pays for itself. Fifteen EVM-era documents
moved to `legacy/docs/`, and seven stray build logs that had been committed by
accident were deleted.


**2026-09-17 — one way in, and it is not a wallet.** Connecting an external EVM
wallet was removed as a login method: payouts settle on Solana, so the only
wallet the product needs is the Solana one, linked from the payouts screen.
Guest and email remain. The consequence is recorded above: with no wallet
logins, every account is custodial, and custodial accounts are authenticated by
nothing more than knowing their address.


**2026-09-17 — one shape for every signed sentence.** Claim, withdraw, stake,
unstake and link now use the same readable format the wallet proof already had,
built by `settlement.py` and mirrored in `utils/actionMessage.ts`.
`scripts/check_messages.py` runs the real TypeScript against the real Python and
compares all six byte for byte, because drift between them surfaces as "invalid
signature" far from its cause.


**2026-09-17 — login stops inventing identities.** The Google button never spoke
to Google or to this server; it minted `google_<random>@faucetchain.io` in the
browser, and because that is not an address, every signature check was skipped.
It is now "Continue as guest", backed by `POST /api/auth/guest`, which creates a
real custodial account. `is_custodial_address` no longer trusts malformed input,
and two security tests that had been leaning on that hole now open real guest
accounts instead. `PASSWORD_SALT` is read from `.env`, which the server never
loaded, so account creation had been failing with a 500. The login modal also
moved into a portal: it lived inside the `glass` header, whose `backdrop-filter`
made it the containing block for fixed positioning, so the modal opened 238px
above the top of the screen.

**2026-09-16 — the wallet proves itself.** Linking now needs an ed25519
signature from the Solana wallet, not just the user's word that it is theirs.
This closes the gap that used to head the list below: a reward inside a
published root pays the address on its leaf and nothing can redirect it, so an
address entered wrong was money burned with no undo. Verification uses
`solders`, already a dependency, and the signature travels base64 so the browser
needs no base58 library. Six refusals are under test — no proof, the wrong
wallet's key, the right key attesting to a different address, an expired proof,
malformed bytes, and the accepted case.

**2026-09-16 — four decisions that were open.** Wallet ownership will be proved
by a signature from the Solana wallet, not just declared. A claim deadline for
unclaimed rewards is written as policy now and enforced on-chain after the
event. The upgrade authority stays with the team through the event and the
README says so. The demo runs on a test mint the team controls on devnet, so the
script does not depend on a third party answering in time.

**2026-09-16 — the ledger.** `GET /api/solana/ledger/{campaign_id}` decodes the
campaign, vault and reward-root accounts from Solana, so what a campaign holds,
owes and has paid can be read from the chain rather than from this server. The
Settlement Ledger screen shows it, with every address linking to the explorer.

**2026-09-18 — an address stops being a password.** The sharpest hole this
project had, and it was one line: `require_action_signature` returned
immediately for an account whose key this server holds, because such an
account cannot sign. That meant it proved nothing at all.

An address is public by design. It is printed on screen, it is in the
explorer, it is the thing you hand somebody so they can pay you. It was never
a secret and could not serve as one — yet it was everything standing between
a stranger and five actions: claiming, staking, unstaking, withdrawing, and
linking the wallet that receives payouts. The last is the worst of them. It
moves nothing on the way through, and afterwards every reward that account
earns is paid to somebody else.

Those accounts now act through a session. `POST /api/auth/guest`, `/login`,
`/register` and `/solana` each return a token, which travels in
`X-Session-Token` and is checked against the address acting. The token is
stored hashed, for the same reason a password table stores hashes: a copy of
the table should not be a set of live sessions. Sessions expire after a week
and expired rows are swept when the next one is issued.

A session that pasted an address rather than signing in still has no token,
and now gets a 401 that says so. That session is read-only, which it always
was in intent.

Two security tests broke on this, and broke for the right reason: they were
leaning on the hole to act as custodial accounts without proof. They hold
sessions now.

**2026-09-18 — sign in with a Solana wallet.** The access modal offered a guest
account and an email, both of which this server holds the keys to. A wallet is
now the third way in, and the only one where the account belongs to the person
rather than to us.

The FaucetChain address is derived from the public key — the last 20 bytes of
keccak256 over it, the way Ethereum derives an address from one — so the wallet
is the account. The same Phantom reaches the same account on any machine, with
no password to lose and no recovery flow to build.

The sentence signed at sign-in is `wallet_proof_message`, unchanged: it already
names an account and a wallet, and here the account comes from the wallet, so
it says exactly what happens. No new vocabulary, and nothing new for a reader
to understand before signing. `scripts/check_messages.py` now also compares the
derivation across the two languages, because a disagreement there fails exactly
like a mismatched sentence: the browser signs for one account and the server
checks another, and the error mentions signatures while the cause is arithmetic.

The browser asks `GET /api/auth/solana/{wallet}` which account it is signing for
before it signs. It cannot derive the answer: a wallet already linked somewhere
signs in there instead, and the sentence names the account, so signing the wrong
one produces a valid signature over the wrong words — which the server can only
read as a forgery. A rejected wallet proof is now an audit line carrying the
sentence the server built, because that failure is otherwise invisible from
either side.

A wallet already linked to some other account signs in to **that** account, not
to its derived one. Someone who linked Phantom from the payouts screen and
later signs in with it expects the balance they earned.

The link is written at sign-up, which removes a step that could be skipped: an
account used to be created with no wallet, and a reward earned before the visit
to the payouts screen had nowhere to go.

**2026-09-18 — a library stops raising SystemExit.** The Settlement Ledger
screen showed only "Failed to fetch", which is the browser saying nothing
useful. Two defects stacked into that.

`solana_settlement` is a library before it is a script, and it raised
`SystemExit` on a failed RPC. That reads well from a command line, but
`SystemExit` derives from `BaseException`, so the `except Exception` written
into the ledger endpoint precisely to degrade gracefully never fired. Reading a
campaign whose vault does not exist on the current chain — an ordinary thing
after switching between devnet and a local validator — became an unhandled 500.
The server already carried three `except SystemExit` patches, which were the
symptom. It now raises `ChainError`, an ordinary exception, and the patches are
gone; the two scripts that want a one-line exit convert it themselves.

The second defect hid the first: an unhandled exception skips the CORS
middleware, so the response carried no `Access-Control-Allow-Origin` and the
browser refused to read it. Any 500 looked identical to a network outage from
the screen. A global handler now turns an unhandled exception into an ordinary
JSON response, which the middleware then decorates.

**2026-09-18 — the treasury collects, and the sponsor sets a pace.** Two gaps
between what the design promised and what the code did.

The treasury's 20% was computed on every drip, returned in the API response
and credited to nobody. That was worse than an omission: the root carried only
the users' 80%, so `committed` grew by 80 while the appchain debited 100, and
`withdraw_surplus` — which reads surplus as whatever the vault holds above
`committed - paid` — let the partner take the difference back. The share meant
to fund continuity was returned to the partner who was supposed to pay it. The
treasury is now an ordinary recipient: `campaign_budget.treasury_owed`
accumulates it and one leaf per batch pays it, to the wallet in
`SETTLEMENT_TREASURY_SOLANA`, in the partner's token because that share is
staked rather than sold. With the leaf inside, the on-chain `committed` and the
off-chain `spent_total` agree for the first time.

The ratio stays in the sequencer rather than the program, deliberately: it is a
product number that may vary, and compiling it in would make every adjustment
an upgrade of the deployed code. If it should ever be fixed, the place for it
is a `user_share_bps` on the Campaign, set by the sponsor — by whoever put the
money in — and checked at publication.

The monthly cap was a SQLite row only this server could see, so a compromised
sequencer could publish one root draining the whole vault and the reserve check
would pass, because the vault did cover it. The Campaign now carries a period
ceiling the **sponsor** sets at `create_campaign`: `period_cap` over a rolling
`period_len`, zero on either meaning no ceiling. It is a rolling window and not
a calendar month because the program has a clock, not a calendar. It bounds the
blast radius to one period, which the sponsor can then stop with
`close_campaign` — already theirs, and it blocks new roots without touching
what is already promised.

The ceiling is a backstop, not the distribution policy: it must sit at or above
the sequencer's own monthly cap with rollover included, because a ceiling set
below the policy refuses an honest root, and a refused root pays nobody in the
batch.

**2026-09-18 — one bit instead of one account per withdrawal.** A withdrawal
used to create a `ClaimReceipt` PDA, and that account existing was the record
that the leaf had been paid. It cost 0.001118 SOL in rent, charged to the
relayer — on a network whose premise is claims worth fractions of a cent, the
receipt for a payment cost more than the payment, and a batch of ten thousand
leaves needed 11.18 SOL. `RewardRoot` now carries one bit per leaf, sized from
`leaf_count` when the root is published: the same batch costs 0.0070 SOL. The
withdrawal carries one account fewer, and the sequencer reads one account per
batch rather than one per leaf. The bitmap is what caps a batch at
`MAX_LEAVES_PER_BATCH` (8192, or 1024 bytes, inside the 10240-byte limit on an
account created through a CPI), which in turn caps a proof at 13 levels. A
busier campaign closes more batches rather than larger ones.

**2026-09-16 — the receipt check.** The relayer asks whether a leaf's receipt
account exists before signing, so a reward already collected is refused without
paying for the rejection, and `GET /api/solana/proof/{address}` carries a
`claimed` flag the screen uses. An unreachable RPC is now a 503 with a reason
rather than a stack trace.

**2026-09-16 — the relayer.** `POST /api/solana/relay/prepare` and
`/submit` let a user withdraw holding no SOL, with the sequencer signing as fee
payer for a transaction it built and verified. Campaigns are now registered in
`settlement_campaigns` with their sponsor and mint, which is what a withdrawal
needs to be built and what lets one sequencer serve more than one partner. The
IDL is committed at `faucetchain/idl/faucetchain.json` and rewritten by every
build, so clients encode against the program that was actually compiled.

**2026-09-16 — the Solana settlement layer.** Campaign vaults, reward roots and
Merkle-proof withdrawals on Solana; the appchain keeps distribution. Added
`withdraw_surplus` and `close_campaign` so funding a campaign is not a one-way
door. Batches now freeze the recipient wallet at close, after a relink was found
to cut a user off from a reward a published root already owed them. Build target
settled on SBPF v3 after Agave 4 refused a v0 binary at deploy.

**2026-09-15 — pre-hackathon hardening.** Server-side claim amounts, hourly
quota enforcement, difficulty that rises with quota use, an IP cap on wallets,
signed micro-claim withdrawals. The gambling DApp was removed from the product.
The EVM contracts moved to `legacy/`.
