import { PublicKey, Transaction } from '@solana/web3.js';
import { keccak256 } from 'ethers';

// Phantom and Solflare both inject a provider that speaks this much. The type
// and the lookup live here because two screens need them: signing in, and
// withdrawing.
export interface SolanaProvider {
    publicKey?: { toString(): string };
    // `onlyIfTrusted` restores an approval the user already gave this origin
    // without showing them a popup. It rejects when there is none, which is the
    // signal to ask properly.
    connect(options?: { onlyIfTrusted?: boolean }): Promise<{ publicKey: { toString(): string } }>;
    signTransaction(transaction: Transaction): Promise<Transaction>;
    // Signs and sends through the wallet's own RPC. The faucet's vault screen
    // uses it: the faucet pays its own fee, so no server needs to relay.
    signAndSendTransaction?(transaction: Transaction): Promise<unknown>;
    signMessage(message: Uint8Array, display?: string): Promise<{ signature: Uint8Array }>;
}

declare global {
    interface Window {
        solana?: SolanaProvider & { isPhantom?: boolean };
        solflare?: SolanaProvider;
    }
}

// ── Wallet Standard ──────────────────────────────────────────────────────
// MetaMask (and Backpack, and others) offer Solana accounts without injecting
// window.solana: they announce themselves through the Wallet Standard, two
// window events. The page says it is ready; each wallet calls register(). Only
// the shapes this site uses are typed here, so no library is needed.

interface StandardAccount { address: string }
interface StandardWallet {
    name: string;
    icon: string;
    chains: readonly string[];
    accounts: readonly StandardAccount[];
    features: Record<string, any>;  // eslint-disable-line @typescript-eslint/no-explicit-any
}

export interface SolanaWalletOption { name: string; icon: string | null; provider: SolanaProvider }

// The demo runs on devnet; a mainnet deployment changes this one string.
const CHAIN = 'solana:devnet';
const standard: StandardWallet[] = [];
const listeners = new Set<() => void>();

function register(...wallets: StandardWallet[]) {
    for (const w of wallets) {
        const solana = w.chains.some(c => c.startsWith('solana:'));
        if (solana && w.features['standard:connect'] && w.features['solana:signMessage']
            && !standard.some(x => x.name === w.name)) standard.push(w);
    }
    listeners.forEach(fn => fn());
    return () => {};
}

if (typeof window !== 'undefined') {
    const api = { register };
    window.addEventListener('wallet-standard:register-wallet',
        (e) => (e as CustomEvent<(a: typeof api) => void>).detail(api));
    window.dispatchEvent(new CustomEvent('wallet-standard:app-ready', { detail: api }));
}

/** Calls `fn` whenever a wallet announces itself late. Returns the unsubscribe. */
export function onSolanaWalletsChange(fn: () => void): () => void {
    listeners.add(fn);
    return () => { listeners.delete(fn); };
}

// Speaks SolanaProvider on top of a Wallet Standard wallet, so the screens that
// already talk to Phantom need no second code path.
function adapt(w: StandardWallet): SolanaProvider {
    const account = () => {
        const a = w.accounts[0];
        if (!a) throw new Error(`${w.name}: no Solana account connected`);
        return a;
    };
    const bytes = (tx: Transaction) => tx.serialize({ requireAllSignatures: false, verifySignatures: false });
    return {
        get publicKey() { return w.accounts[0] ? { toString: () => w.accounts[0].address } : undefined; },
        async connect(options) {
            const { accounts } = await w.features['standard:connect'].connect({ silent: !!options?.onlyIfTrusted });
            const a = accounts?.[0] ?? w.accounts[0];
            if (!a) throw new Error(`${w.name}: not connected`);
            return { publicKey: { toString: () => a.address } };
        },
        async signMessage(message) {
            const [out] = await w.features['solana:signMessage'].signMessage({ account: account(), message });
            return { signature: out.signature };
        },
        async signTransaction(tx) {
            const f = w.features['solana:signTransaction'];
            if (!f) throw new Error(`${w.name} cannot sign transactions`);
            const [out] = await f.signTransaction({ account: account(), transaction: bytes(tx), chain: CHAIN });
            return Transaction.from(out.signedTransaction);
        },
        signAndSendTransaction: w.features['solana:signAndSendTransaction']
            ? (tx) => w.features['solana:signAndSendTransaction'].signAndSendTransaction(
                { account: account(), transaction: bytes(tx), chain: CHAIN })
            : undefined,
    };
}

/**
 * Every Solana wallet this browser offers, one entry each. Phantom and Solflare
 * keep their injected provider, the one every screen was tested with; the rest
 * come from the Wallet Standard.
 */
