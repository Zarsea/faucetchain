"""
FaucetChain — client for the settlement program on Solana.

Everything that talks to the program goes through here. The IDL produced by the
build is the single source of the program id and of every instruction
discriminator, so an encoder here cannot drift from the program that was
actually compiled.

Argument encoding is Borsh. Every argument the program takes is fixed size, so
it is little-endian with no length prefix — except `proof`, a vector, which
carries a u32 count before its items.
"""

import base64
import json
import os
import time
from typing import List, Optional, Sequence

import requests
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.transaction import Transaction

_HERE = os.path.dirname(os.path.abspath(__file__))
# The committed copy first, the build output second: a fresh build overwrites
# the committed one, so they only differ when someone forgot to commit.
IDL_PATH = os.path.join(_HERE, "faucetchain", "idl", "faucetchain.json")
IDL_BUILD_PATH = os.path.join(_HERE, "faucetchain", "target", "idl", "faucetchain.json")

SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")
TOKEN_PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ASSOCIATED_TOKEN_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")

CAMPAIGN_SEED = b"campaign"
VAULT_SEED = b"vault"
ROOT_SEED = b"root"


# --------------------------------------------------------------------------
# IDL
# --------------------------------------------------------------------------


class ChainError(RuntimeError):
    """Something went wrong reading the IDL or talking to the chain.

    This module is a library before it is a script. It used to raise SystemExit,
    which reads well from a command line but derives from BaseException, so an
    ordinary `except Exception` does not catch it. In a web server that meant a
    handler written to degrade gracefully was bypassed, the request became an
    unhandled 500, and — since CORS headers are not applied to an unhandled
    error — the browser reported only "Failed to fetch". Scripts that want the
    old one-line exit turn this into SystemExit themselves.
    """


