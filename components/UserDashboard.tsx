
import React, { useState, useEffect, useCallback, useRef } from 'react';
import { sessionHeaders } from './AuthContext';
import { CampaignHoldings } from './CampaignHoldings';
import { SectionCard } from './SectionCard';
import {
    WalletIcon,
    ArrowPathIcon,
    SparklesIcon,
    ShieldCheckIcon,
    BoltIcon,
    ChartBarIcon,
    ArrowUpRightIcon,
    CubeIcon,
    LoadingIcon,
    SignalIcon
} from './IconComponents';
import { useAuth } from './AuthContext';
import { dataHoraLocal, useLanguage } from './LanguageContext';
import { useNetwork } from './NetworkContext';
import { API_BASE_URL } from '../apiConfig';
import { signAction } from '../utils/actionSignature';
import { withdrawMessage } from '../utils/actionMessage';

const WatchedAddressesWidget: React.FC<{ onNavigate: (tab: string) => void }> = ({ onNavigate }) => {
    const { tFn: t } = useLanguage();
    const [summary, setSummary] = useState<any>(null);

    useEffect(() => {
        fetch(`${API_BASE_URL}/api/tracker/summary`)
            .then(r => r.ok ? r.json() : null)
            .then(data => data && setSummary(data))
            .catch(() => {});
    }, []);

    return (
        <div className="space-y-3">
            <div className="grid grid-cols-2 gap-2">
                {[
                    { icon: '👤', label: t('widgets.users'), value: summary?.users ?? 0 },
                    { icon: '⛏️', label: t('widgets.miners'), value: summary?.miners ?? 0 },
                    { icon: '🔗', label: t('widgets.hubs'), value: summary?.hubs ?? 0 },
                    { icon: '🏷️', label: t('widgets.custom'), value: summary?.custom ?? 0 },
                ].map((s, i) => (
                    <div key={i} className="p-3 bg-brand-bg/50 border border-brand-border/30 rounded-xl text-center">
                        <span className="text-sm">{s.icon}</span>
                        <p className="text-lg font-bold text-white font-mono">{s.value}</p>
                        <span className="text-[9px] font-bold text-brand-muted uppercase tracking-widest">{s.label}</span>
                    </div>
                ))}
            </div>
            <button
                onClick={() => onNavigate('Address Tracker')}
                className="w-full px-4 py-2.5 bg-brand-bg/60 border border-brand-border/30 rounded-xl text-xs font-bold text-brand-muted hover:text-brand-primary hover:border-brand-primary/30 transition-all flex items-center justify-center gap-2 uppercase tracking-widest"
            >
                <SignalIcon className="w-4 h-4" />
                {t('widgets.openTracker')}
            </button>
        </div>
    );
};