export function solanaWallets(): SolanaWalletOption[] {
    const list: SolanaWalletOption[] = [];
    if (window.solana?.isPhantom) list.push({ name: 'Phantom', icon: null, provider: window.solana });
    if (window.solflare) list.push({ name: 'Solflare', icon: null, provider: window.solflare });
    for (const w of standard) {
        const known = list.find(o => o.name === w.name);
        if (known) known.icon = w.icon;
        else list.push({ name: w.name, icon: w.icon, provider: adapt(w) });
    }
    return list;
}

// The wallet chosen at sign-in, so payouts and the vault ask the same one.
const ESCOLHA = 'faucetchain.solanaWallet';

export function chooseSolanaWallet(name: string): void {
    try { localStorage.setItem(ESCOLHA, name); } catch { /* storage blocked: falls back below */ }
}

export function solanaProvider(): SolanaProvider | null {
    const all = solanaWallets();
    let chosen: string | null = null;
    try { chosen = localStorage.getItem(ESCOLHA); } catch { /* none */ }
    return all.find(o => o.name === chosen)?.provider
        ?? window.solana ?? window.solflare ?? all[0]?.provider ?? null;
}

/**
 * Whether this is a phone or tablet browser.
 *
 * It matters because the remedy for "no wallet" is not the same on the two.
 * On a desktop, no provider means no extension installed, and installing one
 * fixes it. On a phone, Phantom is an app and injects nothing into Chrome or
 * Safari — telling someone to install it is useless advice to someone who
 * very likely already has it.
 */
export function isMobileBrowser(): boolean {
    if (typeof navigator === 'undefined') return false;
    if (/Android|iPhone|iPad|iPod/i.test(navigator.userAgent)) return true;
    // An iPad asking for the desktop site reports itself as a Mac. Touch points
    // are what still give it away.
    return /Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1;
}

/**
 * Phantom's documented deeplink for opening a page inside its own browser,
 * which is the one place on a phone where the provider exists.
 *
 * Both parameters are required and both are URL-encoded: `url` is the page to
 * open, `ref` says who asked. The host is phantom.com; the older phantom.app
 * keeps the same path.
 *
 * https://docs.phantom.com/phantom-deeplinks/other-methods/browse
 */
export function phantomBrowseLink(target?: string): string {
    const url = encodeURIComponent(target ?? window.location.href);
    const ref = encodeURIComponent(window.location.origin);
    return `https://phantom.com/ul/browse/${url}?ref=${ref}`;
}

/**
 * The account that will sign, after making sure the wallet has authorized this
 * tab to ask.
 *
 * Phantom answers signTransaction with "The requested method and/or account has
 * not been authorized by the user" when nothing connected first. A page reload
 * clears that authorization while the server-side link survives, so a screen
 * that decides what to offer from the link alone will happily show a button
 * that cannot work.
 *
 * `known` is the account this tab already connected to, when it has; passing it
 * avoids a second round trip to the wallet.
 */
export async function connectedSigner(
    provider: SolanaProvider,
    known?: string | null
): Promise<string> {
    if (known) return known;
    // Silent when the user already trusted this origin; rejects when they have
    // not, which is when it is right to show them a popup.
    const restored = await provider.connect({ onlyIfTrusted: true }).catch(() => null);
    const { publicKey } = restored ?? (await provider.connect());
    return publicKey.toString();
}

/**
 * Base64 of the raw 64-byte signature — the encoding the API expects, and the
 * reason the browser needs no base58 library.
 */
export function encodeSignature(signature: Uint8Array): string {
    return btoa(String.fromCharCode(...signature));
}

/**
 * The FaucetChain address that belongs to a Solana wallet: the last 20 bytes of
 * keccak256 over the public key, which is how Ethereum derives an address from
 * one. The wallet is the account, so the same Phantom reaches the same account
 * anywhere, with no password to lose.
 *
 * The browser asks the server which account a wallet signs in as rather than
 * deriving it, because a wallet already linked elsewhere signs in there instead.
 * This stays as the readable statement of the rule, and as the half that
 * scripts/check_messages.py compares against the server's.
 *
 * api_server.address_from_solana_wallet is the other half of this, and
 * scripts/check_messages.py compares them. If the two ever disagree, the browser
 * signs for one account and the server checks another, and sign-in fails with a
 * message about signatures that points nowhere near the cause.
 */
export function accountFromWallet(solanaAddress: string): string {
    return '0x' + keccak256(new PublicKey(solanaAddress).toBytes()).slice(-40);
}
