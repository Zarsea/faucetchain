# FaucetChain

**Micro-distribution that settles on Solana.**

Version 2.2 · revised 9 November 2026 · supersedes version 2.1 of 7 October 2026

Portuguese translation: [`FaucetChain_Master_WhitePaper.pt-BR.md`](FaucetChain_Master_WhitePaper.pt-BR.md).
Where the two disagree, this one is the reference.

**Abstract.** A faucet pays amounts too small to carry a transaction fee, so
faucet platforms keep balances in a private ledger and pay when the operator
decides, and nothing about that promise can be checked. We propose separating
distribution from custody. Claims are recorded on an appchain, where an action
costs nothing and is paced by a proof of work computed in the browser and by a
fixed hourly quota. The money stays on Solana, in a vault whose authority is the
campaign itself. Periodically, what users have earned is hashed into a Merkle
tree and only the 32-byte root is published; the program refuses a root the
vault cannot cover, and pays a leaf once, to the key it was computed from. A
user withdraws with an inclusion proof and a relayer pays the fee, so nobody
needs to hold SOL to collect. An existing Web2 faucet joins with one HTTP call
made after its own payout, and keeps working if this network is offline. The
system runs on Solana devnet with test tokens, and this paper separates what is
built from what is only designed.

> **Status.** Everything described here runs on Solana **devnet**, with test
> tokens. Nothing in this paper is listed, sold or redeemable for money, and
> section 17 says what this document is not.

---

## 1. Introduction

Faucets pay people tiny amounts for small actions. The economics only work if
each payout costs almost nothing to make, which is why every large faucet
platform ends up as a private ledger: an internal balance you are told you have,
paid out when and if the operator decides.

That arrangement has one failure mode, and it is the only one that matters. A
user can earn for weeks and discover at withdrawal that the money was never
there. No amount of uptime or good intent fixes it, because nothing about the
promise was ever checkable.

FaucetChain splits the problem in two.

| | The appchain | The Solana program |
| --- | --- | --- |
| Handles | thousands of tiny claims an hour | custody of the budget and every payout |
| Cost per action | none | one transaction, paid by a relayer |
| Can be wrong about | who earned what | nothing it was not shown a proof for |

Distribution stays fast and free where it has to be. Custody moves to a public
chain [4] where anyone can check it. The only thing that crosses between them is a
32-byte Merkle root.

![The two layers and the root that crosses between them](public/whitepaper/fig1-layers.svg)

*Figure 1. Distribution happens on the appchain and custody stays on Solana.
Only the root crosses.*

Partner funds never traverse a bridge. They enter a campaign vault on Solana and
leave it to users. There is no wrapped asset, no custodian in the middle, and no
message that mints anything if forged.

---

## 2. Proof of Claim

Blocks are not mined by burning electricity or by the largest stake. They are
produced by distribution actually happening.

A claim requires the browser to solve a small keccak puzzle before the server
will record it, the idea Hashcash applied to email [3]. That does three things: it costs a real fraction of a second per
claim, it makes automated farming cost the same as human use, and it ties block
production to the thing the network exists to do.

The difficulty is not fixed. It rises as the hourly quota is consumed, so the
cheapest claims of the hour go to whoever arrives first, and the last ones cost
the most work. A second limit caps how many distinct wallets one IP address can
claim to in an hour.

Neither of these is a deterrent in theory. Both are enforced in code and covered
by tests that fail if the limit stops working.

---

## 3. The hourly quota

The network releases at most **2,000 $CLAIM per hour** across every faucet
connected to it. When that is exhausted, claiming pauses until the next hour
begins.

The purpose is inflation control and bot resistance: a hard ceiling means a
botnet cannot drain a day's emission in ten minutes, and it makes the cost of
attacking the network scale with time rather than with hardware.

The two other things that emit $CLAIM follow the same rule: a fixed pool, split
among whoever takes part, never a rate. Nodes that stay online share **1,695
$CLAIM per hourly epoch**, weighted by uptime. $CLAIM locked on the appchain
shares **200 $CLAIM per hour**, weighted by deposit and lock tier. Locking more
does not mint more; it dilutes the other lockers. Each payment is clamped by
what is left of the pool, of the hour and of the supply.

The previous version of this paper described the pause as manufacturing
scarcity and urgency for users. That was a bad reason and it has been dropped.
The limit exists to make the emission schedule predictable and the network
expensive to farm, not to pressure anyone into claiming faster.

---