// Exportado para o painel da carteira usar o mesmo formulario.
//
// Duplicar isto seria duplicar caminho de dinheiro: o nonce vem do servidor,
// e uma segunda copia que esquecesse de busca-lo falharia so quando alguem
// transferisse duas vezes seguidas.
export const TransferWidget: React.FC<{ userAddress: string; onTransferSuccess: () => void }> = ({ userAddress, onTransferSuccess }) => {
    const { tFn: t } = useLanguage();
    const [receiver, setReceiver] = useState('');
    const [amount, setAmount] = useState('');
    // A key was asked for here once, held in state and written to localStorage in
    // the clear. No account this product creates has one — a guest address is
    // twenty random bytes, a wallet-derived one comes from a public key — so the
    // form could never work, and asking taught the exact habit that phishing
    // depends on. Anything left from then is swept on mount.
    useEffect(() => {
        try { localStorage.removeItem('fcn_private_key'); } catch { /* storage blocked */ }
    }, []);
    const [status, setStatus] = useState<{type: 'idle'|'loading'|'success'|'error', msg: string}>({type: 'idle', msg: ''});

    const handleTransfer = async () => {
        if (!receiver || !amount) return;
        setStatus({ type: 'loading', msg: t('transfer.processing') || 'Processing signature...' });
        try {
            // 1. Fetch current nonce
            const nonceRes = await fetch(`${API_BASE_URL}/api/user/${userAddress}/nonce`);
            const nonceData = await nonceRes.json();
            const txNonce = (nonceData.nonce || 0) + 1;

            // 2. Prepare payload
            const parsedAmount = parseFloat(amount);
            const payload = `7777:${txNonce}:${userAddress?.toLowerCase()}:${receiver.toLowerCase()}:${parsedAmount}`;

            // 3. The session says who may spend from this account. The server
            //    holds no key for it either, so a signature would prove nothing.

            // 4. Send Transaction
            const res = await fetch(`${API_BASE_URL}/api/transfer`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...sessionHeaders() },
                body: JSON.stringify({
                    sender: userAddress,
                    receiver: receiver,
                    amount: parsedAmount,
                    nonce: txNonce,
                })
            });
            const data = await res.json();
            if (res.ok) {
                setStatus({ type: 'success', msg: `${t('transfer.success')} ${data.tx_hash.substring(0, 16)}...` });
                setReceiver('');
                setAmount('');
                onTransferSuccess();
            } else {
                setStatus({ type: 'error', msg: data.detail || t('common.error') });
            }
        } catch (e: any) {
            console.error("Transfer Error:", e);
            setStatus({ type: 'error', msg: t('transfer.connError') });
        }
    };

    return (
        <div className="space-y-4">
            <div>
                <label className="text-[10px] font-bold text-brand-muted uppercase mb-1 block">{t('transfer.destAddress')}</label>
                <input 
                    type="text" 
                    value={receiver}
                    onChange={(e) => setReceiver(e.target.value)}
                    placeholder="0x..." 
                    className="w-full bg-brand-bg border border-brand-border rounded-xl px-4 py-2.5 text-sm text-white focus:border-brand-primary outline-none transition-all"
                />
            </div>
            <div>
                <label className="text-[10px] font-bold text-brand-muted uppercase mb-1 block">{t('transfer.amount')}</label>
                <input 
                    type="number" 
                    value={amount}
                    onChange={(e) => setAmount(e.target.value)}
                    placeholder="0.00" 
                    min="0.01"
                    step="0.01"
                    className="w-full bg-brand-bg border border-brand-border rounded-xl px-4 py-2.5 text-sm text-white focus:border-brand-primary outline-none transition-all"
                />
            </div>
            
            {status.msg && (
                <div className={`text-xs p-3 rounded-xl border font-bold ${status.type === 'error' ? 'bg-brand-error/10 text-brand-error border-brand-error/20' : status.type === 'success' ? 'bg-brand-success/10 text-brand-success border-brand-success/20' : 'text-brand-primary bg-brand-primary/10 border-brand-primary/20'}`}>
                    {status.msg}
                </div>
            )}

            <button
                onClick={handleTransfer}
                disabled={status.type === 'loading'}
                className="w-full px-4 py-3 bg-brand-primary text-brand-bg font-bold rounded-xl hover:bg-white hover:shadow-glow-primary transition-all active:scale-95 text-xs uppercase tracking-widest disabled:opacity-50 disabled:pointer-events-none mt-2 flex justify-center gap-2"
            >
                {status.type === 'loading' ? <LoadingIcon className="w-4 h-4 animate-spin" /> : <ArrowUpRightIcon className="w-4 h-4" />}
                {status.type === 'loading' ? t('transfer.processing') : t('transfer.transferBtn')}
            </button>
        </div>
    );
};


// ─── Staking Summary Widget ──────────────────────────────────────────────────
const StakingSummaryWidget: React.FC<{ userAddress: string; onNavigate: (tab: string) => void }> = ({ userAddress, onNavigate }) => {
    const [stakeData, setStakeData] = useState<{ locked: number; positions: number; yieldEst: number } | null>(null);
    const [loading, setLoading] = useState(true);

    useEffect(() => {
        if (!userAddress) return;
        const load = async () => {
            try {
                const res = await fetch(`${API_BASE_URL}/api/staking/positions/${userAddress}`);
                if (res.ok) {
                    const positions: any[] = await res.json();
                    const active = positions.filter(p => !p.is_spent);
                    setStakeData({
                        locked: active.reduce((s, p) => s + p.deposit_amount, 0),
                        positions: active.length,
                        yieldEst: active.reduce((s, p) => s + (p.accrued_yield ?? 0), 0),
                    });
                }
            } catch { /* silent */ } finally { setLoading(false); }
        };
        load();
        const iv = setInterval(load, 30_000);
        return () => clearInterval(iv);
    }, [userAddress]);

    if (loading) return <div className="flex items-center justify-center py-6 text-brand-muted gap-2"><LoadingIcon className="w-4 h-4 animate-spin" /><span className="text-xs">Carregando...</span></div>;

    const locked = stakeData?.locked ?? 0;
    const positions = stakeData?.positions ?? 0;
    const yieldEst = stakeData?.yieldEst ?? 0;

    return (
        <div className="space-y-3">
            <div className="grid grid-cols-3 gap-2">
                {[
                    { label: 'Travado', value: locked.toFixed(1), unit: '$CLAIM', color: 'text-brand-primary' },
                    { label: 'UTXOs', value: String(positions), unit: 'ativos', color: 'text-white' },
                    { label: 'Rendido', value: `+${yieldEst.toFixed(2)}`, unit: '$CLAIM', color: 'text-brand-success' },
                ].map((s, i) => (
                    <div key={i} className="p-3 bg-brand-bg/50 border border-brand-border/30 rounded-xl text-center">
                        <p className={`text-base font-bold font-mono ${s.color}`}>{s.value}</p>
                        <span className="text-[8px] font-bold text-brand-muted uppercase tracking-widest block">{s.label}</span>
                        <span className="text-[8px] text-brand-muted">{s.unit}</span>
                    </div>
                ))}
            </div>
            {positions === 0 && (
                <p className="text-[10px] text-brand-muted text-center italic">No active staking position.</p>
            )}
            <button
                onClick={() => onNavigate('Staking Vault')}
                className="w-full px-4 py-2.5 bg-brand-bg/60 border border-brand-border/30 rounded-xl text-xs font-bold text-brand-muted hover:text-brand-primary hover:border-brand-primary/30 transition-all flex items-center justify-center gap-2 uppercase tracking-widest"
            >
                <BoltIcon className="w-4 h-4" />
                Gerenciar Staking
            </button>
        </div>
    );
};

