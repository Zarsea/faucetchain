use anchor_lang::{prelude::*, solana_program::program::invoke_signed};
use anchor_spl::{
    token::Token,
    token_interface::{Mint, TokenAccount},
};

use super::claim_reward::settle_leaf;
use crate::{
    constants::*,
    error::ErrorCode,
    light::{self, BatchCompress},
    state::{Campaign, RewardRoot},
};

/// The same withdrawal as `ClaimReward`, delivered as a compressed balance.
///
/// Nobody pays rent for a token account, which is most of what a first
/// withdrawal costs. For a wallet that already holds a token account the plain
/// `claim_reward` is the cheaper of the two, so choosing is left to the caller.
#[derive(Accounts)]
pub struct ClaimRewardCompressed<'info> {
    /// Owner of the reward. Signs, but needs no SOL.
    pub recipient: Signer<'info>,

    #[account(mut)]
    pub payer: Signer<'info>,

    #[account(
        mut,
        seeds = [CAMPAIGN_SEED, campaign.sponsor.as_ref(), &campaign.campaign_id.to_le_bytes()],
        bump = campaign.bump,
        has_one = mint
    )]
    pub campaign: Box<Account<'info, Campaign>>,

    #[account(
        mut,
        seeds = [ROOT_SEED, campaign.key().as_ref(), &reward_root.index.to_le_bytes()],
        bump,
        constraint = reward_root.campaign == campaign.key() @ ErrorCode::InvalidProof
    )]
    pub reward_root: Box<Account<'info, RewardRoot>>,

    /// Writable because the compressed token program asks for it that way.
    #[account(mut)]
    pub mint: Box<InterfaceAccount<'info, Mint>>,

    #[account(
        mut,
        seeds = [VAULT_SEED, campaign.key().as_ref()],
        bump = campaign.vault_bump
    )]
    pub vault: Box<InterfaceAccount<'info, TokenAccount>>,

    /// Holds the SPL tokens behind every compressed balance of this mint. It has
    /// to exist already; creating it is a one-time call anyone can make.
    /// CHECK: pinned to the mint's pool address.
    #[account(
        mut,
        seeds = [b"pool", mint.key().as_ref()],
        bump,
        seeds::program = light::COMPRESSED_TOKEN_PROGRAM
    )]
    pub token_pool: UncheckedAccount<'info>,

    /// Where the new balance is written. Any live Light state queue will do.
    /// CHECK: the account compression program refuses anything else.
    #[account(mut, owner = light::ACCOUNT_COMPRESSION_PROGRAM)]
    pub output_queue: UncheckedAccount<'info>,

    pub token_program: Program<'info, Token>,
    pub system_program: Program<'info, System>,
    /// CHECK: pinned by address.
    #[account(address = light::COMPRESSED_TOKEN_PROGRAM)]
    pub compressed_token_program: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::LIGHT_SYSTEM_PROGRAM)]
    pub light_system_program: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::ACCOUNT_COMPRESSION_PROGRAM)]
    pub account_compression_program: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::NOOP_PROGRAM)]
    pub noop_program: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::CPI_AUTHORITY)]
    pub cpi_authority: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::REGISTERED_PROGRAM)]
    pub registered_program: UncheckedAccount<'info>,
    /// CHECK: pinned by address.
    #[account(address = light::ACCOUNT_COMPRESSION_AUTHORITY)]
    pub account_compression_authority: UncheckedAccount<'info>,
}

pub fn handle_claim_reward_compressed(
    ctx: Context<ClaimRewardCompressed>,
    leaf_index: u32,
    amount: u64,
    proof: Vec<[u8; 32]>,
) -> Result<()> {
    let recipient = ctx.accounts.recipient.key();
    settle_leaf(
        &mut ctx.accounts.campaign,
        &mut ctx.accounts.reward_root,
        &recipient,
        leaf_index,
        amount,
        &proof,
    )?;

    let expected = ctx
        .accounts
        .vault
        .amount
        .checked_sub(amount)
        .ok_or(ErrorCode::InsufficientReserve)?;

    let a = &ctx.accounts;
    let campaign_id = a.campaign.campaign_id.to_le_bytes();
    let bump = [a.campaign.bump];
    invoke_signed(
        &BatchCompress {
            payer: a.payer.key(),
            authority: a.campaign.key(),
            mint: a.mint.key(),
            token_pool: a.token_pool.key(),
            token_pool_bump: ctx.bumps.token_pool,
            token_program: a.token_program.key(),
            output_queue: a.output_queue.key(),
            source: a.vault.key(),
        }
        .instruction(&recipient, amount),
        &[
            a.payer.to_account_info(),
            a.campaign.to_account_info(),
            a.cpi_authority.to_account_info(),
            a.mint.to_account_info(),
            a.token_pool.to_account_info(),
            a.token_program.to_account_info(),
            a.light_system_program.to_account_info(),
            a.registered_program.to_account_info(),
            a.noop_program.to_account_info(),
            a.account_compression_authority.to_account_info(),
            a.account_compression_program.to_account_info(),
            a.output_queue.to_account_info(),
            a.compressed_token_program.to_account_info(),
            a.system_program.to_account_info(),
            a.vault.to_account_info(),
        ],
        &[&[
            CAMPAIGN_SEED,
            a.campaign.sponsor.as_ref(),
            &campaign_id,
            &bump,
        ]],
    )?;

    // The campaign just signed a call into a program somebody else can upgrade.
    // Whatever that program did, exactly this leaf left the vault, or nothing did.
    ctx.accounts.vault.reload()?;
    require!(
        ctx.accounts.vault.amount == expected,
        ErrorCode::VaultMismatch
    );

    msg!(
        "Leaf {} of campaign {} paid {} compressed",
        leaf_index,
        ctx.accounts.campaign.key(),
        amount
    );
    Ok(())
}