def load_idl(path: str = None) -> dict:
    for candidate in ([path] if path else [IDL_PATH, IDL_BUILD_PATH]):
        try:
            with open(candidate, encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            continue
    raise ChainError(f"IDL not found at {IDL_PATH}. Run scripts/build-program.sh first.")


def program_id(idl: dict) -> Pubkey:
    return Pubkey.from_string(idl["address"])


def discriminator(idl: dict, name: str) -> bytes:
    for instruction in idl["instructions"]:
        if instruction["name"] == name:
            return bytes(instruction["discriminator"])
    raise ChainError(f"Instruction {name} is not in the IDL")


# --------------------------------------------------------------------------
# Program addresses
# --------------------------------------------------------------------------


def campaign_pda(pid: Pubkey, sponsor: Pubkey, campaign_id: int) -> Pubkey:
    return Pubkey.find_program_address(
        [CAMPAIGN_SEED, bytes(sponsor), campaign_id.to_bytes(8, "little")], pid
    )[0]


def vault_pda(pid: Pubkey, campaign: Pubkey) -> Pubkey:
    return Pubkey.find_program_address([VAULT_SEED, bytes(campaign)], pid)[0]


def root_pda(pid: Pubkey, campaign: Pubkey, index: int) -> Pubkey:
    return Pubkey.find_program_address(
        [ROOT_SEED, bytes(campaign), index.to_bytes(4, "little")], pid
    )[0]


# A RewardRoot account, byte for byte: the Anchor discriminator, the fixed
# fields, then the four bytes Borsh spends on the bitmap length. The bits
# themselves start here, one per leaf, least significant bit first.
REWARD_ROOT_BITS_OFFSET = 8 + 32 + 4 + 32 + 8 + 8 + 4 + 8 + 4


def leaf_claimed(account_data: bytes, leaf_index: int) -> bool:
    """Whether that leaf has already been withdrawn, read from the root account.

    This used to be a question about whether a receipt account existed. One bit
    replaced that account, so the whole batch is now one read instead of one
    read per leaf.
    """
    byte = REWARD_ROOT_BITS_OFFSET + leaf_index // 8
    if byte >= len(account_data):
        return False      # outside the bitmap: the program refuses it anyway
    return bool(account_data[byte] & (1 << (leaf_index % 8)))


def associated_token_address(owner: Pubkey, mint: Pubkey) -> Pubkey:
    return Pubkey.find_program_address(
        [bytes(owner), bytes(TOKEN_PROGRAM), bytes(mint)], ASSOCIATED_TOKEN_PROGRAM
    )[0]


# --------------------------------------------------------------------------
# Instructions — account order follows the IDL
# --------------------------------------------------------------------------


def _ix(pid: Pubkey, metas: List[AccountMeta], data: bytes) -> Instruction:
    return Instruction(pid, data, metas)


# Thirty days. A rolling window, not a calendar month: the program has a clock,
# not a calendar.
PERIOD_30_DAYS = 30 * 24 * 60 * 60


def create_campaign(
    idl: dict, sponsor: Pubkey, mint: Pubkey, campaign_id: int, operator: Pubkey,
    period_cap: int = 0, period_len: int = 0
) -> Instruction:
    """Opens a campaign. `period_cap` and `period_len` are the sponsor's ceiling
    on how fast the budget may be promised; zero on either disables it.

    The ceiling must sit at or above the sequencer's own monthly cap, rollover
    included. It is a bound on the blast radius of a compromised sequencer, not
    the distribution policy, and a ceiling set below the policy refuses honest
    roots — which costs every user in the batch.
    """
    pid = program_id(idl)
    campaign = campaign_pda(pid, sponsor, campaign_id)
    metas = [
        AccountMeta(sponsor, True, True),
        AccountMeta(campaign, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(vault_pda(pid, campaign), False, True),
        AccountMeta(TOKEN_PROGRAM, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
    ]
    data = (
        discriminator(idl, "create_campaign")
        + campaign_id.to_bytes(8, "little")
        + bytes(operator)
        + period_cap.to_bytes(8, "little")
        + period_len.to_bytes(8, "little", signed=True)
    )
    return _ix(pid, metas, data)


def fund_campaign(
    idl: dict, sponsor: Pubkey, mint: Pubkey, sponsor_token_account: Pubkey,
    campaign_id: int, amount: int
) -> Instruction:
    pid = program_id(idl)
    campaign = campaign_pda(pid, sponsor, campaign_id)
    metas = [
        AccountMeta(sponsor, True, True),
        AccountMeta(campaign, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(sponsor_token_account, False, True),
        AccountMeta(vault_pda(pid, campaign), False, True),
        AccountMeta(TOKEN_PROGRAM, False, False),
    ]
    data = discriminator(idl, "fund_campaign") + amount.to_bytes(8, "little")
    return _ix(pid, metas, data)


def publish_root(
    idl: dict, operator: Pubkey, sponsor: Pubkey, campaign_id: int,
    index: int, root: bytes, total_amount: int, leaf_count: int
) -> Instruction:
    if len(root) != 32:
        raise ValueError("root must be 32 bytes")
    pid = program_id(idl)
    campaign = campaign_pda(pid, sponsor, campaign_id)
    metas = [
        AccountMeta(operator, True, True),
        AccountMeta(campaign, False, True),
        AccountMeta(root_pda(pid, campaign, index), False, True),
        AccountMeta(vault_pda(pid, campaign), False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
    ]
    data = (
        discriminator(idl, "publish_root")
        + index.to_bytes(4, "little")
        + root
        + total_amount.to_bytes(8, "little")
        + leaf_count.to_bytes(4, "little")
    )
    return _ix(pid, metas, data)


# --------------------------------------------------------------------------
# The batch's leaves, written next to its root
#
# The root on Solana says nothing about who it pays, and without the leaf list
# nobody can build a proof. That list used to live only on the appchain's
# server. It now rides in a memo on the same transaction as publish_root, so
# whoever reads the root's transaction also reads every leaf, and a user can
# withdraw with this server gone. The program is unchanged: a memo is just one
# more instruction, and the program never sees it.
# --------------------------------------------------------------------------

MEMO_PROGRAM = Pubkey.from_string("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr")
LEAVES_MEMO_TAG = "faucetchain/leaves/v1"
# A memo with no signer holds up to 566 single-byte characters. Eight leaves are
# 352 bytes, 472 in base64, and leave room for the tag and the two numbers.
LEAVES_PER_MEMO = 8
MEMO_MAX_BYTES = 566
LEAF_BYTES = 32 + 8 + 4


def leaves_memos(campaign_id: int, root_index: int, leaves: Sequence[tuple]) -> List[Instruction]:
    """Memo instructions carrying `leaves`, eight per memo, in tree order.

    Each leaf is (recipient Pubkey, amount, leaf_index), encoded exactly as the
    leaf hash takes it: recipient 32 bytes | amount u64 LE | index u32 LE. The
    memo has to be UTF-8, hence base64.
    """
    raws = [bytes(p) + a.to_bytes(8, "little") + i.to_bytes(4, "little") for p, a, i in leaves]
    memos = []
    for start in range(0, len(raws), LEAVES_PER_MEMO):
        chunk = b"".join(raws[start:start + LEAVES_PER_MEMO])
        text = f"{LEAVES_MEMO_TAG} {campaign_id} {root_index} {base64.b64encode(chunk).decode()}"
        if len(text) > MEMO_MAX_BYTES:
            raise ValueError(f"memo of {len(text)} bytes exceeds {MEMO_MAX_BYTES}")
        memos.append(Instruction(MEMO_PROGRAM, text.encode(), []))
    return memos


def decode_leaves_memo(text: str) -> Optional[dict]:
    """The leaves inside one memo, or None when the memo is not one of ours."""
    parts = text.split(" ")
    if len(parts) != 4 or parts[0] != LEAVES_MEMO_TAG:
        return None
    raw = base64.b64decode(parts[3], validate=True)
    if not raw or len(raw) % LEAF_BYTES:
        return None
    leaves = []
    for at in range(0, len(raw), LEAF_BYTES):
        leaf = raw[at:at + LEAF_BYTES]
        leaves.append({
            "recipient": str(Pubkey.from_bytes(leaf[:32])),
            "amount": int.from_bytes(leaf[32:40], "little"),
            "leaf_index": int.from_bytes(leaf[40:44], "little"),
        })
    return {"campaign_id": int(parts[1]), "root_index": int(parts[2]), "leaves": leaves}


def claim_reward(
    idl: dict, recipient: Pubkey, payer: Pubkey, sponsor: Pubkey, mint: Pubkey,
    campaign_id: int, root_index: int, leaf_index: int, amount: int,
    proof: Sequence[bytes]
) -> Instruction:
    pid = program_id(idl)
    campaign = campaign_pda(pid, sponsor, campaign_id)
    reward_root = root_pda(pid, campaign, root_index)
    metas = [
        AccountMeta(recipient, True, False),
        AccountMeta(payer, True, True),
        AccountMeta(campaign, False, True),
        AccountMeta(reward_root, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(vault_pda(pid, campaign), False, True),
        AccountMeta(associated_token_address(recipient, mint), False, True),
        AccountMeta(TOKEN_PROGRAM, False, False),
        AccountMeta(ASSOCIATED_TOKEN_PROGRAM, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
    ]
    data = (
        discriminator(idl, "claim_reward")
        + leaf_index.to_bytes(4, "little")
        + amount.to_bytes(8, "little")
        + len(proof).to_bytes(4, "little")
        + b"".join(proof)
    )
    return _ix(pid, metas, data)


def withdraw_surplus(
    idl: dict, sponsor: Pubkey, mint: Pubkey, sponsor_token_account: Pubkey,
    campaign_id: int, amount: int
) -> Instruction:
    pid = program_id(idl)
    campaign = campaign_pda(pid, sponsor, campaign_id)
    metas = [
        AccountMeta(sponsor, True, True),
        AccountMeta(campaign, False, True),
        AccountMeta(mint, False, False),
        AccountMeta(sponsor_token_account, False, True),
        AccountMeta(vault_pda(pid, campaign), False, True),
        AccountMeta(TOKEN_PROGRAM, False, False),
    ]
    data = discriminator(idl, "withdraw_surplus") + amount.to_bytes(8, "little")
    return _ix(pid, metas, data)


# --- ZK Compression ----------------------------------------------------------

COMPRESSED_TOKEN_PROGRAM = Pubkey.from_string("cTokenmWW8bLPjZEBAUgYy3zKxQZW6VKi7bqNFEVv3m")
COMPRESSED_CPI_AUTHORITY = Pubkey.from_string("GXtd2izAiMJPwMEjfgTRH3d7k9mjn4Jq3JrWFv9gySYy")
# Two compute budget instructions, two signatures and this many siblings are
# what a 1232-byte transaction carries. One more does not fit; the program's
# own tests measure it.
MAX_COMPRESSED_PROOF = 12


def token_pool_address(mint: Pubkey) -> Pubkey:
    """Where the SPL tokens behind every compressed balance of a mint sit."""
    return Pubkey.find_program_address([b"pool", bytes(mint)], COMPRESSED_TOKEN_PROGRAM)[0]


def claim_reward_compressed(idl: dict, claim: Instruction, output_queue: Pubkey) -> Instruction:
    """The withdrawal `claim` describes, delivered as a compressed balance.

    Both instructions take the same arguments, so everything after the
    discriminator is copied and the two cannot come to disagree about the leaf.
    """
    if bytes(claim.data[:8]) != discriminator(idl, "claim_reward"):
        raise ValueError("not a claim_reward instruction")
    recipient, payer, campaign, reward_root, mint, vault = [a.pubkey for a in claim.accounts[:6]]
    known = {
        "recipient": recipient, "payer": payer, "campaign": campaign,
        "reward_root": reward_root, "mint": mint, "vault": vault,
        "token_pool": token_pool_address(mint), "output_queue": output_queue,
    }
    # The rest are programs and fixed accounts, whose addresses the IDL carries.
    spec = next(i for i in idl["instructions"] if i["name"] == "claim_reward_compressed")
    metas = [
        AccountMeta(known.get(a["name"]) or Pubkey.from_string(a["address"]),
                    a.get("signer", False), a.get("writable", False))
        for a in spec["accounts"]
    ]
    return _ix(claim.program_id, metas, bytes(spec["discriminator"]) + bytes(claim.data[8:]))


def create_token_pool(payer: Pubkey, mint: Pubkey) -> Instruction:
    """Opens a mint's compression pool. Once per mint, and anyone may do it."""
    return Instruction(
        COMPRESSED_TOKEN_PROGRAM,
        bytes([23, 169, 27, 122, 147, 169, 209, 152]),
        [
            AccountMeta(payer, True, True),
            AccountMeta(token_pool_address(mint), False, True),
            AccountMeta(SYSTEM_PROGRAM, False, False),
            AccountMeta(mint, False, True),
            AccountMeta(TOKEN_PROGRAM, False, False),
            AccountMeta(COMPRESSED_CPI_AUTHORITY, False, False),
        ],
    )


# Balances one conversion consumes. The proof circuit takes 1 to 4 leaves; a
# wallet with more converts again.
MAX_DECOMPRESS_INPUTS = 4


def create_token_account(payer: Pubkey, owner: Pubkey, mint: Pubkey) -> Instruction:
    """Opens the owner's token account, or does nothing if it is already open."""
    return Instruction(ASSOCIATED_TOKEN_PROGRAM, bytes([1]), [
        AccountMeta(payer, True, True),
        AccountMeta(associated_token_address(owner, mint), False, True),
        AccountMeta(owner, False, False),
        AccountMeta(mint, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False),
        AccountMeta(TOKEN_PROGRAM, False, False),
    ])


def decompress(owner: Pubkey, mint: Pubkey, items: Sequence[dict], proof: dict) -> Instruction:
    """Turns whole compressed balances into ordinary tokens of the same owner.

    `items` are entries of the indexer's getCompressedTokenAccountsByOwnerV2 and
    `proof` is the value of getValidityProofV2 for their hashes. The owner signs
    and pays, and the destination is always the owner's own token account.
    """
    if not 1 <= len(items) <= MAX_DECOMPRESS_INPUTS:
        raise ValueError(f"between 1 and {MAX_DECOMPRESS_INPUTS} balances per conversion")
    roots = {a["hash"]: a["rootIndex"] for a in proof["accounts"]}
    trees: List[Pubkey] = []

    def index(address: str) -> bytes:
        key = Pubkey.from_string(address)
        if key not in trees:
            trees.append(key)
        return bytes([trees.index(key)])

    total, inputs = 0, b""
    for item in items:
        account, token = item["account"], item["tokenData"]
        if (token["owner"], token["mint"]) != (str(owner), str(mint)) or token.get("delegate"):
            raise ValueError("a balance that is not this owner's to convert")
        root, context = roots[account["hash"]], account["merkleContext"]
        total += int(token["amount"])
        inputs += (
            int(token["amount"]).to_bytes(8, "little") + b"\0"          # no delegate
            + index(context["tree"]) + index(context["queue"])
            + int(account["leafIndex"]).to_bytes(4, "little")
            + bytes([bool(root["proveByIndex"])])
            + int(root["rootIndex"]).to_bytes(2, "little") + b"\0\0"    # no lamports, no tlv
        )
    compressed = proof["compressedProof"]
    # Absent while every balance still waits in its tree's queue: the program
    # then checks them by position.
    data = b"\0" if compressed is None else (
        b"\1" + bytes(compressed["a"]) + bytes(compressed["b"]) + bytes(compressed["c"]))
    data += bytes(mint) + b"\0" + len(items).to_bytes(4, "little") + inputs
    data += bytes(4)                                    # nothing stays compressed
    data += b"\0\1" + total.to_bytes(8, "little") + b"\0\0"
    fixed = [
        (owner, True, True), (owner, True, False), (COMPRESSED_CPI_AUTHORITY, False, False),
        *((Pubkey.from_string(a), False, False) for a in (
            "SySTEM1eSU2p4BGQfQpimFEWWSC1XDFeun3Nqzz3rT7",
            "35hkDgaAKwMCaxRz2ocSZ6NaUrtKkyNqU6c4RV3tYJRh",
            "noopb9bkMVfRPU8AsbpTUg8AQkHtKwMYZiFUjNRtMmV",
            "HwXnGK3tPkkVY6P439H2p68AxpeuWXd5PcrAxFpbmfbA",
            "compr6CUsB5m2jS4Y3831ztGSTnDpnKJTKS95d64XVq")),
        (COMPRESSED_TOKEN_PROGRAM, False, False),
        (token_pool_address(mint), False, True),
        (associated_token_address(owner, mint), False, True),
        (TOKEN_PROGRAM, False, False), (SYSTEM_PROGRAM, False, False),
        *((tree, False, True) for tree in trees),
    ]
    return Instruction(
        COMPRESSED_TOKEN_PROGRAM,
        bytes([163, 52, 200, 231, 140, 3, 69, 186]) + len(data).to_bytes(4, "little") + data,
        [AccountMeta(*meta) for meta in fixed],
    )


def close_campaign(idl: dict, sponsor: Pubkey, campaign_id: int) -> Instruction:
    pid = program_id(idl)
    metas = [
        AccountMeta(sponsor, True, False),
        AccountMeta(campaign_pda(pid, sponsor, campaign_id), False, True),
    ]
    return _ix(pid, metas, discriminator(idl, "close_campaign"))


# --------------------------------------------------------------------------
# RPC
# --------------------------------------------------------------------------


def default_rpc_url() -> str:
    return os.getenv("SOLANA_RPC_URL", "https://api.devnet.solana.com")


def load_keypair(path: str) -> Keypair:
    with open(os.path.expanduser(path), encoding="utf-8") as handle:
        return Keypair.from_bytes(bytes(json.load(handle)))


def rpc(url: str, method: str, params: list):
    response = requests.post(
        url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30
    )
    response.raise_for_status()
    body = response.json()
    if "error" in body:
        raise ChainError(f"RPC {method} failed: {body['error']}")
    return body["result"]


def send_and_confirm(url: str, instructions: List[Instruction], payer: Keypair,
                     signers: Sequence[Keypair], timeout: int = 60) -> str:
    from solders.hash import Hash

    blockhash = rpc(url, "getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"]
    transaction = Transaction.new_signed_with_payer(
        instructions, payer.pubkey(), list(signers), Hash.from_string(blockhash)
    )
    raw = base64.b64encode(bytes(transaction)).decode()
    # Preflight has to run against the same commitment everything else uses.
    # On the default (finalized) bank a blockhash or an account seconds old is
    # not there yet, and the send comes back as BlockhashNotFound or
    # AccountNotFound even though both exist.
    signature = rpc(
        url,
        "sendTransaction",
        [raw, {"encoding": "base64", "preflightCommitment": "confirmed"}],
    )

    deadline = time.time() + timeout
    while time.time() < deadline:
        statuses = rpc(url, "getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])
        status = statuses["value"][0]
        if status:
            if status.get("err"):
                raise ChainError(f"Transaction {signature} failed on-chain: {status['err']}")
            if status.get("confirmationStatus") in ("confirmed", "finalized"):
                return signature
        time.sleep(1)
    raise ChainError(f"Transaction {signature} did not confirm in {timeout}s")


# --------------------------------------------------------------------------
# Reading the program's accounts
#
# An Anchor account is an 8-byte discriminator followed by the Borsh struct.
# Every field here is fixed size, so the layout is just offsets — and reading
# them is what lets anyone check the vault against what the sequencer claims.
# --------------------------------------------------------------------------


def _u(data: bytes, offset: int, size: int) -> int:
    return int.from_bytes(data[offset:offset + size], "little")


def decode_campaign(data: bytes) -> dict:
    if len(data) < 8 + 32 * 3 + 8 * 4 + 4 + 3:
        raise ValueError("not a Campaign account")
    body = data[8:]
    return {
        "sponsor": str(Pubkey.from_bytes(body[0:32])),
        "operator": str(Pubkey.from_bytes(body[32:64])),
        "mint": str(Pubkey.from_bytes(body[64:96])),
        "campaign_id": _u(body, 96, 8),
        "funded": _u(body, 104, 8),
        "paid": _u(body, 112, 8),
        "committed": _u(body, 120, 8),
        "root_count": _u(body, 128, 4),
        "closed": bool(body[132]),
    }


def decode_reward_root(data: bytes) -> dict:
    if len(data) < 8 + 32 + 4 + 32 + 8 * 2 + 4 + 8:
        raise ValueError("not a RewardRoot account")
    body = data[8:]
    return {
        "campaign": str(Pubkey.from_bytes(body[0:32])),
        "index": _u(body, 32, 4),
        "root": "0x" + body[36:68].hex(),
        "total_amount": _u(body, 68, 8),
        "claimed": _u(body, 76, 8),
        "leaf_count": _u(body, 84, 4),
        "published_at": _u(body, 88, 8),
    }


def fetch_accounts(url: str, addresses: Sequence[Pubkey]) -> List[Optional[bytes]]:
    """Raw data of each account, or None where nothing is there."""
    if not addresses:
        return []
    accounts = rpc(
        url,
        "getMultipleAccounts",
        [[str(a) for a in addresses], {"commitment": "confirmed", "encoding": "base64"}],
    )["value"]
    return [
        base64.b64decode(account["data"][0]) if account else None for account in accounts
    ]


# O programa de metadados do Metaplex. Um mint SPL classico nao carrega nome
# nenhum: o nome, o simbolo e o logo moram numa conta separada, derivada do
# mint, e criar essa conta e um passo que ninguem e obrigado a dar.
METADATA_PROGRAM = Pubkey.from_string("metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s")


def _borsh_string(text: str) -> bytes:
    """Comprimento em quatro bytes little-endian, depois os bytes UTF-8."""
    raw = text.encode("utf-8")
    return len(raw).to_bytes(4, "little") + raw


def create_metadata_ix(mint: Pubkey, mint_authority: Pubkey, payer: Pubkey,
                       name: str, symbol: str, uri: str = "") -> Instruction:
    """CreateMetadataAccountV3: o passo que da nome ao token.

    Sem biblioteca Metaplex, porque a instrucao e Borsh direto e acrescentar
    uma dependencia inteira por uma chamada nao se paga. O corpo e:

        u8(33)                        CreateMetadataAccountV3
        DataV2 {
            name, symbol, uri         strings Borsh
            seller_fee_basis_points   u16, zero: isto nao e NFT
            creators, collection, uses  Option::None, um zero cada
        }
        is_mutable                    bool
        collection_details            Option::None

    Os limites do programa sao 32 bytes para o nome e 10 para o simbolo, e
    estourar qualquer um faz a transacao falhar na cadeia -- longe daqui, com
    uma mensagem que nao diz qual campo passou. Por isso a checagem e local.

    `is_mutable` fica ligado de proposito: um token de demonstracao vai querer
    trocar de nome ou ganhar logo depois, e um metadado imutavel fecha essa
    porta para sempre.
    """
    nome_raw, simbolo_raw = name.encode("utf-8"), symbol.encode("utf-8")
    if not 0 < len(nome_raw) <= 32:
        raise ValueError(f"name must be 1..32 bytes, got {len(nome_raw)}")
    if not 0 < len(simbolo_raw) <= 10:
        raise ValueError(f"symbol must be 1..10 bytes, got {len(simbolo_raw)}")
    if len(uri.encode("utf-8")) > 200:
        raise ValueError("uri must be at most 200 bytes")

    data = (
        bytes([33])
        + _borsh_string(name)
        + _borsh_string(symbol)
        + _borsh_string(uri)
        + (0).to_bytes(2, "little")   # seller_fee_basis_points
        + bytes([0])                  # creators: None
        + bytes([0])                  # collection: None
        + bytes([0])                  # uses: None
        + bytes([1])                  # is_mutable: True
        + bytes([0])                  # collection_details: None
    )

    return Instruction(
        program_id=METADATA_PROGRAM,
        accounts=[
            AccountMeta(pubkey=metadata_pda(mint), is_signer=False, is_writable=True),
            AccountMeta(pubkey=mint, is_signer=False, is_writable=False),
            AccountMeta(pubkey=mint_authority, is_signer=True, is_writable=False),
            AccountMeta(pubkey=payer, is_signer=True, is_writable=True),
            AccountMeta(pubkey=mint_authority, is_signer=False, is_writable=False),  # update authority
            AccountMeta(pubkey=SYSTEM_PROGRAM, is_signer=False, is_writable=False),
        ],
        data=data,
    )


def metadata_pda(mint: Pubkey) -> Pubkey:
    return Pubkey.find_program_address(
        [b"metadata", bytes(METADATA_PROGRAM), bytes(mint)], METADATA_PROGRAM)[0]


def mint_metadata(url: str, mint: Pubkey) -> Optional[dict]:
    """O nome e o simbolo do token, ou None quando ninguem os criou.

    None nao e erro: e a resposta certa para um mint sem metadados, e a tela
    tem de dizer isso em vez de inventar um nome. A diferenca importa para quem
    recebe o token -- um mint sem nome aparece sem nome na carteira dela tambem,
    e e melhor saber disso antes de distribuir do que depois.

    O layout comeca em key(1) + update_authority(32) + mint(32), e dai vem tres
    strings Borsh, cada uma com o comprimento em quatro bytes little-endian.
    Elas vem preenchidas com nulos ate o tamanho maximo, entao o corte no
    primeiro nulo nao e cosmetico.
    """
    data = fetch_accounts(url, [metadata_pda(mint)])[0]
    if not data or len(data) < 1 + 32 + 32 + 4:
        return None

    pos = 1 + 32 + 32
    campos = []
    for _ in range(3):
        if pos + 4 > len(data):
            return None
        n = int.from_bytes(data[pos:pos + 4], "little")
        pos += 4
        if n > 512 or pos + n > len(data):
            return None
        campos.append(data[pos:pos + n].split(b"\x00", 1)[0].decode("utf-8", "replace").strip())
        pos += n

    nome, simbolo, uri = campos
    if not nome and not simbolo:
        return None
    return {"name": nome, "symbol": simbolo, "uri": uri}


def token_balance(url: str, token_account: Pubkey) -> int:
    """Base units held by a token account, 0 when the account does not exist."""
    result = rpc(url, "getTokenAccountBalance", [str(token_account), {"commitment": "confirmed"}])
    return int(result["value"]["amount"])


def _self_check() -> None:
    idl = load_idl()
    pid = program_id(idl)
    sponsor = Pubkey.from_string("11111111111111111111111111111112")
    mint = Pubkey.from_string("So11111111111111111111111111111111111111112")
    # A instrucao de metadados, montada e conferida byte a byte. O programa
    # recusa nome acima de 32 bytes e simbolo acima de 10, e a recusa chega
    # como uma falha on-chain sem dizer qual campo passou.
    _mint = Pubkey.from_string("GfGjMY4EiTRGALCoaQV4UVYC3GvMJWkmYd8fyTrYgBHA")
    _auth = Pubkey.from_string("EL5HubafFFn3XLmzXatb6vrEcwXnAPZGjpPAvpkmjLzA")
    ix = create_metadata_ix(_mint, _auth, _auth, "FaucetHunter Rewards", "FHR")
    assert ix.program_id == METADATA_PROGRAM
    assert ix.data[0] == 33, ix.data[0]
    assert b"FaucetHunter Rewards" in ix.data and b"FHR" in ix.data
    assert ix.data[-4:] == bytes([0, 0, 1, 0]), ix.data[-4:].hex()
    assert ix.accounts[0].pubkey == metadata_pda(_mint)
    assert ix.accounts[2].is_signer and ix.accounts[3].is_signer
    for mau in (("x" * 33, "FHR"), ("ok", "x" * 11), ("", "FHR")):
        try:
            create_metadata_ix(_mint, _auth, _auth, *mau)
            raise AssertionError(f"aceitou {mau!r}, que a cadeia recusaria")
        except ValueError:
            pass


    # Same seeds as the program: same input always lands on the same address,
    # and two different indexes never collide.
    campaign = campaign_pda(pid, sponsor, 7)
    assert campaign == campaign_pda(pid, sponsor, 7)
    assert campaign != campaign_pda(pid, sponsor, 8)
    assert root_pda(pid, campaign, 0) != root_pda(pid, campaign, 1)
    root0 = root_pda(pid, campaign, 0)

    # One bit per leaf, and no leaf shares a bit with another. Byte 0 of the
    # bitmap carries leaves 0-7, so leaf 8 must land in byte 1.
    blank = bytes(REWARD_ROOT_BITS_OFFSET + 2)
    assert not leaf_claimed(blank, 0)
    one_and_eight = bytearray(blank)
    one_and_eight[REWARD_ROOT_BITS_OFFSET] = 0b0000_0010        # leaf 1
    one_and_eight[REWARD_ROOT_BITS_OFFSET + 1] = 0b0000_0001    # leaf 8
    assert leaf_claimed(one_and_eight, 1) and leaf_claimed(one_and_eight, 8)
    assert not any(leaf_claimed(one_and_eight, i) for i in (0, 2, 7, 9, 15))
    assert not leaf_claimed(blank, 10_000)   # past the end reads as unclaimed

    # The ceiling rides on create_campaign, after the operator.
    data = create_campaign(idl, sponsor, mint, 7, sponsor, 5_000, PERIOD_30_DAYS).data
    assert len(data) == 8 + 8 + 32 + 8 + 8, len(data)
    assert data[48:56] == (5_000).to_bytes(8, "little")
    assert data[56:64] == PERIOD_30_DAYS.to_bytes(8, "little", signed=True)
    # No ceiling asked for is two zeros, not a missing field.
    assert create_campaign(idl, sponsor, mint, 7, sponsor).data[48:64] == bytes(16)

    root = bytes(range(32))
    data = publish_root(idl, sponsor, sponsor, 7, 3, root, 350_000_000, 2).data
    assert len(data) == 8 + 4 + 32 + 8 + 4, len(data)
    assert data[:8] == discriminator(idl, "publish_root")
    assert data[8:12] == (3).to_bytes(4, "little")
    assert data[12:44] == root
    assert data[44:52] == (350_000_000).to_bytes(8, "little")
    assert data[52:] == (2).to_bytes(4, "little")

    # The leaves memo: round trip, eight per memo, and a full memo still fits
    # in one legacy transaction (1232 bytes) next to publish_root.
    from solders.hash import Hash
    wallets = [Keypair().pubkey() for _ in range(9)]
    sample = [(w, 1_000 + i, i) for i, w in enumerate(wallets)]
    memos = leaves_memos(7, 3, sample)
    assert len(memos) == 2 and all(m.program_id == MEMO_PROGRAM and not m.accounts for m in memos)
    back = [decode_leaves_memo(m.data.decode()) for m in memos]
    assert all(b["campaign_id"] == 7 and b["root_index"] == 3 for b in back)
    flat = back[0]["leaves"] + back[1]["leaves"]
    assert [(x["recipient"], x["amount"], x["leaf_index"]) for x in flat] == \
        [(str(w), a, i) for w, a, i in sample]
    assert decode_leaves_memo("hello") is None
    assert decode_leaves_memo(f"{LEAVES_MEMO_TAG} 7 3 AAAA") is None   # 3 bytes: no whole leaf
    signer = Keypair()
    full = Transaction.new_signed_with_payer(
        [publish_root(idl, signer.pubkey(), sponsor, 7, 3, root, 1, 8), memos[0]],
        signer.pubkey(), [signer], Hash.default())
    assert len(bytes(full)) <= 1232, len(bytes(full))

    # A vector argument carries its length; two siblings mean 4 + 64 bytes.
    claim = claim_reward(idl, sponsor, sponsor, sponsor, mint, 7, 0, 5, 42, [root, root])
    assert len(claim.data) == 8 + 4 + 8 + 4 + 64, len(claim.data)
    assert claim.data[20:24] == (2).to_bytes(4, "little")
    assert [m.is_signer for m in claim.accounts][:2] == [True, True]
    assert [m.is_writable for m in claim.accounts][:2] == [False, True]

    # The compressed withdrawal: same leaf, same arguments, other delivery.
    queue = Pubkey.from_string("oq1na8gojfdUhsfCpyjNt6h4JaDWtHf1yQj4koBWfto")
    squeezed = claim_reward_compressed(idl, claim, queue)
    assert squeezed.data[:8] != claim.data[:8] and squeezed.data[8:] == claim.data[8:]
    assert len(squeezed.accounts) == 17 and squeezed.accounts[7].pubkey == queue
    assert [m.is_signer for m in squeezed.accounts].count(True) == 2
    # Read off the devnet: the pool the official SDK opened for this mint.
    assert str(token_pool_address(Pubkey.from_string(
        "VkcCn2eJBCFBhNRyYBc9h9nmot8AzWkUicfGGigpK43"))) == \
        "4RVcMwjyh7XfGtqVcTXSuiCJSsm7hCmnJQXrbdiPAmfR"
    try:
        claim_reward_compressed(idl, close_campaign(idl, sponsor, 7), queue)
        raise AssertionError("compressed something that is not a withdrawal")
    except ValueError:
        pass

    # Decompression, byte for byte against what the official SDK 0.23.3 built:
    # one balance still in its queue, then three over two trees with a proof.
    holder = Pubkey.from_string("75vW4HnhtMVcLuHLh3Tm8S1BuFvLVBoLqYoRxQT3SDnE")
    token = Pubkey.from_string("J1VivN8Us2EU3LwoAYHd8eTv6X6QCzMy5EdTtsp9ncnS")
    trees = [("bmt4d3p1a4YQgk9PeZv5s4DBUmbF5NxqYpk9HGjQsd8", "oq4ypwvVGzCUMoiKKHWh4S1SgZJ9vCvKpcz6RT6A8dq"),
             ("bmt5yU97jC88YXTuSukYHa8Z5Bi2ZDUtmzfkDTA2mG2", "oq1na8gojfdUhsfCpyjNt6h4JaDWtHf1yQj4koBWfto")]

    def balance(tree, leaf, amount, by_index, root_index):
        return ({"account": {"hash": str(leaf), "leafIndex": leaf, "merkleContext": {
                    "tree": trees[tree][0], "queue": trees[tree][1]}},
                 "tokenData": {"owner": str(holder), "mint": str(token), "amount": amount, "delegate": None}},
                {"hash": str(leaf), "rootIndex": {"rootIndex": root_index, "proveByIndex": by_index}})

    item, root = balance(0, 482168, 100_000_000, True, 0)
    one = decompress(holder, token, [item], {"compressedProof": None, "accounts": [root]})
    assert one.data.hex() == (
        "a334c8e78c0345ba4a00000000fcb72798db12fa0b53c8c9d8ecf52a2624f9f3f53692565d1edd8c75e2efb61f"
        "000100000000e1f50500000000000001785b0700010000000000000000000100e1f505000000000000")
    assert [str(m.pubkey)[:6] for m in one.accounts] == [
        "75vW4H", "75vW4H", "GXtd2i", "SySTEM", "35hkDg", "noopb9", "HwXnGK", "compr6",
        "cToken", "54DmB5", "6Uiwvz", "Tokenk", "111111", "bmt4d3", "oq4ypw"]
    assert [i for i, m in enumerate(one.accounts) if m.is_writable] == [0, 9, 10, 13, 14]
    assert [i for i, m in enumerate(one.accounts) if m.is_signer] == [0, 1]
    pairs = [balance(0, 482168, 100_000_000, False, 12), balance(1, 7, 2_500_000, True, 0),
             balance(0, 300, 1, False, 513)]
    three = decompress(holder, token, [i for i, _ in pairs], {
        "compressedProof": {"a": list(range(32)), "b": list(range(32, 96)), "c": list(range(96, 128))},
        # The indexer owes nobody an order, so the match is by hash.
        "accounts": [r for _, r in reversed(pairs)]})
    assert three.data.hex() == (
        "a334c8e78c0345baf200000001" + bytes(range(128)).hex()
        + "fcb72798db12fa0b53c8c9d8ecf52a2624f9f3f53692565d1edd8c75e2efb61f000300000000e1f5050000000000"
        "0001785b0700000c000000a02526000000000000020307000000010000000001000000000000000000012c01000000"
        "01020000000000000001a1061c06000000000000")
    assert [str(m.pubkey)[:4] for m in three.accounts[13:]] == ["bmt4", "oq4y", "bmt5", "oq1n"]
    for bad in ([], [item] * 5, [{**item, "tokenData": {**item["tokenData"], "owner": str(sponsor)}}],
                [{**item, "tokenData": {**item["tokenData"], "delegate": str(sponsor)}}]):
        try:
            decompress(holder, token, bad, {"compressedProof": None, "accounts": [root]})
            raise AssertionError("converted a balance it should refuse")
        except ValueError:
            pass

    assert len(close_campaign(idl, sponsor, 7).data) == 8
    assert len(withdraw_surplus(idl, sponsor, mint, sponsor, 7, 1).data) == 16
    # The whole point of ChainError: a plain `except Exception` must catch it.
    try:
        rpc("http://127.0.0.1:1", "getHealth", [])
    except Exception:
        pass          # a connection error, which is an Exception already
    assert issubclass(ChainError, Exception), "ChainError must be catchable as Exception"
    assert not issubclass(ChainError, SystemExit)

    print("solana_settlement.py OK")


if __name__ == "__main__":
    _self_check()
