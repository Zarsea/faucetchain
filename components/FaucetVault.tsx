import React, { useCallback, useEffect, useState } from 'react';
import { Transaction } from '@solana/web3.js';
import { API_BASE_URL } from '../apiConfig';
import { sessionHeaders } from './AuthContext';
import { numeroLocal, useLanguage } from './LanguageContext';
import { signAction } from '../utils/actionSignature';
import { faucetBudgetMessage, faucetCampaignMessage } from '../utils/actionMessage';
import { connectedSigner, solanaProvider } from '../utils/solanaWallet';

// Passo 4: a torneira abre o proprio cofre na Solana, enche, e diz quanto dele
// pode ser prometido por mes. O servidor monta a transacao sem assinar; quem
// assina e paga a taxa e a carteira Solana da torneira, na Phantom. O total do
// orcamento nao e digitado: o servidor le o cofre na cadeia.

interface Token { mint: string; symbol: string; decimals: number }
interface Campanha { campaign_id: number; mint: string; vault: number; paid: number }
type Tri = (en: string, pt: string, es: string) => string;

const espera = (ms: number) => new Promise(r => setTimeout(r, ms));

const FaucetVault: React.FC<{ faucet: string; authMethod: string | null; classes: Record<string, string> }> = ({ faucet, authMethod, classes }) => {
    const { tri } = useLanguage();
    const { panel, panelHead, h2, label, well, btnGhost, btnPrimary, field } = classes;
    const [sol, setSol] = useState<string | null | undefined>(undefined);
    const [tokens, setTokens] = useState<Token[]>([]);
    const [campanhas, setCampanhas] = useState<Campanha[]>([]);
    const [mint, setMint] = useState('');
    const [valor, setValor] = useState('');
    const [mensal, setMensal] = useState('');
    const [ocupado, setOcupado] = useState<string | null>(null);
    const [erro, setErro] = useState<string | null>(null);

    const token = (m: string) => tokens.find(t => t.mint === m);
    const base = (v: string, m: string) => Math.round(parseFloat(v) * 10 ** (token(m)?.decimals ?? 0));
    const humano = (v: number, m: string) => numeroLocal(v / 10 ** (token(m)?.decimals ?? 0), { maximumFractionDigits: 6 });

    const carregar = useCallback(async () => {
        const link = await fetch(`${API_BASE_URL}/api/solana/link/${faucet}`, { headers: sessionHeaders() });
        const endereco = link.ok ? (await link.json()).solana_address as string : null;
        setSol(endereco);
        const t = await fetch(`${API_BASE_URL}/api/solana/tokens`).then(r => r.json());
        setTokens((t.tokens || []).filter((x: { settleable: number }) => x.settleable));
        if (!endereco) return;
        const c = await fetch(`${API_BASE_URL}/api/solana/campaigns`).then(r => r.json());
        const minhas = (c.campaigns || []).filter((x: { sponsor: string; retired_at: number | null }) => x.sponsor === endereco && !x.retired_at);
        setCampanhas(await Promise.all(minhas.map(async (x: { campaign_id: number; mint: string }) => {
            const l = await fetch(`${API_BASE_URL}/api/solana/ledger/${x.campaign_id}`).then(r => r.json()).catch(() => ({}));
            return { campaign_id: x.campaign_id, mint: x.mint, vault: l.on_chain?.vault_amount ?? 0, paid: l.on_chain?.paid ?? 0 };
        })));
    }, [faucet]);

    useEffect(() => { carregar().catch(() => setSol(null)); }, [carregar]);

    // Assina e envia pela Phantom. A carteira conectada tem de ser a vinculada:
    // a transacao ja vem com ela como pagadora, e outra assinatura nao serve.
    const enviar = async (b64: string) => {
        const provider = solanaProvider();
        if (!provider?.signAndSendTransaction) throw new Error(tri('Open Phantom or Solflare to sign.', 'Abra a Phantom ou a Solflare para assinar.', 'Abra Phantom o Solflare para firmar.'));
        const quem = await connectedSigner(provider);
        if (quem !== sol) throw new Error(tri(`Switch the wallet to ${sol}, the one linked to this faucet.`, `Troque a carteira para ${sol}, a vinculada a esta torneira.`, `Cambie la billetera a ${sol}, la vinculada a este grifo.`));
        await provider.signAndSendTransaction(Transaction.from(Uint8Array.from(atob(b64), ch => ch.charCodeAt(0))));
    };

    const preparar = async (params: Record<string, string | number>) => {
        const q = new URLSearchParams({ wallet_address: faucet, ...Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])) });
        const r = await fetch(`${API_BASE_URL}/api/faucethub/campaign/prepare?${q}`);
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || 'prepare failed');
        return d as { transaction: string; campaign_id: number };
    };

    const orcamento = async (cid: number, cap: number) => {
        const sig = await signAction(authMethod, ts => faucetBudgetMessage(faucet, cid, cap, ts));
        const r = await fetch(`${API_BASE_URL}/api/faucethub/campaign/${cid}/budget`, {
            method: 'POST', headers: { 'Content-Type': 'application/json', ...sessionHeaders() },
            body: JSON.stringify({ wallet_address: faucet, monthly_cap: cap, ...sig }),
        });
        if (!r.ok) throw new Error((await r.json()).detail || 'budget failed');
    };

    const rodar = async (etapa: string, fn: () => Promise<void>) => {
        setOcupado(etapa); setErro(null);
        try { await fn(); await carregar(); } catch (e) { setErro(e instanceof Error ? e.message : String(e)); }
        finally { setOcupado(null); }
    };

    const abrir = () => rodar('abrir', async () => {
        const cap = base(mensal, mint);
        const p = await preparar({ mint, amount: base(valor, mint), monthly_cap: cap });
        await enviar(p.transaction);
        // A campanha so existe para o servidor quando a cadeia confirma; ate la
        // o registro e recusado. Tenta por ~1 minuto.
        const sig = await signAction(authMethod, ts => faucetCampaignMessage(faucet, p.campaign_id, sol!, ts));
        for (let i = 0; ; i++) {
            const r = await fetch(`${API_BASE_URL}/api/faucethub/campaign`, {
                method: 'POST', headers: { 'Content-Type': 'application/json', ...sessionHeaders() },
                body: JSON.stringify({ wallet_address: faucet, campaign_id: p.campaign_id, ...sig }),
            });
            if (r.ok) break;
            if (i >= 20) throw new Error((await r.json()).detail || 'register failed');
            await espera(3000);
        }
        await orcamento(p.campaign_id, cap);
        setValor(''); setMensal('');
    });

    const encher = (c: Campanha, add: string, cap: string) => rodar(`c${c.campaign_id}`, async () => {
        if (parseFloat(add) > 0) {
            const p = await preparar({ mint: c.mint, amount: base(add, c.mint), campaign_id: c.campaign_id });
            await enviar(p.transaction);
            // O orcamento le o cofre; espera o deposito aparecer nele.
            for (let i = 0; i < 20; i++) {
                const l = await fetch(`${API_BASE_URL}/api/solana/ledger/${c.campaign_id}`).then(r => r.json()).catch(() => ({}));
                if ((l.on_chain?.vault_amount ?? 0) > c.vault) break;
                await espera(3000);
            }
        }
        await orcamento(c.campaign_id, base(cap, c.mint));
    });

    if (sol === undefined) return null;
    return (
        <section className={panel}>
            <div className={panelHead}>
                <h2 className={h2}>{tri('Solana vault', 'Cofre na Solana', 'Bóveda en Solana')}</h2>
            </div>
            <div className="p-5 sm:p-6 space-y-4">
                {!sol ? (
                    <p className="text-brand-muted text-sm">
                        {tri('Link a Solana wallet to this account first, on the payouts screen. The vault is opened and paid for by that wallet.',
                            'Vincule primeiro uma carteira Solana a esta conta, na tela de pagamentos. O cofre é aberto e pago por essa carteira.',
                            'Vincule primero una billetera Solana a esta cuenta, en la pantalla de pagos. La bóveda la abre y la paga esa billetera.')}
                    </p>
                ) : (
                    <>
                        <p className="text-brand-muted text-[11px] font-mono break-all">{sol}</p>
                        {campanhas.map(c => <LinhaCampanha key={c.campaign_id} c={c} simbolo={token(c.mint)?.symbol ?? ''} humano={humano}
                            ocupado={ocupado === `c${c.campaign_id}`} onSalvar={(a, m) => encher(c, a, m)} classes={{ well, label, field, btnGhost }} tri={tri} />)}
                        <div className={well}>
                            <p className={label}>{tri('Open a new vault', 'Abrir um cofre novo', 'Abrir una bóveda nueva')}</p>
                            <div className="grid sm:grid-cols-3 gap-2 mt-2">
                                <select className={field} value={mint} onChange={e => setMint(e.target.value)}>
                                    <option value="">{tri('Token', 'Token', 'Token')}</option>
                                    {tokens.map(t => <option key={t.mint} value={t.mint}>{t.symbol}</option>)}
                                </select>
                                <input className={field} type="number" min="0" step="any" value={valor} onChange={e => setValor(e.target.value)}
                                    placeholder={tri('Deposit', 'Depósito', 'Depósito')} />
                                <input className={field} type="number" min="0" step="any" value={mensal} onChange={e => setMensal(e.target.value)}
                                    placeholder={tri('Monthly cap', 'Teto mensal', 'Tope mensual')} />
                            </div>
                            <button className={`${btnPrimary} mt-3`} disabled={!mint || !(parseFloat(valor) > 0) || !(parseFloat(mensal) > 0) || !!ocupado} onClick={abrir}>
                                {ocupado === 'abrir' ? tri('Waiting for Solana…', 'Esperando a Solana…', 'Esperando a Solana…') : tri('Open and fund', 'Abrir e encher', 'Abrir y llenar')}
                            </button>
                        </div>
                        <p className="text-brand-muted text-[11px] leading-relaxed">
                            {tri('Your wallet signs and pays the network fee. The monthly cap is how much of the vault may be promised to your users each month; the total is what the vault holds, read on Solana.',
                                'Sua carteira assina e paga a taxa da rede. O teto mensal é quanto do cofre pode ser prometido aos seus usuários por mês; o total é o que o cofre tem, lido na Solana.',
                                'Su billetera firma y paga la tarifa de la red. El tope mensual es cuánto de la bóveda puede prometerse a sus usuarios por mes; el total es lo que la bóveda tiene, leído en Solana.')}
                        </p>
                    </>
                )}
                {erro && <p className="text-red-300 text-xs">{erro}</p>}
            </div>
        </section>
    );
};

