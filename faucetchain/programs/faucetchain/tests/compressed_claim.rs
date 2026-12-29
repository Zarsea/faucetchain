//! The compressed withdrawal, against the ZK Compression programs themselves.
//!
//! `fixtures/light` holds what was deployed on devnet on 28 December 2026: the
//! four programs, the account that registers one with the other, and one state
//! queue. Nothing here talks to a network.
//!
//! Needs the binary: run `bash scripts/build-program.sh` before `cargo test`.

use anchor_lang::{
    prelude::{pubkey, AccountMeta, Pubkey},
    solana_program::{instruction::Instruction, system_program},
    AccountDeserialize, InstructionData, ToAccountMetas,
};
use anchor_spl::{associated_token, token::spl_token};
use faucetchain::{light, merkle::leaf_hash, Campaign, RewardRoot};
use litesvm::{types::TransactionResult, LiteSVM};
use solana_keccak_hasher::hashv;
use solana_keypair::Keypair;
use solana_signer::Signer;
use solana_transaction::Transaction;

mod common;
use common::*;

const OUTPUT_QUEUE: Pubkey = pubkey!("oq1na8gojfdUhsfCpyjNt6h4JaDWtHf1yQj4koBWfto");
const ALICE: u64 = 200_000_000;
const BOB: u64 = 100_000_000;

macro_rules! fixture {
    ($name:literal) => {
        include_bytes!(concat!("fixtures/light/", $name))
    };
}

struct World {
    svm: LiteSVM,
    relayer: Keypair,
    alice: Keypair,
    bob: Keypair,
    mint: Pubkey,
    campaign: Pubkey,
    vault: Pubkey,
    reward_root: Pubkey,
    leaves: [[u8; 32]; 2],
}