## 4. $CLAIM

- **Fixed supply: 99,000,000.** No mechanism mints beyond it.
- **No gas for users.** Claiming and receiving cost nothing on the appchain.
  Withdrawing to Solana costs a transaction fee, and a relayer pays it — a user
  holding zero SOL can still collect.
- **Burning is opt-in.** No fee is destroyed automatically. Deflation by decree
  shrinks the volume a distribution network depends on, so any burn is a
  deliberate act, not a side effect of using the system.
- **It is a testnet token.** $CLAIM lives on the appchain ledger. It is not
  listed anywhere, cannot be sold, and is not money.

### What is not decided

Two things a reader expects in this section are absent because they have not
been decided, and a number written here would be read as a commitment.

**Allocation.** The cap is fixed; how it divides among community, treasury, team
and liquidity is not. A 30/30/20/20 chart has appeared on the product's
Tokenomics page. No document stands behind it, it was never adopted as policy,
and it commits nobody until this paper says otherwise. There is no vesting
schedule because there is no allocation to vest. Genesis distribution is
specification, not behaviour.

**Emission after the cap.** There is no halving and no decay. At today's
constant pools the cap would be reached in roughly seven years, and on that day
issuance simply stops. Two answers are on the table: a decay on the hourly
ceiling so emission tapers instead of stopping, or treasury yield (section 8)
taking over as issuance falls. The second fits what is already built. Neither
has been chosen, and choosing is a gate before mainnet, not after it.

---

## 5. Settlement on Solana

This is the part that turns a promise into something checkable.

**A campaign** is opened by a partner who wants to distribute tokens. It records
the sponsor, the operator allowed to publish roots, the mint, and running
totals. Its vault is a token account whose authority is the campaign itself —
not a key anyone holds. Campaigns take classic SPL mints only; the program
refuses anything else when the campaign is created, and the appchain refuses to
register a campaign whose mint the chain does not know.

**Funding** moves the partner's tokens into that vault. From that moment what
the campaign owes and what it holds are both public.

**A click draws the budget.** Each claim on an enrolled faucet draws from the
campaign at a rate the network computes from the budget left in the month and
the people sharing it. **80% of every drip is the user's and 20% is the
treasury's.**

**A batch** closes periodically. Every reward earned since the last batch by a
user who has linked a Solana wallet goes into one Merkle tree [2], summed per
recipient, and only the root is published on-chain. The treasury's accrued share
enters the same tree as a leaf of its own.

![A Merkle tree of four leaves with the inclusion proof of one of them](public/whitepaper/fig2-merkle.svg)

*Figure 2. A batch of four leaves. To collect leaf 2 a user presents its two
shaded siblings; the program recomputes the path and compares it with the
published root, the same check a Bitcoin light client makes for a transaction
[1].*

The 80/20 therefore holds per click, not per batch. A user's rewards wait for a
linked wallet while the treasury's share accrues per campaign, so one batch can
land far from the ratio: batch 22 is 76/24 and batch 24 is 49/51. Both are
correct, and both can be read on chain.

**Proof of reserve is enforced, not reported.** The program refuses a new root
unless the vault still covers everything already promised plus everything the
new root adds:

```
vault.amount >= committed - paid + total_amount
```

A sequencer that has over-promised cannot publish. The check runs on Solana, so
it does not depend on the sequencer being honest or even being online.

**A withdrawal** proves one leaf belongs to a published root. The program does
not accept a leaf; it computes one from the signer, the amount and the index, so
a key can only ever reach its own leaf. That is why a user cannot touch the
treasury's share in the same batch, and why our own backend cannot either. Each
leaf owns one bit in its root's bitmap, set on payment, so a second attempt
fails on chain rather than on a database lookup. The fee payer is a separate
signer from the recipient, which is what lets the relayer cover both the fee and
the account rent.

**What a withdrawal costs.** Measured, not estimated: the first time a wallet
receives a given token the relayer pays 1,488,440 lamports of rent for the token
account plus the transaction fee, about 1.5 million lamports in all. The rent is
once per person per token; every later withdrawal costs the fee alone. So the
subsidy scales with new wallets, not with clicks, and it is the number a
campaign's withdrawal minimum has to clear. A campaign sets that minimum when it
is opened.

**What the operator cannot do:** withdraw from a vault, pay more than the vault
covers, pay the same leaf twice, change a published root, or touch a campaign it
does not operate. The sponsor cannot do those either, and cannot take back a
token already inside a published root.