const LinhaCampanha: React.FC<{
    c: Campanha; simbolo: string; humano: (v: number, m: string) => string; ocupado: boolean;
    onSalvar: (add: string, cap: string) => void; classes: Record<string, string>; tri: Tri;
}> = ({ c, simbolo, humano, ocupado, onSalvar, classes, tri }) => {
    const [add, setAdd] = useState('');
    const [cap, setCap] = useState('');
    return (
        <div className={classes.well}>
            <p className={classes.label}>#{c.campaign_id} · {simbolo}</p>
            <p className="text-brand-secondary text-sm font-mono tabular-nums mt-1">
                {tri('Vault', 'Cofre', 'Bóveda')}: {humano(c.vault, c.mint)} · {tri('paid', 'pago', 'pagado')}: {humano(c.paid, c.mint)}
            </p>
            <div className="grid sm:grid-cols-3 gap-2 mt-2">
                <input className={classes.field} type="number" min="0" step="any" value={add} onChange={e => setAdd(e.target.value)}
                    placeholder={tri('Add (optional)', 'Adicionar (opcional)', 'Agregar (opcional)')} />
                <input className={classes.field} type="number" min="0" step="any" value={cap} onChange={e => setCap(e.target.value)}
                    placeholder={tri('Monthly cap', 'Teto mensal', 'Tope mensual')} />
                <button className={classes.btnGhost} disabled={!(parseFloat(cap) > 0) || ocupado} onClick={() => onSalvar(add, cap)}>
                    {ocupado ? tri('Waiting for Solana…', 'Esperando a Solana…', 'Esperando a Solana…') : tri('Save', 'Salvar', 'Guardar')}
                </button>
            </div>
        </div>
    );
};

export default FaucetVault;