/// A funded campaign with one published root, holding a leaf for Alice and one
/// for Bob, and the mint's compression pool already open.
fn world() -> World {
    let mut svm = LiteSVM::new();
    svm.add_program_from_file(
        faucetchain::ID,
        concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../target/deploy/faucetchain.so"
        ),
    )
    .expect("run scripts/build-program.sh before the test");
    for (id, elf) in [
        (light::LIGHT_SYSTEM_PROGRAM, &fixture!("light_system.so")[..]),
        (light::ACCOUNT_COMPRESSION_PROGRAM, &fixture!("account_compression.so")[..]),
        (light::COMPRESSED_TOKEN_PROGRAM, &fixture!("compressed_token.so")[..]),
        (light::NOOP_PROGRAM, &fixture!("noop.so")[..]),
    ] {
        svm.add_program(id, elf).unwrap();
    }

    let sponsor = Keypair::new();
    let operator = Keypair::new();
    let relayer = Keypair::new();
    let (alice, bob) = (Keypair::new(), Keypair::new());
    for who in [&sponsor, &operator, &relayer] {
        svm.airdrop(&who.pubkey(), 10 * SOL).unwrap();
    }
    for (address, data) in [
        (light::REGISTERED_PROGRAM, &fixture!("registered_program.bin")[..]),
        (OUTPUT_QUEUE, &fixture!("output_queue.bin")[..]),
    ] {
        let mut account = svm.get_account(&relayer.pubkey()).unwrap();
        account.lamports = svm.minimum_balance_for_rent_exemption(data.len());
        account.data = data.to_vec();
        account.owner = light::ACCOUNT_COMPRESSION_PROGRAM;
        svm.set_account(address, account).unwrap();
    }

    let mint = create_mint(&mut svm, &sponsor);
    let sponsor_tokens = create_funded_account(&mut svm, &sponsor, &mint, 1_000_000_000);
    let campaign = pda(&[
        faucetchain::CAMPAIGN_SEED,
        sponsor.pubkey().as_ref(),
        &CAMPAIGN_ID.to_le_bytes(),
    ]);
    let vault = pda(&[faucetchain::VAULT_SEED, campaign.as_ref()]);
    let reward_root = pda(&[faucetchain::ROOT_SEED, campaign.as_ref(), &0u32.to_le_bytes()]);

    let open = ix(
        faucetchain::accounts::CreateCampaign {
            sponsor: sponsor.pubkey(),
            campaign,
            mint,
            vault,
            token_program: spl_token::ID,
            system_program: system_program::ID,
        }
        .to_account_metas(None),
        faucetchain::instruction::CreateCampaign {
            campaign_id: CAMPAIGN_ID,
            operator: operator.pubkey(),
            period_cap: 0,
            period_len: 0,
        }
        .data(),
    );
    let fund = ix(
        faucetchain::accounts::FundCampaign {
            sponsor: sponsor.pubkey(),
            campaign,
            mint,
            sponsor_token_account: sponsor_tokens,
            vault,
            token_program: spl_token::ID,
        }
        .to_account_metas(None),
        faucetchain::instruction::FundCampaign { amount: 500_000_000 }.data(),
    );
    // Anyone may open a mint's pool, once.
    let open_pool = Instruction {
        program_id: light::COMPRESSED_TOKEN_PROGRAM,
        accounts: vec![
            AccountMeta::new(sponsor.pubkey(), true),
            AccountMeta::new(light::token_pool(&mint).0, false),
            AccountMeta::new_readonly(system_program::ID, false),
            AccountMeta::new(mint, false),
            AccountMeta::new_readonly(spl_token::ID, false),
            AccountMeta::new_readonly(light::CPI_AUTHORITY, false),
        ],
        data: vec![23, 169, 27, 122, 147, 169, 209, 152],
    };
    send(&mut svm, &[open, fund, open_pool], &[&sponsor]).unwrap();

    let leaves = [
        leaf_hash(&alice.pubkey(), ALICE, 0),
        leaf_hash(&bob.pubkey(), BOB, 1),
    ];
    let publish = ix(
        faucetchain::accounts::PublishRoot {
            operator: operator.pubkey(),
            campaign,
            reward_root,
            vault,
            system_program: system_program::ID,
        }
        .to_account_metas(None),
        faucetchain::instruction::PublishRoot {
            index: 0,
            root: hashv(&[&leaves[0], &leaves[1]]).to_bytes(),
            total_amount: ALICE + BOB,
            leaf_count: 2,
        }
        .data(),
    );
    send(&mut svm, &[publish], &[&operator]).unwrap();

    World { svm, relayer, alice, bob, mint, campaign, vault, reward_root, leaves }
}

impl World {
    fn accounts(&self, recipient: &Pubkey) -> faucetchain::accounts::ClaimRewardCompressed {
        faucetchain::accounts::ClaimRewardCompressed {
            recipient: *recipient,
            payer: self.relayer.pubkey(),
            campaign: self.campaign,
            reward_root: self.reward_root,
            mint: self.mint,
            vault: self.vault,
            token_pool: light::token_pool(&self.mint).0,
            output_queue: OUTPUT_QUEUE,
            token_program: spl_token::ID,
            system_program: system_program::ID,
            compressed_token_program: light::COMPRESSED_TOKEN_PROGRAM,
            light_system_program: light::LIGHT_SYSTEM_PROGRAM,
            account_compression_program: light::ACCOUNT_COMPRESSION_PROGRAM,
            noop_program: light::NOOP_PROGRAM,
            cpi_authority: light::CPI_AUTHORITY,
            registered_program: light::REGISTERED_PROGRAM,
            account_compression_authority: light::ACCOUNT_COMPRESSION_AUTHORITY,
        }
    }

    fn compressed(&self, amount: u64) -> Instruction {
        compressed_ix(self.accounts(&self.alice.pubkey()), amount, vec![self.leaves[1]])
    }