// ─── Main Dashboard ──────────────────────────────────────────────────────────
export const UserDashboard: React.FC<{ onNavigate: (tab: string) => void }> = ({ onNavigate }) => {
    const { tFn: t, lang, tri } = useLanguage();
    const { userAddress, isConnected, authMethod } = useAuth();
    const { metrics } = useNetwork();

    const [balanceClaim, setBalanceClaim] = useState<number>(0);
    const [reputation, setReputation] = useState<number>(85);
    // Quanto desta carteira esta travado como caucao de torneira. Zero para
    // quem nao tem torneira, que e a maioria das contas.
    const [lockedAsFaucet, setLockedAsFaucet] = useState<number>(0);
    // O que foi reivindicado e ainda nao entrou em bloco, e quantos nos
    // poderiam fecha-lo. Sem os dois a tela mostra 0,00 a quem acabou de
    // resolver a prova de trabalho, e a pessoa conclui que nao registrou.
    const [pending, setPending] = useState<{ amount: number; count: number; sealers: number }>(
        { amount: 0, count: 0, sealers: 0 });
    const [isLoading, setIsLoading] = useState(true);
    const [transactions, setTransactions] = useState<any[]>([]);
    const [refreshTick, setRefreshTick] = useState(0);
    // O que as torneiras parceiras devem a esta conta. O saque daqui antes so
    // existia no console da FaucetHub, pedindo para digitar o proprio endereco.
    const [faucetBalances, setFaucetBalances] = useState<any[]>([]);
    const [faucetMsg, setFaucetMsg] = useState<string | null>(null);
    const [sacando, setSacando] = useState<string | null>(null);

    // A caucao sai do saldo: ele cai no momento da trava e nao volta sozinho.
    // Sem este aviso o dono ve o proprio saldo encolher sem nada na tela
    // dizendo para onde foi, que e como um bug se parece.
    useEffect(() => {
        if (!isConnected || !userAddress) { setLockedAsFaucet(0); return; }
        let vivo = true;
        fetch(`${API_BASE_URL}/api/faucethub/faucets`)
            .then(r => r.ok ? r.json() : [])
            .then((lista: any[]) => {
                if (!vivo || !Array.isArray(lista)) return;
                const minhas = lista.filter(f =>
                    (f.wallet_address || "").toLowerCase() === userAddress.toLowerCase());
                setLockedAsFaucet(minhas.reduce((a, f) => a + (f.reserve || 0), 0));
            })
            .catch(() => { /* o painel nao quebra por causa disto */ });
        return () => { vivo = false; };
    }, [isConnected, userAddress, refreshTick]);

    useEffect(() => {
        if (!isConnected || !userAddress) { setFaucetBalances([]); return; }
        let vivo = true;
        fetch(`${API_BASE_URL}/api/faucethub/microclaim/balance/${userAddress}`)
            .then(r => r.ok ? r.json() : null)
            .then(d => { if (vivo) setFaucetBalances(d?.faucets ?? []); })
            .catch(() => { /* o painel nao quebra por causa disto */ });
        return () => { vivo = false; };
    }, [isConnected, userAddress, refreshTick]);

    const sacarDaTorneira = async (faucetWallet: string) => {
        if (!userAddress) return;
        setFaucetMsg(null);
        setSacando(faucetWallet);
        try {
            const user = userAddress.toLowerCase();
            const faucet = faucetWallet.toLowerCase();
            const sig = await signAction(authMethod, (ts) => withdrawMessage(user, faucet, ts));
            const res = await fetch(`${API_BASE_URL}/api/faucethub/microclaim/withdraw`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...sessionHeaders() },
                body: JSON.stringify({ user_wallet: user, faucet_wallet: faucet, ...sig }),
            });
            const data = await res.json();
            if (res.ok) {
                setFaucetMsg(tri(`Moved ${data.amount} $CLAIM to your FaucetChain balance.`,
                                 `${data.amount} $CLAIM foram para o seu saldo FaucetChain.`,
                                 `${data.amount} $CLAIM pasaron a tu saldo FaucetChain.`));
                setRefreshTick(t => t + 1);
            } else {
                setFaucetMsg(String(data.detail ?? res.status));
            }
        } catch (e: any) {
            setFaucetMsg(e?.message ?? String(e));
        } finally {
            setSacando(null);
        }
    };

    const fetchUserData = useCallback(async () => {
        if (!isConnected || !userAddress) return;
        setIsLoading(true);
        try {
            // Modo Soberano: sem consulta a redes externas (Sepolia desvinculada).
            // A carteira é usada apenas como identidade; o único ativo é o $CLAIM nativo.
            try {
                const resBalance = await fetch(`${API_BASE_URL}/api/user/${userAddress}/balance`);
                if (resBalance.ok) {
                    const bData = await resBalance.json();
                    setBalanceClaim(bData.total_claim ?? 0);
                    setPending({
                        amount: bData.pending_amount ?? 0,
                        count: bData.pending_count ?? 0,
                        sealers: bData.sealers_online ?? 0,
                    });
                } else { setBalanceClaim(0); }
            } catch { setBalanceClaim(0); }

            try {
                const [resTxs, resClaims, resMining] = await Promise.all([
                    fetch(`${API_BASE_URL}/api/address/${userAddress}/transactions`),
                    fetch(`${API_BASE_URL}/api/user/${userAddress}/claims`),
                    fetch(`${API_BASE_URL}/api/mining/rewards/${userAddress}`)
                ]);
                let allData: any[] = [];
                if (resTxs.ok) {
                    const txData = await resTxs.json();
                    allData.push(...txData.map((tx: any) => ({
                        id: tx.hash,
                        type: tx.tx_type === 'STAKE' || tx.tx_type === 'UNSTAKE' ? tx.tx_type
                            : tx.from_address?.toLowerCase() === userAddress.toLowerCase() ? 'SEND' : 'RECEIVE',
                        amount: tx.value, status: 'Confirmed',
                        time: dataHoraLocal(tx.timestamp * 1000), timestamp: tx.timestamp, hash: tx.hash
                    })));
                }
                if (resClaims.ok) {
                    const claimsData = await resClaims.json();
                    allData.push(...claimsData.map((c: any) => ({
                        id: c.tx_hash, type: 'MINT', amount: c.amount, status: 'Confirmed',
                        time: dataHoraLocal(c.timestamp * 1000), timestamp: c.timestamp, hash: c.tx_hash
                    })));
                }
                if (resMining.ok) {
                    const miningData = await resMining.json();
                    allData.push(...miningData.map((m: any) => ({
                        id: `mining_${m.epoch_id}`, type: 'MINING', amount: m.reward_amount, status: 'Confirmed',
                        time: dataHoraLocal(m.distributed_at * 1000), timestamp: m.distributed_at, hash: `Epoch #${m.epoch_id}`
                    })));
                }
                allData.sort((a, b) => b.timestamp - a.timestamp);
                // 10, not 5: a miner gets a MINING row every epoch, and five of
                // those pushed every stake out of sight.
                setTransactions(allData.slice(0, 10));
            } catch {
                setTransactions([]);
            }
            setReputation(Math.min(100, 75 + (metrics.blockHeight % 25)));
        } catch (error) {
            console.error('Error fetching user data:', error);
        } finally {
            setIsLoading(false);
        }
    }, [userAddress, isConnected, authMethod, metrics.blockHeight, metrics.currentReward]);

    // Initial fetch + auto-refresh every 30s
    useEffect(() => {
        fetchUserData();
        const iv = setInterval(fetchUserData, 30_000);
        return () => clearInterval(iv);
    }, [fetchUserData, refreshTick]);

    if (!isConnected) {
        // Era um quadro tracejado com "Access your ecosystem" e dois rotulos
        // (rede, consenso). Nao dizia o que o produto faz nem levava a lugar
        // nenhum, e e a primeira tela de quem chega.
        const passos: [string, string][] = [
            [tri('Click on a partner faucet', 'Clique numa torneira parceira', 'Clic en un grifo socio'),
             tri('Every claim is credited here, free and instant.', 'Cada claim é creditado aqui, grátis e na hora.', 'Cada claim se acredita aquí, gratis e inmediato.')],
            [tri('Settled on Solana', 'Liquidado na Solana', 'Liquidado en Solana'),
             tri('Credits close into a batch whose root the Solana program checks against the vault the sponsor funded.', 'Os créditos fecham num lote cuja raiz o programa da Solana confere contra o cofre do patrocinador.', 'Los créditos se cierran en un lote cuya raíz el programa de Solana verifica contra la bóveda del patrocinador.')],
            [tri('Withdrawn by you', 'Sacado por você', 'Retirado por ti'),
             tri('You sign with your wallet and the tokens leave the vault. Nobody else can release them.', 'Você assina com a sua carteira e os tokens saem do cofre. Ninguém mais consegue liberá-los.', 'Firmas con tu billetera y los tokens salen de la bóveda. Nadie más puede liberarlos.')],
        ];
        return (
            <div className="max-w-3xl mx-auto space-y-8 animate-fadeIn">
                <div className="space-y-3">
                    <h2 className="text-3xl md:text-4xl font-bold text-white tracking-tight text-balance">
                        {tri('Faucet rewards that settle on Solana', 'Recompensas de torneira que liquidam na Solana', 'Recompensas de grifo que se liquidan en Solana')}
                    </h2>
                    <p className="text-brand-muted text-lg leading-relaxed max-w-2xl">
                        {t('dashboard.welcomeDesc')}
                    </p>
                </div>
                <ol className="grid gap-3 md:grid-cols-3">
                    {passos.map(([titulo, desc], i) => (
                        <li key={i} className="rounded-2xl border border-brand-border/50 bg-brand-surface/40 p-5">
                            <span className="font-mono text-xs font-bold text-brand-primary">{String(i + 1).padStart(2, '0')}</span>
                            <p className="mt-2 font-bold text-white">{titulo}</p>
                            <p className="mt-1 text-sm text-brand-muted leading-relaxed">{desc}</p>
                        </li>
                    ))}
                </ol>
                <div className="flex flex-wrap gap-3">
                    <button
                        onClick={() => window.dispatchEvent(new Event('faucetchain:open-auth'))}
                        className="inline-flex items-center gap-2 min-h-[44px] px-6 rounded-xl text-sm font-black bg-brand-primary text-brand-bg hover:bg-white transition-colors"
                    >
                        <WalletIcon className="w-4 h-4" />
                        {t('wallet.connect')}
                    </button>
                    <button
                        onClick={() => onNavigate('Settlement Ledger')}
                        className="min-h-[44px] px-5 rounded-xl text-sm font-bold border border-brand-border text-brand-secondary hover:border-brand-primary/60 hover:text-white transition-colors"
                    >
                        {tri('See the settlement ledger', 'Ver o livro de liquidação', 'Ver el libro de liquidación')}
                    </button>
                    <button
                        onClick={() => onNavigate('Faucet')}
                        className="min-h-[44px] px-5 rounded-xl text-sm font-bold border border-brand-border text-brand-secondary hover:border-brand-primary/60 hover:text-white transition-colors"
                    >
                        {tri('Try the faucet', 'Testar a torneira', 'Probar el grifo')}
                    </button>
                </div>
            </div>
        );
    }

    return (
        <div className="space-y-8 animate-fadeIn">
            {/* Header: User Profile Summary */}
            {/* O cabeçalho carregava um halo `blur-3xl` atrás do título e um
                gradiente no ícone. Os dois faziam o bloco parecer flutuar sem
                dizer o que está acima do quê; a elevação agora é só a borda,
                declarada uma vez. Raio de 40px para 16px: 40 é o raio de um
                cartão de marketing, não de um painel que se lê. */}
            <div className="rise flex flex-col md:flex-row justify-between items-start md:items-center gap-6 bg-brand-surface border border-brand-border/50 p-8 rounded-2xl">
                <div className="flex items-center gap-5">
                    <div className="w-14 h-14 rounded-xl bg-brand-bg border border-brand-primary/25 flex items-center justify-center flex-none">
                        <CubeIcon className="w-7 h-7 text-brand-primary" />
                    </div>
                    <div className="min-w-0">
                        {/* O peso vem da escala, não de pôr font-bold em tudo:
                            quando todo título é o mais pesado que existe, nenhum
                            é. */}
                        <h2 className="text-2xl font-bold text-white tracking-tight">{t('dashboard.title')}</h2>
                        <div className="flex items-center gap-2 mt-1.5">
                            <span className="text-xs font-mono text-brand-mid break-all">
                                {userAddress?.substring(0, 10)}…{userAddress?.substring(userAddress.length - 8)}
                            </span>
                            {authMethod === 'WALLET' && (
                                <ShieldCheckIcon className="w-4 h-4 text-brand-success flex-none" />
                            )}
                        </div>
                    </div>
                </div>

                <div className="flex gap-3 flex-none">
                    <button
                        onClick={() => onNavigate('Faucet')}
                        className="px-6 py-3 bg-brand-primary text-brand-bg font-semibold rounded-xl hover:bg-white transition-colors active:scale-[0.98] text-sm"
                    >
                        {t('dashboard.validateMerit')}
                    </button>
                    {/* Vincular conta mora aqui, no topo do painel da pessoa.
                        Estava so no menu lateral, que lista areas da rede, e
                        de la saiu -- mas essa tela nao e uma area, e a conta
                        de quem olha, e e aqui que ela ja esta olhando. O
                        escudo do painel da carteira continua levando ao mesmo
                        lugar. */}
                    <button
                        onClick={() => onNavigate('Privacy')}
                        className="px-5 py-3 bg-brand-bg border border-brand-border rounded-xl text-brand-secondary hover:text-brand-primary hover:border-brand-primary/40 transition-colors text-sm font-semibold inline-flex items-center gap-2 whitespace-nowrap"
                    >
                        <ShieldCheckIcon className="w-4 h-4" />
                        {t('dashboard.accounts')}
                    </button>
                    <button
                        onClick={() => { setRefreshTick(t => t + 1); }}
                        className="p-3 bg-brand-bg border border-brand-border rounded-xl text-brand-muted hover:text-brand-primary hover:border-brand-primary/40 transition-colors"
                        title="Refresh"
                    >
                        <ArrowPathIcon className="w-5 h-5" />
                    </button>
                </div>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-3 gap-8 rise rise-2">
                {/* Left Column: Balances & Stats */}
                <div className="lg:col-span-1 space-y-6">
                    <SectionCard title={t('dashboard.portfolio')} icon={<ChartBarIcon className="w-5 h-5 text-brand-primary" />}>
                        <div className="space-y-4">
                            <div className="p-5 bg-brand-bg/50 border border-brand-border/40 rounded-2xl group hover:border-brand-primary/30 transition-all">
                                <div className="flex justify-between items-start mb-2">
                                    <span className="text-[10px] font-bold text-brand-muted uppercase">{t('dashboard.nativeGas')}</span>
                                    <span className="text-[10px] bg-brand-border/50 px-2 py-0.5 rounded-md">Gasless L1</span>
                                </div>
                                <div className="text-3xl font-bold text-white font-mono tabular">$0 <span className="text-sm font-bold text-brand-muted">GAS</span></div>
                            </div>

                            <div className="p-5 bg-brand-primary/5 border border-brand-primary/20 rounded-2xl group hover:border-brand-primary/50 transition-all">
                                <div className="flex justify-between items-start mb-2">
                                    <span className="text-[10px] font-bold text-brand-primary uppercase">{t('dashboard.merit')}</span>
                                    <SparklesIcon className="w-4 h-4 text-brand-primary animate-pulse" />
                                </div>
                                <div className="text-3xl font-bold text-brand-primary font-mono tabular">{balanceClaim.toFixed(2)} <span className="text-sm font-bold text-brand-muted">$CLAIM</span></div>
                                {/* Aqui ficava "~${(balanceClaim * 0.12).toFixed(2)}": doze
                                    centavos por $CLAIM, escritos a mao. Nenhum mercado
                                    precifica este token, entao qualquer numero em dolar
                                    aqui e um numero que o usuario nao consegue realizar. */}
                                {/* Um claim resolvido e nao selado some da tela se so
                                    mostrarmos o saldo: o numero fica 0,00 e quem acabou de
                                    fazer a prova de trabalho conclui que nao registrou. */}
                                {pending.amount > 0 && (
                                    <div className={`mt-3 p-2.5 rounded-lg border ${pending.sealers > 0
                                        ? 'bg-sky-500/10 border-sky-500/30'
                                        : 'bg-amber-500/10 border-amber-500/30'}`}>
                                        <p className={`text-[10px] font-bold uppercase tracking-wide ${pending.sealers > 0 ? 'text-sky-400' : 'text-amber-400'}`}>
                                            {t('dashboard.pendingTitle')}
                                        </p>
                                        <p className={`text-lg font-bold font-mono mt-0.5 ${pending.sealers > 0 ? 'text-sky-300' : 'text-amber-300'}`}>
                                            {pending.amount.toFixed(2)} <span className="text-[10px] font-bold">$CLAIM</span>
                                        </p>
                                        <p className={`text-[10px] leading-relaxed mt-1 ${pending.sealers > 0 ? 'text-sky-200/80' : 'text-amber-200/80'}`}>
                                            {pending.sealers > 0
                                                ? t('dashboard.pendingSealing')
                                                : t('dashboard.pendingNoSealer')}
                                        </p>
                                    </div>
                                )}
                                {lockedAsFaucet > 0 && (
                                    <div className="mt-3 p-2.5 bg-amber-500/10 border border-amber-500/30 rounded-lg">
                                        <p className="text-[10px] font-bold text-amber-400 uppercase tracking-wide">
                                            {t('dashboard.lockedTitle')}
                                        </p>
                                        <p className="text-lg font-bold text-amber-300 font-mono mt-0.5">
                                            {lockedAsFaucet.toFixed(2)} <span className="text-[10px] font-bold">$CLAIM</span>
                                        </p>
                                        <p className="text-[10px] text-amber-200/80 leading-relaxed mt-1">
                                            {t('dashboard.lockedBody')}
                                        </p>
                                    </div>
                                )}
                                {/* Sempre visivel: escondido com saldo zero, ninguem sabia
                                    que o saque das torneiras parceiras existia. */}
                                    <div className="mt-3 p-2.5 bg-emerald-500/10 border border-emerald-500/30 rounded-lg">
                                        <p className="text-[10px] font-bold text-emerald-400 uppercase tracking-wide">
                                            {tri('Waiting in partner faucets', 'Parado nas torneiras parceiras', 'Esperando en los grifos socios')}
                                        </p>
                                        {faucetBalances.length === 0 && (
                                            <p className="text-[10px] text-emerald-200/70 mt-1">
                                                {tri('Nothing waiting in partner faucets.', 'Nenhum saldo parado nas torneiras parceiras.', 'Nada esperando en los grifos socios.')}
                                            </p>
                                        )}
                                        {faucetBalances.map(f => (
                                            <div key={f.faucet_wallet} className="flex items-center justify-between gap-2 mt-2">
                                                <div className="min-w-0">
                                                    <p className="text-xs font-bold text-white truncate">{f.faucet_name}</p>
                                                    <p className="text-sm font-bold text-emerald-300 font-mono">
                                                        {Number(f.virtual_balance).toFixed(2)} <span className="text-[10px]">$CLAIM</span>
                                                    </p>
                                                    {f.invalid_faucet_wallet ? (
                                                        <p className="text-[10px] text-amber-300/90">
                                                            {tri('This faucet is misconfigured; withdrawals are paused.', 'Esta torneira está mal configurada; o saque está pausado.', 'Este grifo está mal configurado; el retiro está pausado.')}
                                                        </p>
                                                    ) : !f.can_withdraw && (
                                                        <p className="text-[10px] text-emerald-200/70">
                                                            {tri(`Minimum ${f.min_withdraw}`, `Mínimo ${f.min_withdraw}`, `Mínimo ${f.min_withdraw}`)}
                                                        </p>
                                                    )}
                                                </div>
                                                <button
                                                    disabled={!f.can_withdraw || sacando !== null}
                                                    onClick={() => sacarDaTorneira(f.faucet_wallet)}
                                                    className="shrink-0 px-3 py-1.5 rounded-lg text-[11px] font-bold border border-emerald-500/50 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25 disabled:opacity-40 disabled:cursor-not-allowed"
                                                >
                                                    {sacando === f.faucet_wallet
                                                        ? '...'
                                                        : tri('Bring to my balance', 'Trazer para meu saldo', 'Traer a mi saldo')}
                                                </button>
                                            </div>
                                        ))}
                                        {faucetMsg && <p className="text-[10px] text-emerald-100 mt-2 break-words">{faucetMsg}</p>}
                                    </div>
                                <div className="mt-4 pt-4 border-t border-brand-primary/10">
                                    <span className="text-[10px] text-brand-muted leading-relaxed block">
                                        {t('dashboard.claimNoPrice')}
                                    </span>
                                </div>
                            </div>
                        </div>
                    </SectionCard>

                    {/* Staking logo abaixo do saldo: no fim da coluna ele ficava
                        depois do extrato inteiro de campanha. O envio P2P saiu
                        daqui porque o painel da carteira, no endereco do
                        cabecalho, ja abre o mesmo TransferWidget. */}
                    <SectionCard title={t('dashboard.myStaking')} icon={<BoltIcon className="w-5 h-5 text-brand-accent" />}>
                        <StakingSummaryWidget userAddress={userAddress} onNavigate={onNavigate} />
                    </SectionCard>

                    <SectionCard title={t('dashboard.reputation')} icon={<ShieldCheckIcon className="w-5 h-5 text-brand-accent" />}>
                        <div className="text-center p-4">
                            <div className="relative inline-block mb-6">
                                <svg className="w-32 h-32 transform -rotate-90">
                                    <circle cx="64" cy="64" r="58" stroke="currentColor" strokeWidth="8" fill="transparent" className="text-brand-border" />
                                    <circle cx="64" cy="64" r="58" stroke="currentColor" strokeWidth="8" fill="transparent" strokeDasharray={364} strokeDashoffset={364 - (364 * reputation / 100)} className="text-brand-primary transition-all duration-1000" />
                                </svg>
                                <div className="absolute inset-0 flex flex-col items-center justify-center">
                                    <span className="text-2xl font-bold text-white tabular">{reputation}%</span>
                                    <span className="text-[8px] font-bold text-brand-muted uppercase">Auditado</span>
                                </div>
                            </div>
                            <p className="text-xs text-brand-muted italic leading-relaxed px-4">
                                {t('dashboard.reputationDesc')}
                            </p>
                        </div>
                    </SectionCard>

                    {/* Watched Addresses Quick-View */}
                    <SectionCard title={t('dashboard.watchedAddresses')} icon={<SignalIcon className="w-5 h-5 text-brand-accent" />}>
                        <WatchedAddressesWidget onNavigate={onNavigate} />
                    </SectionCard>
                </div>

                {/* Right Column: Activity & Insights */}
                <div className="lg:col-span-2 space-y-8">
                    {/* O saldo de $CLAIM e a unidade interna desta rede. O que
                        carrega valor vem de campanha, e nao aparecia em tela nenhuma:
                        o usuario clicava, ganhava token de alguem, e nao ficava
                        sabendo. Fica na coluna larga porque o extrato tem quatro
                        colunas e, na estreita, o valor caia fora do recorte. */}
                    <CampaignHoldings userAddress={userAddress} />

                    <SectionCard title={t('dashboard.recentActivity')} icon={<BoltIcon className="w-5 h-5 text-brand-accent" />}>
                        <div className="space-y-3">
                            {isLoading ? (
                                <div className="py-20 flex flex-col items-center justify-center text-brand-muted gap-4">
                                    <LoadingIcon className="w-8 h-8 animate-spin" />
                                    <span className="text-xs font-bold uppercase tracking-widest">{t('dashboard.syncing')}</span>
                                </div>
                            ) : (
                                transactions.map(tx => (
                                    <div key={tx.id} className="flex items-center justify-between p-4 bg-brand-surface/40 hover:bg-brand-bg/40 border border-brand-border/30 rounded-xl transition-all group">
                                        <div className="flex items-center gap-4">
                                            <div className={`p-2 rounded-lg ${tx.type === 'MINT' ? 'bg-brand-success/10 text-brand-success' :
                                                tx.type === 'STAKE' || tx.type === 'UNSTAKE' ? 'bg-brand-primary/10 text-brand-primary' :
                                                    'bg-brand-accent/10 text-brand-accent'
                                                }`}>
                                                {tx.type === 'MINT' ? <SparklesIcon className="w-4 h-4" /> :
                                                    tx.type === 'STAKE' || tx.type === 'UNSTAKE' ? <BoltIcon className="w-4 h-4" /> :
                                                        <ArrowUpRightIcon className="w-4 h-4" />}
                                            </div>
                                            <div>
                                                <div className="text-xs font-bold text-white uppercase tracking-tight">{tx.type} {tx.amount} $CLAIM</div>
                                                <div className="text-[10px] text-brand-muted font-mono">{tx.hash} • {tx.time}</div>
                                            </div>
                                        </div>
                                        <div className="flex flex-col items-end">
                                            <span className="px-2 py-0.5 bg-brand-success/10 text-brand-success text-[9px] font-bold border border-brand-success/20 rounded-md">
                                                {tx.status}
                                            </span>
                                            <ArrowUpRightIcon className="w-3 h-3 text-brand-muted mt-2 opacity-0 group-hover:opacity-100 transition-all" />
                                        </div>
                                    </div>
                                ))
                            )}
                        </div>
                    </SectionCard>
                </div>
            </div>
        </div>
    );
};