If the appchain database is lost tomorrow, every root already on Solana still
pays exactly what it promised, to exactly the wallets it was built for.

---

## 6. Connecting a Web2 faucet

A faucet, as it exists today, is a website with a database. Its users log in
with an email, its balances are rows, and it pays through a rail it already
chose, FaucetPay or a direct transfer. It has no wallet infrastructure and no
reason to acquire one. An integration that asks it to change any of that will
not be adopted, so this one asks for a single HTTP call and nothing else.

**Three parties, two pockets.** A *sponsor* has a token and wants it in many
hands. A *faucet* has the hands. A *user* clicks. The faucet goes on paying its
own reward from its own pocket, exactly as before; the campaign reward comes
from the sponsor's vault on Solana. They are separate debts owed by separate
parties, and a screen that adds the two numbers together is wrong.

| | Paid from | Settles on | Owed by |
| --- | --- | --- | --- |
| The faucet's own reward | the faucet's wallet | the rail it already uses | the faucet |
| The campaign reward | the campaign vault | Solana, in a batch | the sponsor |

![The path of one click, from the faucet to the user's wallet](public/whitepaper/fig3-click.svg)

*Figure 3. The path of one click. The faucet's own payout happens before
FaucetChain is called, and the call is allowed to fail.*

**Register.** The operator registers the faucet once and receives an API key.
The key is shown once and the server keeps only its SHA-256, so reading our
database does not hand over the right to distribute in a faucet's name.

**Be enrolled.** A campaign declares which faucets it pays through. Enrolment
is the campaign's decision, never the faucet's: a faucet cannot opt itself into
somebody else's budget. Today the network operator records it on the sponsor's
behalf.

**One call per claim.** After the faucet has committed its own payout, its
server sends:

```
POST /api/faucethub/microclaim
X-Api-Key: fch_...

{ "user_wallet": "<the user's Solana address>", "amount": 1.0 }
```

Two rules are not negotiable, and both are about whose uptime a payout depends
on. The call is made *after* the faucet's own commit, so a payout never waits on
us. And its failure is swallowed: a short timeout, a line in a log, and the user
is paid regardless. The pilot faucet was tested by pointing it at a dead
address; the claim was credited in 421 ms and answered with an empty FaucetChain
field ([`integration/README.md`](integration/README.md)), and
`test_partner_survives_outage.py` keeps that true.

**Identity is a public key and nothing else.** The faucet sends the user's
Solana address. The appchain account is derived from it, the last 20 bytes of
keccak256 over the public key, and credited. When that person later signs in
with the same wallet they land in that account with the rewards already in it.
No user list, no email and no account-linking step is exchanged, and the
derivation is done on our side so that a faucet on shared PHP hosting needs
neither keccak nor base58.

**The answer says what happened, including nothing.** The response lists every
campaign that paid the click and, separately, every enrolled campaign that did
not, each with a reason a program can switch on: no budget yet, window closed,
budget spent, this month's allowance spent, or a rate that rounds to zero.
Before that second list existed, a campaign too small to express one click paid
nobody in silence. Each paid entry is also marked `vault` or `deferred`: funded
now, or a record of work that a project will settle at mainnet. The two must not
be drawn the same way.

**What the click also does.** The same call credits $CLAIM, the amount the
faucet sent, against that faucet's own escrow. Since 6 November 2026 the credit
is refused unless the escrow covers what the faucet's users can still withdraw
plus the new claim. A user may claim once every five minutes per faucet, and the
`429` that enforces it is not a failure.

**What the faucet keeps, and what its key cannot do.** It keeps its users, its
payouts and custody of its own money. Its API key says which faucet is calling.
A leaked key can spend that faucet's escrow on claims until it is rotated; it
cannot reach a user's balance, because spending one needs that user's signature
over the faucet, the wallet, the item and the amount.

---

## 7. How a click is priced

A sponsor does not set a reward per click. It sets a budget, a monthly cap and a
window, and the network turns those into a rate that moves with the number of
people sharing it. A budget dropped at once rewards whoever is fastest; a budget
that drips rewards whoever shows up.

For each enrolled campaign, at each click:

```
allowance = min(budget left, monthly cap + rollover)
month     = allowance - spent this month
expected  = max(active users, 30) x 288 x participation
gross     = floor((month / days left in the month) / expected)
user      = floor(gross x 80 / 100)
treasury  = gross - user
```

*Active users* are the distinct accounts the campaign paid in the last 24 hours.
*288* is the most one person can claim in a day, at one claim every five
minutes. *Participation* is the fraction of those possible claims that people
actually made the day before, measured per campaign, with 0.10 assumed on a
campaign's first day. Amounts are integers in the token's smallest unit; money
is never a float.

Three rules carry the design.

**The floor.** The rate is never computed against fewer than 30 users, however
few are there. Without it a new faucet with five users would hand each of them a
fifth of the month, which is ruinous for the sponsor and a magnet for anyone
farming an empty faucet.

**The rollover.** What a month does not spend is added to the next. A budget
that expires pushes an operator to inflate clicks on the last day; one that
accumulates does not.

**The ceiling is checked when the reward is credited, not when it is paid.** The
program refuses a root the vault cannot cover, and a refused root pays nobody,
including everyone who clicked honestly. So a drip never exceeds what the month
still holds.

A worked case, with a cap of 10,000 tokens a month, a 30-day month and 10%
participation. These are the figures pinned by the self-check in
[`distribution.py`](distribution.py), which fails if the engine drifts from
them.

| Month | Users | Available | Gross per click | What decides it |
| --- | --- | --- | --- | --- |
| 1 | 5 | 10,000 | 0.3858 | The floor of 30. About 8,333 is left and rolls over |
| 2 | 300 | 18,333 | 0.0707 | The real count, over a month enlarged by the rollover |
| 3 | 1,000 | 10,000 | 0.0116 | The real count. More people, smaller drip |

**Between the credit and the wallet.** A credited reward is a row on the
appchain until a batch closes (Figure 3). Only rewards whose owner has linked a
Solana wallet enter a batch; the others wait, and are not lost. At one count
that was 48 of 86 people who had earned campaign tokens
([`skills/faucetchain/SKILL.md`](skills/faucetchain/SKILL.md)), which is why a
faucet should ask for the wallet before the first click and not after. Within a
batch, rewards are summed per recipient and sorted by address, the treasury's
accrued share is added as one more leaf, and the root goes to Solana, where
section 5 takes over. A campaign's withdrawal minimum applies at the end.

**What is wrong with these numbers on purpose.** The floors are set low for a
devnet demonstration. With them, one person clicking 288 times on a campaign
nobody else uses, with traffic thin enough to hold participation at its minimum
of 0.01, takes 2.67 times a whole day's allowance. The figure is pinned in the
same self-check so that it cannot move unnoticed, and raising both floors is a
gate in [`BEFORE_MAINNET.md`](BEFORE_MAINNET.md).

---

## 8. How FaucetChain pays for itself

A faucet needs a revenue source or it is a countdown to insolvency. Most either
sell advertising or sell the user's attention to someone worse.

FaucetChain stakes its own treasury.

The treasury's capital is the 20% share of every drip settled through a
campaign, collected as a leaf like anyone else's. It earns only on value that
actually settled. The treasury stakes that capital on proof-of-stake protocols,
beginning with those reachable on Solana. The yield is the network's revenue.
Part returns to the treasury to grow the base; part funds the rewards users
claim.

Three things about this are deliberate:

**The capital is the company's.** Users do not deposit and hold no position in
it. They cannot lose anything, because they never had anything at risk. What
they interact with is a faucet — they claim, and they are paid.

**The risk sits with whoever chose it.** Staking carries slashing and price
risk. That belongs to the treasury that decided to take it, not to someone who
came to collect a fraction of a cent.

**It is revenue, not a promise of return.** Nothing here offers users a yield,
an APY, or a share of anything. The yield funds a budget. The budget funds
rewards. A user sees rewards.

Solana is the starting point because settlement already lives there. Extending
to other protocols is a later question, and an honest one: it adds operational
risk before it adds revenue.

The split is built and enforced by the vault. Treasury staking is a stated
model, not an operation, and there is no revenue today.

---

## 9. What a user is paid in

Because settlement identifies a campaign by its mint, paying in different assets
is not an extra system — it is another campaign. Eight campaigns exist on devnet
today, each with its own mint and its own vault.

The intent is to let a user choose: **$CLAIM**, when reserves cover it, or **the
asset the treasury actually staked to earn the reward**. Someone who wants
exposure to the network takes $CLAIM. Someone who wants something liquid takes
the staked asset.

The choice is designed, not built. It is named here because it shapes the
settlement layer that is built, and because a paper that omitted it would be
describing half a system.

---

## 10. Sentinel

Anything that pays for clicks attracts scripts. Sentinel watches claim timing,
address clustering and per-IP behaviour, and scores accounts that look
automated.

It is a filter, not a gate. The limits that actually hold — the quota, the
difficulty curve, the IP cap, and on Solana the reserve check and the bit each
leaf owns in its root — are arithmetic, and hold whether or not a model classifies correctly.
Sentinel reduces load on those limits; it is not what makes them safe.

---

## 11. Applications

The testnet at [faucetchain.com.br](https://www.faucetchain.com.br) is one site
with several applications behind its *Dapps* button. They are listed here with
their state, because three of the six cards on that screen are announcements and
not software.

| Application | What it does | State |
| --- | --- | --- |
| **FaucetHub** | The registry of connected faucets, what each holds in escrow against what it owes its users, and the console where an operator manages a key | Live |
| **CyberDrip Terminal** | The network's own faucet: a claim page with missions and a ranking. It uses the same micro-claim path a partner uses, with Proof of Claim in the browser in place of an API key | Live |
| **Connect Your Faucet** | Where an operator starts: registration and the integration steps of section 12 | Live |
| **FaucetSwap DEX** | A native exchange | A card only. Not built |
| **ClaimNFTs** | A marketplace for collectibles | A card only. Not built |
| **Retro Drip** | A second faucet, built around arcade games | Planned. Not built |

Around these sit the screens that read the system and add nothing to it: the
block explorer, the settlement ledger read from Solana, the page where a user
links a wallet and collects, the vault for locking $CLAIM, the node hub and
Sentinel. One application lives outside the site, faucethunter.net, the pilot
faucet of section 13.

**What an application is here** is narrower than the word suggests. There are no
user-deployed contracts on the appchain. An application is a site that calls the
API with a faucet key, and whose users hold balances the network accounts for.
It can credit a claim; let a user spend a balance in its shop, with that user's
signature and an idempotency key so that a retry never charges twice; refund by
the key of the purchase; and receive signed webhooks when a withdrawal settles
or fails and when its reserve runs low. Anything that needs custody is a
campaign on Solana, not an application.

**A note on vocabulary.** Inside the interface "L1" means the appchain and "L2"
means a faucet running on top of it. Neither is Solana. This paper avoids both
terms for that reason, and the interface has not caught up.

---

## 12. A manual for developers

This section is enough to build against the network. The full reference, with
examples in four languages, is
[`FaucetHub_Integration_Guide.md`](FaucetHub_Integration_Guide.md), and the live
list of routes is at `/docs` on the testnet. The base URL is
`https://www.faucetchain.com.br`: a public testnet that settles on Solana
devnet. Say so to your users.

### Who a request is from

| Credential | What it proves | Used for |
| --- | --- | --- |
| `X-Api-Key` | which faucet is calling | crediting a claim, a shop spend, a refund |
| A wallet signature or `X-Session-Token` | which user is acting | linking a wallet, withdrawing, rotating a key |
| `X-Operator-Token` | the network operator | registering a campaign, its budget and its faucets; closing a batch |
| None | nothing | balances, history, the ledger, proofs, proof of reserve |

A route that takes no credential still answers from the real ledger. That is
deliberate: what this network claims can be checked from outside it.

### If you run a faucet

Register once, and store the key as a secret on your server. The wallet itself signs the registration (EIP-191), because the key pays out from its balance. The simplest way is the Connect your faucet screen. By hand, sign the sentence that starts `FaucetChain: register this wallet as a faucet` (built by `faucet_register_message` in settlement.py) and send `signature` and `sig_timestamp`.

```
curl -X POST https://www.faucetchain.com.br/api/faucethub/register \
  -H "Content-Type: application/json" \
  -d '{"name":"My Faucet","wallet_address":"0x...","site_url":"https://myfaucet.example",
       "signature":"0x...","sig_timestamp":1789618329}'
```

Then one call per claim, from your server, after your own commit, with a short
timeout and inside its own error handler.

```
curl -m 4 -X POST https://www.faucetchain.com.br/api/faucethub/microclaim \
  -H "X-Api-Key: $FAUCETCHAIN_KEY" -H "Content-Type: application/json" \
  -d '{"user_wallet":"<Solana address>","amount":1.0}'
```

Send `"campaigns": false` for a click that should pay $CLAIM and touch no
sponsor's budget, or `"campaign_id": n` for a click that pays one campaign and
no $CLAIM. Leaving both out is the normal case.

Reading a user's balance needs no key:

```
curl https://www.faucetchain.com.br/api/faucethub/microclaim/balance/<address>
```

What breaks real integrations, from having broken ours:

- **Call from your server, not from the browser.** The key must never reach a
  browser, and the API accepts cross-origin requests from an allowlist only. A
  blocked preflight looks to JavaScript exactly like the server being down.
- **A user with no linked Solana wallet cannot collect.** Ask for the wallet
  before the first click.
- **An empty `campaigns` is not an error.** Read `campaigns_skipped` and show a
  sponsor the reason.
- **`429` is the cooldown, `402` is your escrow, `401` is your key.** Show the
  `detail` string the API returns; it says what to do.
- **Take us offline on purpose before you go live.** If your faucet stops paying
  when this one does, the integration is wrong.

### If you build the user's side

A withdrawal is three steps, and none of them needs the user to hold SOL.

- `POST /api/solana/link` binds the account to a Solana wallet. It takes a
  signature from that wallet; an address alone is not enough.
- `GET /api/solana/proof/{address}` returns one proof for each batch the user is
  in.
- `POST /api/solana/relay/prepare` returns the transaction, the user signs it,
  and `POST /api/solana/relay/submit` has the relayer sign as fee payer and send
  it. The relayer signs only the transaction it built.

Nothing obliges a user to pass through the relayer. Any wallet holding SOL can
call `claim_reward` on the program directly, and the leaf it must match is
public:

```
leaf   = keccak256(recipient (32 bytes) || amount (u64 LE) || index (u32 LE))
parent = keccak256(left || right), the side given by the index bit
```

[`settlement.py`](settlement.py) is the reference implementation, and running
it executes its own checks. Proofs are limited to 120 requests an hour per IP
address and relayed withdrawals to 12 an hour per account.

### If you sponsor a campaign

Open the campaign on Solana with `create_campaign`, naming a classic SPL mint,
and move the budget into its vault with `fund_campaign`. The operator then
registers the campaign on the appchain, which asks the chain whether the mint
exists, and records its budget: the total, the monthly cap, an optional end
date, the withdrawal minimum, and whether it is funded now or deferred. Last, it
enrols the faucets the campaign wants to appear on. Registration is reviewed and
done by the operator today; there is no self-service. What no published root has
promised can be taken back with `withdraw_surplus`, and a campaign that has paid
everything can be closed with `close_campaign`.

### Checking us

| Route | What it answers |
| --- | --- |
| `GET /api/solana/ledger/{campaign_id}` | What Solana says a campaign holds, has committed and has paid |
| `GET /api/solana/batches` | Every batch, its root and its total |
| `GET /api/solana/relayer` | What the subsidy has cost and how many new wallets it still covers |
| `GET /api/faucethub/proof-of-reserve` | What every faucet holds in escrow against what it owes |
| `GET /api/faucethub/microclaim/history/{address}` | Every event behind a balance |

[`verify_published_roots.py`](verify_published_roots.py) counts roots by the
accounts on chain and exits non-zero when the database claims more.

### Running it yourself

```
pip install fastapi uvicorn eth-account eth-hash pycryptodome solders requests
python api_server.py          # the appchain and its API, on :8000, docs at /docs
npm install && npm run dev    # the explorer
cd faucetchain && cargo test -p faucetchain   # the program, end to end on LiteSVM
```

[`README.md`](README.md) has the full payout against a local validator. For an
AI coding agent, [`skills/faucetchain/`](skills/faucetchain/) carries the same
integration as a skill, with a `check.py` that asserts its promises against the
running API.

---

## 13. What exists, and what does not

The distinction matters more than the roadmap, so it comes first.

**Working and covered by tests**

- Proof of Claim with rising difficulty, the hourly quota, and the per-IP wallet cap
- The Solana program: campaigns, funding, root publication with the reserve
  check, Merkle-proof withdrawal, one bit per leaf against replay, surplus
  return, campaign closing
- The relayer: a user with zero SOL withdraws; the relayer signs only a
  transaction it built and verified byte for byte, and refuses five distinct
  tampering attempts. It reports its own spend and raises an alarm when the
  balance stops covering new recipients
- Linking a Solana wallet, which requires a signature from that wallet, not just
  its address
- A settlement ledger read from Solana rather than from the sequencer
- The whole flow end to end against a running program, nothing mocked
- Session authentication for custodial accounts. Knowing the address used to be
  enough to spend from it and to repoint where its rewards are paid; it is not
  any more, and there is no fallback to address-only
- Rate limits on the relayer and on the proof endpoint
- Campaign registration that asks the chain whether the mint exists, and a
  retired campaign that can no longer pay
- Fixed-pool emission for nodes and for locked $CLAIM, counted against the cap

**On devnet, read from the chain on 9 November 2026**

| | |
| --- | --- |
| Live testnet | [faucetchain.com.br](https://www.faucetchain.com.br) |
| Program | [`64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm`](https://explorer.solana.com/address/64LW8DZcrttzaZ5RTTxAytfCGdb3QvDeTq5pUY7WBqSm?cluster=devnet) |
| Merkle roots on chain | 14, across 8 campaigns |
| Settlement batches built | 29 |
| Withdrawals paid by the relayer | 8, to 3 wallets receiving a token for the first time |
| Collected by users | 3,135.993769 FHR and 801.896613 FWLT |
| Relayer spend | 5,145,320 lamports, of which 4,465,320 is rent |

The other fifteen batches will never pay, and that is said here rather than left
to be found. They belong to campaigns registered against mints that never
existed on chain, from the period when registration checked only that an address
was well formed. Those campaigns are retired; the balances credited under them
have no vault behind them.

Roots are counted by the account each one creates, not by rows in our database:
[`verify_published_roots.py`](verify_published_roots.py) exits non-zero when
the database claims more than the chain holds. Each campaign's ledger can be
read without logging in, at `/api/solana/ledger/{campaign_id}`.

**Running outside a test, and how small that is**

One faucet is connected in production, and it is ours. faucethunter.net was
built by the same person who wrote this chain: it is a pilot, not a third party
that chose to integrate, and no external faucet has integrated yet. We built
both sides because nobody connects a settlement layer that has not settled
anything. Converting faucets we do not own is the work ahead, and it is the
honest measure of whether this works.

With that said: faucethunter.net opened for testing in early September 2026. In
early October it had **five registered users** and had paid **more than 75
claims** to them. It sends each claim to this chain over one HTTP call made
after its own commit.

Two things have to be said about those 75, in this order.

**They were paid by the faucet, not by us.** FaucetHunter pays its users
through FaucetPay, its own rail; our FaucetPay integration proves an identity
and moves no money. So the 75 are evidence that a real operator runs a real
faucet and really pays — not evidence that FaucetChain distributed anything.
Counting them as ours would be the easiest claim in this paper to puncture.

**Five users is small, and the number is the point.** What it demonstrates is
the integration cost: a working faucet added this chain with one call, kept its
own payouts, kept custody of its own money, and stays up if we go down
(`test_partner_survives_outage.py`). That argument does not need scale to be
true, and scale would not make it truer.

What this does not yet show is demand from anyone outside the team. No faucet
operator beyond this one has asked for it. That is the honest state, and it is
the next milestone rather than a gap in the design.

**Designed, not built**

- Treasury staking as an automated operation — today it is a stated model
- The payout choice between $CLAIM and the staked asset
- A public SDK for partner faucets
- Expiry for rewards nobody ever claims
- The $CLAIM allocation and the emission schedule after the cap (section 4)
- The exchange, the collectibles marketplace and the second faucet listed in
  section 11

**Known limits, stated because they are real**

- One sequencer closes batches, and today it does so by hand. It cannot steal —
  the program stops that — but it can stall.
- Nodes are paid for uptime, not for work. The sealer election decides who
  seals a block of claims; it does not yet decide who closes a settlement batch
  or publishes its root, which is the one thing that carries value.
- The program's upgrade authority is a single key held by the team. Whoever
  holds it can replace the deployed code, including the checks that guard the
  vault. It moves to a multisig or is revoked before any real value is involved.
- The Merkle tree has no domain separation between a leaf and an internal node.
  It is not exploitable, because the program computes the leaf instead of
  accepting one, but the safety lives in that one instruction. The fix changes
  every root, so it belongs to the mainnet migration.
- The distribution parameters are deliberately generous for a devnet
  demonstration and are wrong for real money.
  [`BEFORE_MAINNET.md`](BEFORE_MAINNET.md) lists each one.

---

## 14. Roadmap

**Done** — Proof of Claim and the hourly economy; the appchain, its API and
explorer; anti-Sybil; the Solana settlement program with vaults, roots, proofs,
replay protection and the relayer; the ledger read from chain; devnet deployment
and a public testnet; a live pilot faucet whose clicks reach a wallet; session
authentication for custodial accounts; rate limits on the relayer and the proof
endpoint; fixed-pool emission.

**Next** — a second faucet operator outside the team; a partner SDK; batches
closed without an operator's hand.

**Before mainnet** — everything in [`BEFORE_MAINNET.md`](BEFORE_MAINNET.md); the
allocation and the emission schedule; the upgrade authority off a single key; an
independent review of the Solana program.

**After that** — treasury staking as an operation rather than a model; the
payout choice; unclaimed-reward expiry; more than one sequencer.

**Later** — staking beyond Solana; governance over treasury parameters; opening
faucet registration without review.

Dates are deliberately absent. The previous version of this paper marked
Solidity contracts as complete that were never deployed, which is the specific
mistake this section exists to avoid.

---

## 15. What was true before, and is not now

FaucetChain began as a single EVM appchain with Solidity contracts. Those
contracts are archived in [`legacy/evm/`](legacy/evm/); they compile, the
backend never called them, and they were never deployed to a public network.
Notes from that period are in [`legacy/docs/`](legacy/docs/).

The earlier paper described that EVM design as the architecture and listed an
Ethereum bridge as the plan. Settlement is on Solana now, and there is no
bridge: value does not cross a chain boundary, only a 32-byte root does.

A second correction, from October and about this project's own numbers. The
sequencer's database recorded nineteen published roots. Five existed. Fourteen
batches carried a signature for a transaction that was never sent, and every
screen and document that cited the count repeated it.

Asking Solana for the transaction is not what settled it: devnet prunes
transaction history, so a signature that returns nothing proves nothing either
way. What settles it is the account. Publishing a root creates one, and accounts
are not pruned. The fourteen roots in section 13 are counted that way.

A third, also from October. The supply cap was a label rather than a ceiling:
locking $CLAIM paid a rate per position, the yield was minted on unstake, and
nothing counted it against the 99,000,000. No exploit was needed, only the
intended use, compounding. Staking now pays from a fixed hourly pool that is
counted like every other emission, and what had been paid before was added to
the count.

A fourth, smaller. Version 2.1 said a withdrawal creates a receipt account per
leaf. The program had already moved to one bit per leaf in the root's bitmap,
and section 5 now says so. The same version listed Token-2022 mints as an open
risk while the program was already refusing them.

The paper records these for the same reason it records the Solidity contracts: a
number nobody checked is the failure mode this whole design exists to remove,
and it is worth saying out loud that it happened here too.

[`PRIOR_WORK.md`](PRIOR_WORK.md) records precisely what predates the Crypto
World's Fair hackathon and what was built during it.
[`ARCHITECTURE.md`](ARCHITECTURE.md) is the working document of record and is
updated whenever the infrastructure changes; where it and this paper disagree,
it is the one that is current.

---

## 16. Conclusion

We have described a way to pay amounts too small for a chain without asking
anyone to trust a private ledger. Claims are recorded where an action costs
nothing, paced by a proof of work and an hourly quota. Custody never leaves
Solana: a vault no key controls, a root the program refuses when the vault
cannot cover it, and a leaf that pays once, to the key it was computed from. A
faucet joins with one call that is allowed to fail, and a user collects without
holding SOL.

What the design does not yet have is the thing no design supplies: an operator
outside the team who chose it. Every number in this paper is small, and each one
can be read from a public chain by someone who does not believe us. That is the
property the system exists to provide, and the standard this paper asks to be
held to.

---

## 17. What this document is not

It is not an offer or a solicitation to buy, sell or hold anything. $CLAIM and
every campaign token named here are test tokens on a test network with no
market and no price. Nothing in this paper promises a return, a listing, a
mainnet date or an allocation. It describes software as it stood on the date at
the top, and the repository at
[github.com/Zarsea/faucetchain](https://github.com/Zarsea/faucetchain) is the
only address for it.

---

## References

- [1] S. Nakamoto, "Bitcoin: A Peer-to-Peer Electronic Cash System", 2008.
- [2] R. C. Merkle, "Protocols for Public Key Cryptosystems", Proc. 1980 IEEE
  Symposium on Security and Privacy, 1980.
- [3] A. Back, "Hashcash: A Denial of Service Counter-Measure", 2002.
- [4] A. Yakovenko, "Solana: A New Architecture for a High Performance
  Blockchain", 2018.