    fn plain(&self) -> Instruction {
        ix(
            faucetchain::accounts::ClaimReward {
                recipient: self.alice.pubkey(),
                payer: self.relayer.pubkey(),
                campaign: self.campaign,
                reward_root: self.reward_root,
                mint: self.mint,
                vault: self.vault,
                recipient_token_account: self.alice_tokens(),
                token_program: spl_token::ID,
                associated_token_program: associated_token::ID,
                system_program: system_program::ID,
            }
            .to_account_metas(None),
            faucetchain::instruction::ClaimReward {
                leaf_index: 0,
                amount: ALICE,
                proof: vec![self.leaves[1]],
            }
            .data(),
        )
    }

    fn alice_tokens(&self) -> Pubkey {
        associated_token::get_associated_token_address(&self.alice.pubkey(), &self.mint)
    }

    /// Alice signs, the relayer pays.
    fn claim(&mut self, instruction: Instruction) -> TransactionResult {
        self.svm.expire_blockhash();
        send(&mut self.svm, &[instruction], &[&self.relayer, &self.alice])
    }

    fn refuses(&mut self, instruction: Instruction, why: &str) {
        let before = (self.vault_balance(), self.paid());
        let err = self.claim(instruction).unwrap_err();
        assert!(
            err.meta.logs.iter().any(|l| l.contains(why)),
            "expected {why}: {:#?}",
            err.meta.logs
        );
        assert_eq!((self.vault_balance(), self.paid()), before, "a refusal moved something");
    }

    fn vault_balance(&self) -> u64 {
        token_balance(&self.svm, &self.vault)
    }

    fn paid(&self) -> u64 {
        let raw = self.svm.get_account(&self.campaign).unwrap();
        Campaign::try_deserialize(&mut &raw.data[..]).unwrap().paid
    }

    fn alice_leaf_is_claimed(&self) -> bool {
        let raw = self.svm.get_account(&self.reward_root).unwrap();
        RewardRoot::try_deserialize(&mut &raw.data[..]).unwrap().is_claimed(0)
    }
}

fn compressed_ix(
    accounts: faucetchain::accounts::ClaimRewardCompressed,
    amount: u64,
    proof: Vec<[u8; 32]>,
) -> Instruction {
    ix(
        accounts.to_account_metas(None),
        faucetchain::instruction::ClaimRewardCompressed { leaf_index: 0, amount, proof }.data(),
    )
}

#[test]
fn a_new_wallet_is_paid_without_a_token_account() {
    let mut w = world();
    let before = w.svm.get_balance(&w.relayer.pubkey()).unwrap();
    let meta = w.claim(w.compressed(ALICE)).unwrap();
    let spent = before - w.svm.get_balance(&w.relayer.pubkey()).unwrap();
    println!("compressed claim: {} CU, {spent} lamports", meta.compute_units_consumed);

    // The tokens left the vault and back a compressed balance one for one.
    assert_eq!(w.vault_balance(), 500_000_000 - ALICE);
    assert_eq!(token_balance(&w.svm, &light::token_pool(&w.mint).0), ALICE);
    assert_eq!(w.paid(), ALICE);
    assert!(w.alice_leaf_is_claimed());

    // The balance written is Alice's, for the full amount: her key followed by
    // the amount is how the token data reaches the state tree.
    let mint_owner_amount =
        [w.mint.as_ref(), w.alice.pubkey().as_ref(), &ALICE.to_le_bytes()[..]].concat();
    assert!(
        meta.inner_instructions.iter().flatten().any(|i| i
            .instruction
            .data
            .windows(mint_owner_amount.len())
            .any(|x| x == mint_owner_amount)),
        "no compressed balance was written for Alice"
    );

    // Two signatures and the state fee: no rent anywhere.
    assert!(w.svm.get_account(&w.alice_tokens()).is_none());
    assert_eq!(w.svm.get_balance(&w.alice.pubkey()).unwrap_or(0), 0);
    assert!(spent < 20_000, "the relayer spent {spent} lamports");
}

#[test]
fn a_leaf_is_paid_once_whichever_way_comes_first() {
    let mut w = world();
    w.claim(w.compressed(ALICE)).unwrap();
    w.refuses(w.compressed(ALICE), "AlreadyClaimed");
    w.refuses(w.plain(), "AlreadyClaimed");

    let mut w = world();
    w.claim(w.plain()).unwrap();
    w.refuses(w.compressed(ALICE), "AlreadyClaimed");
}

