use anchor_lang::prelude::*;

#[error_code]
pub enum ErrorCode {
    #[msg("Only the campaign operator can publish reward roots")]
    Unauthorized,
    #[msg("Campaign is closed")]
    CampaignClosed,
    #[msg("Amount must be greater than zero")]
    AmountZero,
    #[msg("Vault does not cover the rewards already published and unpaid")]
    InsufficientReserve,
    #[msg("Merkle proof is longer than the maximum depth")]
    ProofTooLong,
    #[msg("Merkle proof does not lead to the published root")]
    InvalidProof,
    #[msg("This root has already paid its published total")]
    RootExhausted,
    #[msg("This leaf has already been withdrawn")]
    AlreadyClaimed,
    #[msg("Leaf index is outside this batch")]
    LeafOutOfRange,
    #[msg("Batch carries more leaves than a root may hold")]
    BatchTooLarge,
    #[msg("This period has already promised everything the sponsor allowed it")]
    PeriodCapExceeded,
    #[msg("Arithmetic overflow")]
    Overflow,
    #[msg("Campaigns take classic SPL mints only: a transfer fee would deliver less than the leaf promises")]
    UnsupportedTokenProgram,
    #[msg("The vault did not fall by exactly the amount of this withdrawal")]
    VaultMismatch,
}
