//! The one call this program makes into ZK Compression (Light Protocol).
//!
//! `batch_compress` takes SPL tokens from a token account, parks them in the
//! mint's pool, and writes the recipient a compressed balance: a leaf in a
//! shared state tree instead of a rent-paying token account.
//!
//! The instruction is built by hand because the published SDK still pins an
//! older Anchor and Solana than this program. It is one discriminator and five
//! fields; `tests/compressed_claim.rs` runs it against the deployed binaries.
use anchor_lang::{
    prelude::*,
    solana_program::instruction::{AccountMeta, Instruction},
};

pub const COMPRESSED_TOKEN_PROGRAM: Pubkey =
    pubkey!("cTokenmWW8bLPjZEBAUgYy3zKxQZW6VKi7bqNFEVv3m");
pub const LIGHT_SYSTEM_PROGRAM: Pubkey = pubkey!("SySTEM1eSU2p4BGQfQpimFEWWSC1XDFeun3Nqzz3rT7");
pub const ACCOUNT_COMPRESSION_PROGRAM: Pubkey =
    pubkey!("compr6CUsB5m2jS4Y3831ztGSTnDpnKJTKS95d64XVq");
pub const NOOP_PROGRAM: Pubkey = pubkey!("noopb9bkMVfRPU8AsbpTUg8AQkHtKwMYZiFUjNRtMmV");
/// PDA the compressed token program signs with when it calls the system program.
pub const CPI_AUTHORITY: Pubkey = pubkey!("GXtd2izAiMJPwMEjfgTRH3d7k9mjn4Jq3JrWFv9gySYy");
/// Registers the Light system program with the account compression program.
pub const REGISTERED_PROGRAM: Pubkey = pubkey!("35hkDgaAKwMCaxRz2ocSZ6NaUrtKkyNqU6c4RV3tYJRh");
pub const ACCOUNT_COMPRESSION_AUTHORITY: Pubkey =
    pubkey!("HwXnGK3tPkkVY6P439H2p68AxpeuWXd5PcrAxFpbmfbA");

const BATCH_COMPRESS: [u8; 8] = [0x41, 0xce, 0x65, 0x25, 0x93, 0x2a, 0xdd, 0x90];

/// The mint's first pool, and the only one this program uses.
pub fn token_pool(mint: &Pubkey) -> (Pubkey, u8) {
    Pubkey::find_program_address(&[b"pool", mint.as_ref()], &COMPRESSED_TOKEN_PROGRAM)
}

pub struct BatchCompress {
    pub payer: Pubkey,
    /// Owner of `source`. Signs.
    pub authority: Pubkey,
    pub mint: Pubkey,
    pub token_pool: Pubkey,
    pub token_pool_bump: u8,
    pub token_program: Pubkey,
    pub output_queue: Pubkey,
    pub source: Pubkey,
}

impl BatchCompress {
    pub fn instruction(&self, recipient: &Pubkey, amount: u64) -> Instruction {
        let mut data = Vec::with_capacity(61);
        data.extend_from_slice(&BATCH_COMPRESS);
        data.extend_from_slice(&49u32.to_le_bytes()); // length of what follows
        data.extend_from_slice(&1u32.to_le_bytes()); // one recipient
        data.extend_from_slice(recipient.as_ref());
        data.push(0); // amounts: None, the single amount below applies
        data.push(0); // lamports: None
        data.push(1); // amount: Some
        data.extend_from_slice(&amount.to_le_bytes());
        data.push(0); // pool index
        data.push(self.token_pool_bump);

        Instruction {
            program_id: COMPRESSED_TOKEN_PROGRAM,
            accounts: vec![
                AccountMeta::new(self.payer, true),
                AccountMeta::new_readonly(self.authority, true),
                AccountMeta::new_readonly(CPI_AUTHORITY, false),
                AccountMeta::new(self.mint, false),
                AccountMeta::new(self.token_pool, false),
                AccountMeta::new_readonly(self.token_program, false),
                AccountMeta::new_readonly(LIGHT_SYSTEM_PROGRAM, false),
                AccountMeta::new_readonly(REGISTERED_PROGRAM, false),
                AccountMeta::new_readonly(NOOP_PROGRAM, false),
                AccountMeta::new_readonly(ACCOUNT_COMPRESSION_AUTHORITY, false),
                AccountMeta::new_readonly(ACCOUNT_COMPRESSION_PROGRAM, false),
                AccountMeta::new(self.output_queue, false),
                AccountMeta::new_readonly(COMPRESSED_TOKEN_PROGRAM, false),
                AccountMeta::new_readonly(anchor_lang::system_program::ID, false),
                // The SOL pool, absent: no lamports are compressed.
                AccountMeta::new_readonly(COMPRESSED_TOKEN_PROGRAM, false),
                AccountMeta::new(self.source, false),
            ],
            data,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The whole payload, byte for byte as the official JavaScript SDK (0.23.3)
    /// built it for this recipient, amount and pool bump.
    #[test]
    fn the_instruction_matches_the_official_sdk() {
        let sdk = "41ce6525932add90\
            31000000\
            01000000\
            8b1af18bfc9fc119feece0717a3a08c9d1a361810932cca6198e2d5cd2c65e46\
            0000\
            010807060504030201\
            00fd";
        let sdk: Vec<u8> = (0..sdk.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&sdk[i..i + 2], 16).unwrap())
            .collect();
        let recipient = Pubkey::new_from_array(sdk[16..48].try_into().unwrap());

        let k = Pubkey::new_unique;
        let ix = BatchCompress {
            payer: k(),
            authority: k(),
            mint: k(),
            token_pool: k(),
            token_pool_bump: 0xfd,
            token_program: k(),
            output_queue: k(),
            source: k(),
        }
        .instruction(&recipient, 0x0102030405060708);

        assert_eq!(ix.data, sdk);
        assert_eq!(ix.accounts.len(), 16);
    }
}