#[test]
fn only_the_proved_wallet_and_amount_are_paid() {
    let mut w = world();
    w.refuses(w.compressed(ALICE + 1), "InvalidProof");
    w.refuses(w.compressed(0), "AmountZero");

    // Bob signs for himself but presents Alice's leaf.
    let theft = compressed_ix(w.accounts(&w.bob.pubkey()), ALICE, vec![w.leaves[1]]);
    let err = send(&mut w.svm, &[theft], &[&w.relayer, &w.bob]).unwrap_err();
    assert!(err.meta.logs.iter().any(|l| l.contains("InvalidProof")));
}

#[test]
fn no_account_of_the_call_can_be_swapped() {
    let mut w = world();
    let good = w.accounts(&w.alice.pubkey());
    let base = compressed_ix(good, ALICE, vec![w.leaves[1]]);
    // Every program and fixed address, replaced by one that is not it.
    for address in [
        light::COMPRESSED_TOKEN_PROGRAM,
        light::LIGHT_SYSTEM_PROGRAM,
        light::ACCOUNT_COMPRESSION_PROGRAM,
        light::NOOP_PROGRAM,
        light::CPI_AUTHORITY,
        light::REGISTERED_PROGRAM,
        light::ACCOUNT_COMPRESSION_AUTHORITY,
    ] {
        let mut swapped = base.clone();
        let meta = swapped.accounts.iter_mut().find(|m| m.pubkey == address).unwrap();
        meta.pubkey = Pubkey::new_unique();
        w.refuses(swapped, "ConstraintAddress");
    }
    for (address, why) in [
        (light::token_pool(&w.mint).0, "ConstraintSeeds"),
        (OUTPUT_QUEUE, "ConstraintOwner"),
    ] {
        let mut swapped = base.clone();
        let meta = swapped.accounts.iter_mut().find(|m| m.pubkey == address).unwrap();
        meta.pubkey = Pubkey::new_unique();
        w.refuses(swapped, why);
    }
    // The untouched call still goes through, so the refusals were the swaps.
    w.claim(base).unwrap();
}

#[test]
fn an_upgraded_light_program_that_pays_nobody_changes_nothing() {
    let mut w = world();
    // Same address, new code: it answers "ok" and moves nothing.
    w.svm
        .add_program(light::COMPRESSED_TOKEN_PROGRAM, fixture!("noop.so"))
        .unwrap();
    w.refuses(w.compressed(ALICE), "VaultMismatch");
    assert!(!w.alice_leaf_is_claimed(), "Alice can still withdraw");
    w.claim(w.plain()).unwrap();
}

/// A transaction carries 1232 bytes. The Light accounts leave room for a proof
/// of 12, so the leaves of a batch above 4096 need an address lookup table or
/// the plain withdrawal.
#[test]
fn the_longest_proof_that_fits_a_plain_transaction_is_twelve() {
    let w = world();
    let size = |depth: usize| {
        let claim = compressed_ix(w.accounts(&w.alice.pubkey()), ALICE, vec![[7; 32]; depth]);
        // What a wallet adds to set the limit and the price.
        let budget = pubkey!("ComputeBudget111111111111111111111111111111");
        let limit = Instruction { program_id: budget, accounts: vec![], data: vec![0; 5] };
        let price = Instruction { program_id: budget, accounts: vec![], data: vec![0; 9] };
        let tx = Transaction::new_signed_with_payer(
            &[limit, price, claim],
            Some(&w.relayer.pubkey()),
            &[&w.relayer, &w.alice],
            w.svm.latest_blockhash(),
        );
        // One length byte, the signatures, the message.
        1 + tx.signatures.len() * 64 + tx.message_data().len()
    };
    assert!(size(12) <= 1232, "{}", size(12));
    assert!(size(13) > 1232, "{}", size(13));
}
