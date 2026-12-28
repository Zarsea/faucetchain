
import React, { useState, useEffect } from 'react';
import { createPortal } from 'react-dom';
import { FaucetChainSolanaMarkSmall, WalletIcon, XMarkIcon, GlobeAltIcon, CubeIcon } from './IconComponents';
import { useLanguage } from './LanguageContext';
import { useAuth } from './AuthContext';
import { API_BASE_URL } from '../apiConfig';
import { solanaProvider, solanaWallets, chooseSolanaWallet, onSolanaWalletsChange, encodeSignature, isMobileBrowser, phantomBrowseLink, type SolanaWalletOption } from '../utils/solanaWallet';
import { walletProofMessage } from '../utils/actionMessage';
import { WalletButton } from './WalletPanel';

export const Header: React.FC<{ onNavigate?: (aba: string) => void; onOpenDapps?: () => void }> = ({ onNavigate, onOpenDapps }) => {
    const { tFn: t, lang, setLang, tri } = useLanguage();
    const { isConnected, login } = useAuth();
    const [isAuthModalOpen, setIsAuthModalOpen] = useState(false);
    const [isGuestLoading, setIsGuestLoading] = useState(false);
    const [isWalletLoading, setIsWalletLoading] = useState(false);

    // A volta do Google chega no fragmento da URL, que o navegador nao manda
    // ao servidor nem no Referer. Lido uma vez, a barra e limpa na mesma
    // batida: deixar o token visivel ali e deixar que ele seja copiado junto
    // quando alguem compartilha o endereco da pagina.
    useEffect(() => {
        if (!window.location.hash.includes('google=')) return;
        const p = new URLSearchParams(window.location.hash.slice(1));
        const estado = p.get('google');
        window.history.replaceState(null, '', window.location.pathname + window.location.search);

        if (estado === 'ok') {
            const endereco = p.get('address');
            const token = p.get('session_token');
            if (endereco && token) {
                login(endereco, 'GOOGLE', token);
                setIsAuthModalOpen(false);
                return;
            }
        }
        // Cancelar nao e falha, e o resto e. Os tres abrem a janela de novo,
        // porque quem clicou em entrar continua querendo entrar.
        setAuthError(t(estado === 'cancelled' ? 'auth.googleCancelled'
            : estado === 'expired' ? 'auth.googleExpired' : 'auth.googleFailed'));
        setIsAuthModalOpen(true);
    }, []);
    // Outras telas pedem para abrir o login sem conhecer o cabecalho.
    useEffect(() => {
        const abrir = () => setIsAuthModalOpen(true);
        window.addEventListener('faucetchain:open-auth', abrir);
        return () => window.removeEventListener('faucetchain:open-auth', abrir);
    }, []);
    // Telefone sem provider injetado: nao e erro, e navegador errado.
    const [precisaDoPhantom, setPrecisaDoPhantom] = useState(false);
    // Every Solana wallet the browser offers (Phantom, MetaMask, Solflare...),
    // one button each. A wallet extension can announce itself after the page
    // loads, so the list follows it.
    const [carteiras, setCarteiras] = useState<SolanaWalletOption[]>([]);
    useEffect(() => {
        const atualizar = () => setCarteiras(solanaWallets());
        atualizar();
        return onSolanaWalletsChange(atualizar);
    }, []);
    const [authModalView, setAuthModalView] = useState<'MAIN' | 'EMAIL'>('MAIN');
    const [emailInput, setEmailInput] = useState('');
    const [passwordInput, setPasswordInput] = useState('');
    const [authError, setAuthError] = useState('');

    const toggleLang = () => {
        // O espanhol voltou em 22/10/2026.
        //
        // Ele saiu daqui no dia 21 porque dezesseis componentes escolhiam texto
        // com `lang === 'pt' ? a : b`, e um ternario binario nao tem terceiro
        // ramo: quem clicava em ES recebia portugues achando que era espanhol.
        // O botao foi removido para parar de prometer o que nao existia.
        //
        // A trava era essa, e ela acabou. `tri(en, pt, es)` no LanguageContext
        // deu o ramo que faltava, e cem chamadas foram convertidas com espanhol
        // escrito de verdade. Medido hoje: ZERO componentes devolvem portugues
        // para quem pede espanhol.
        //
        // Treze pontos ainda caem no ingles -- os 22 textos do ApiDocs, as
        // respostas do AIChatAgent e dois objetos de conteudo. Isso e lacuna de
        // traducao, nao mentira: quem le espanhol ve ingles nessas telas e
        // percebe na hora. O que nao acontece mais e receber portugues com o
        // rotulo de espanhol, que era o problema real.
        const ciclo = { en: 'pt', pt: 'es', es: 'en' } as const;
        setLang(ciclo[lang] ?? 'en');
    };

    const handleEmailAuth = async (action: 'login' | 'register') => {
        setAuthError('');
        if (!emailInput || !passwordInput) {
            setAuthError(t('auth.fillFields'));
            return;
        }
        try {
            const res = await fetch(`${API_BASE_URL}/api/auth/${action}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ email: emailInput, password: passwordInput })
            });
            const data = await res.json();
            if (!res.ok) {
                setAuthError(data.detail || t('auth.authError'));
                return;
            }
            login(data.wallet_address, 'EMAIL', data.session_token);
            setIsAuthModalOpen(false);
            setAuthModalView('MAIN');
        } catch (error) {
            setAuthError(t('auth.connError'));
        }
    };

    // Only accounts this server holds the key for. Connecting an external EVM
    // wallet was removed: payouts settle on Solana, and the only wallet the
    // product needs is the Solana one, linked from the payouts screen.
    const handleConnect = async (method: 'GUEST' | 'EMAIL') => {
        if (method === 'EMAIL') {
            setAuthModalView('EMAIL');
            return;
        }
        {
            // A guest account is created by the server, not invented here. The
            // browser used to mint its own identity, which the API then trusted
            // without a signature because it did not look like an address.
            setIsGuestLoading(true);
            try {
                const res = await fetch(`${API_BASE_URL}/api/auth/guest`, { method: 'POST' });
                if (!res.ok) throw new Error(String(res.status));
                const data = await res.json();
                login(data.wallet_address, 'GUEST', data.session_token);
                setIsAuthModalOpen(false);
            } catch {
                setAuthError(t('auth.connError'));
                setAuthModalView('MAIN');
            } finally {
                setIsGuestLoading(false);
            }
        }
    };

    // The wallet is the account: its address is derived from the public key the
    // same way the server derives it, so the same Phantom reaches the same
    // account anywhere, with no password to lose.
    //
    // The sentence signed here is the one that already links a wallet, unchanged.
    // It names the account and the wallet, and since the account comes from the
    // wallet, signing it says exactly what is about to happen.
    const handleSolanaConnect = async (nome?: string) => {
        setAuthError('');
        setPrecisaDoPhantom(false);
        // The choice is remembered, so payouts and the vault ask the same wallet.
        if (nome) chooseSolanaWallet(nome);
        const wallet = solanaProvider();
        if (!wallet) {
            // Num telefone isto nao e falta de instalacao, e o navegador
            // errado: a Phantom la e aplicativo e nao injeta nada no Chrome.
            // Mandar instalar o que a pessoa ja tem e o conselho que faz ela
            // desistir achando que o site e que esta quebrado.
            if (isMobileBrowser()) {
                setPrecisaDoPhantom(true);
                return;
            }
            setAuthError(t('auth.noWallet'));
            return;
        }
        setIsWalletLoading(true);
        try {
            const { publicKey } = await wallet.connect();
            const solanaAddress = publicKey.toString();

            // Ask which account this wallet signs in as before signing. It is
            // usually accountFromWallet(solanaAddress), but a wallet already linked
            // somewhere signs in there instead, and the sentence names the account:
            // signing the wrong one produces a valid signature over the wrong words,
            // which the server can only read as a forgery.
            const whoRes = await fetch(`${API_BASE_URL}/api/auth/solana/${solanaAddress}`);
            if (!whoRes.ok) {
                setAuthError(t('auth.authError'));
                return;
            }
            const account: string = (await whoRes.json()).account;

            const sigTimestamp = Math.floor(Date.now() / 1000);
            const sentence = walletProofMessage(account, solanaAddress, sigTimestamp);
            const signed = await wallet.signMessage(new TextEncoder().encode(sentence), 'utf8');

            const res = await fetch(`${API_BASE_URL}/api/auth/solana`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    solana_address: solanaAddress,
                    signature: encodeSignature(signed.signature),
                    sig_timestamp: sigTimestamp,
                }),
            });
            const data = await res.json();
            if (!res.ok) {
                setAuthError(data.detail || t('auth.authError'));
                return;
            }
            login(data.wallet_address, 'SOLANA', data.session_token);
            setIsAuthModalOpen(false);
        } catch (error) {
            // Declining the signature in the wallet lands here, and is not an error
            // worth shouting about.
            setAuthError(t('auth.walletDenied') + (error instanceof Error ? error.message : ''));
        } finally {
            setIsWalletLoading(false);
        }
    };

    return (
        <header className="glass border-b border-brand-primary/30 sticky top-0 z-50">
            {/* A faixa "Public TestNet · Settlement live on Solana devnet" saiu:
                o selo Testnet e o chip "Settles on Solana · devnet", logo abaixo,
                ja dizem as duas coisas. Eram tres avisos iguais na mesma tela.
                pl-16 abaixo de md abre lugar para o botao fixo da gaveta, que
                antes ganhava uma faixa vazia so para ele em cima do cabecalho. */}
            <div className="container mx-auto pl-16 pr-4 md:px-4 py-3 md:py-4 flex items-center justify-between gap-3">
                {/* min-w-0 nos dois niveis: sem isso o bloco da marca nao
                    encolhe abaixo do proprio conteudo, e num telefone de
                    360px o selo Testnet era desenhado por cima do botao de
                    conectar -- 13px de sobreposicao, medidos, em 360, 390 e
                    430. O cabecalho simplesmente nao refluia. */}
                <div className="flex items-center gap-2 md:gap-3 min-w-0">
                    {/* A marca da logo oficial: a gota com o F e o elo de
                        corrente, que a versao anterior nao trazia. Só a marca,
                        não o lockup inteiro -- nele o wordmark tem 50px de 295,
                        e numa barra desta altura isso desenha letras de 7px.
                        O wordmark fica como texto ao lado: nitido em qualquer
                        zoom e acompanha o tema. */}
                    <img src="/faucetchain-mark.png" alt="FaucetChain"
                         width={25} height={44}
                         className="h-9 md:h-11 w-auto flex-shrink-0 hover:scale-105 transition-transform" />
                    <div className="min-w-0">
                        <h1 className="text-sm sm:text-xl md:text-2xl font-black uppercase tracking-tight flex flex-wrap items-center gap-x-2 gap-y-1 drop-shadow-lg">
                            {/* min-w-0 + truncate, e nao flex: flex da ao
                                wordmark uma largura minima que o pai nao
                                consegue reduzir, e num aparelho de 320px ele
                                era desenhado por cima do botao em vez de
                                ceder. Cortado e feio; sobreposto e quebrado. */}
                            <span className="min-w-0 truncate">
                                <span className="text-white">FAUCET</span>
                                <span className="text-brand-primary">CHAIN</span>
                            </span>
                            {/* Ambar, nao azul da marca: o selo precisa ler como
                                aviso, nao como enfeite. Quem abre isto precisa
                                saber, na primeira olhada, que o dinheiro aqui
                                nao e dinheiro. */}
                            <span className="inline-flex items-center rounded-md border border-brand-warn/40 bg-brand-warn/10 px-2 py-1 text-[9px] font-bold uppercase leading-none tracking-[0.18em] text-brand-warn">
                                Testnet
                            </span>
                        </h1>
                        <div className="hidden md:flex items-center gap-2 mt-0.5">
                            {/* Era "Hybrid PoC-V3 Consensus". O consenso existe e a eleicao e
                                recomputavel, mas nada esta sendo selado: a fila de claims
                                nativos esta vazia e o ultimo bloco e de 18/09. Prometer
                                consenso no cabecalho enquanto a cadeia esta parada e a
                                mesma sobre-afirmacao que este repositorio ja removeu duas
                                vezes. O que esta rodando de verdade e o trilho de
                                distribuicao, e e isso que o cabecalho diz agora. */}
                            <span className="text-[10px] font-black text-brand-primary uppercase tracking-widest drop-shadow-md">Micro-Distribution Rail</span>
                            {/* Where the money actually lands. Solana's own colours, used
                                only for settlement, so the badge means something. */}
                            <span className="settle-chip inline-flex items-center gap-1.5 rounded-full px-2 py-[2px] text-[9px] font-black uppercase tracking-widest">
                                <span className="w-1.5 h-1.5 rounded-full bg-sol-green settle-pulse"></span>
                                Settles on Solana · devnet
                            </span>
                        </div>
                    </div>
                </div>

                <div className="flex items-center gap-2 md:gap-3 flex-shrink-0">
                    {/* Era uma gota amarela flutuante de 96px no canto, por cima
                        de graficos e tabelas em toda tela. Aqui ela nao cobre nada. */}
                    {onOpenDapps && (
                        <button
                            onClick={onOpenDapps}
                            title={tri('Open DApps Environment', 'Abrir o DApps Environment', 'Abrir el DApps Environment')}
                            className="hidden sm:inline-flex items-center px-3 md:px-4 py-2.5 rounded-xl text-xs font-black whitespace-nowrap border border-brand-accent/50 text-brand-accent hover:bg-brand-accent/10 transition-colors"
                        >
                            Dapps
                        </button>
                    )}
                    {isConnected ? (
                        /* O endereco inteiro ficava escrito aqui: ocupava a largura toda,
                           sumia no celular (`hidden lg:flex`) e so dava para copiar
                           selecionando caractere a caractere. Agora o recorte abre um
                           painel com o saldo, a copia e o que fazer com ele. */
                        <WalletButton onNavigate={onNavigate} />
                    ) : (
                        <button
                            onClick={() => setIsAuthModalOpen(true)}
                            className="flex items-center gap-2 px-3 md:px-6 py-2.5 rounded-xl text-xs font-black whitespace-nowrap transition-all duration-300 bg-brand-primary text-brand-bg hover:bg-white hover:shadow-glow-primary hover:scale-105 active:scale-95 border border-brand-primary/50"
                        >
                            <WalletIcon className="hidden sm:block w-4 h-4" />
                            {t('wallet.connect')}
                        </button>
                    )}

                    <button
                        onClick={toggleLang}
                        className="px-3 py-2 rounded-xl border border-brand-border text-xs font-black text-brand-muted hover:border-brand-primary hover:text-brand-primary transition-all uppercase"
                    >
                        {lang}
                    </button>
                </div>
            </div>

            {/* Through a portal, not inline: this <header> carries `glass`, whose
                backdrop-filter makes it the containing block for any fixed
                descendant. Left here, `inset-0` resolved against the 107px
                header instead of the viewport, and centring pushed the panel
                238px above the top edge. The portal also escapes the z-10
                stacking context App.tsx wraps the header in. */}
            {isAuthModalOpen && createPortal(
                <div className="fixed inset-0 z-[100] flex items-center justify-center p-4 overflow-y-auto animate-fadeIn">
                    <div className="absolute inset-0 bg-brand-bg/80 backdrop-blur-sm" onClick={() => { setIsAuthModalOpen(false); setAuthModalView('MAIN'); setAuthError(''); }}></div>
                    <div className="relative glass border border-brand-primary/30 rounded-[2rem] p-8 max-w-md w-full max-h-[90vh] overflow-y-auto shadow-2xl animate-scaleIn">
                        <button onClick={() => { setIsAuthModalOpen(false); setAuthModalView('MAIN'); setAuthError(''); }} className="absolute top-6 right-6 text-brand-muted hover:text-white">
                            <XMarkIcon className="w-6 h-6" />
                        </button>

                        <div className="text-center mb-8">
                            <CubeIcon className="w-12 h-12 text-brand-primary mx-auto mb-4" />
                            <h3 className="text-2xl font-black text-white uppercase tracking-tighter">{t('auth.title')}</h3>
                            <p className="text-brand-muted text-sm mt-2">{t('auth.subtitle')}</p>
                        </div>

                        {authModalView === 'MAIN' ? (
                            <div className="space-y-4">
                                {/* The guest button can fail too, so the banner cannot live
                                    only in the email view where it started. */}
                                {authError && <div className="p-3 bg-brand-error/20 text-brand-error text-sm rounded-xl text-center border border-brand-error/30">{authError}</div>}
                                {precisaDoPhantom && (
                                    <div className="p-4 bg-brand-warn/10 border border-brand-warn/30 rounded-xl space-y-3">
                                        <p className="text-brand-warn text-sm font-bold">{t('auth.mobileWalletTitle')}</p>
                                        <p className="text-brand-secondary/80 text-xs leading-relaxed">{t('auth.mobileWalletBody')}</p>
                                        <a
                                            href={phantomBrowseLink()}
                                            className="flex items-center justify-center gap-2 w-full min-h-[48px] px-4 bg-brand-primary text-brand-bg rounded-xl text-sm font-black active:scale-95 transition-transform"
                                        >
                                            {t('auth.mobileWalletCta')}
                                        </a>
                                    </div>
                                )}
                                {carteiras.length === 0 ? (
                                    <button
                                        onClick={() => handleSolanaConnect()}
                                        disabled={isWalletLoading}
                                        className="w-full flex items-center justify-center gap-4 bg-brand-surface border border-brand-accent/40 p-4 rounded-2xl font-bold text-white hover:border-brand-accent transition-all disabled:opacity-40"
                                    >
                                        <FaucetChainSolanaMarkSmall className="w-5 h-5" />
                                        {isWalletLoading ? t('auth.walletWaiting') : t('auth.solana')}
                                    </button>
                                ) : carteiras.map(c => (
                                    <button
                                        key={c.name}
                                        onClick={() => handleSolanaConnect(c.name)}
                                        disabled={isWalletLoading}
                                        className="w-full flex items-center justify-center gap-4 bg-brand-surface border border-brand-accent/40 p-4 rounded-2xl font-bold text-white hover:border-brand-accent transition-all disabled:opacity-40"
                                    >
                                        {c.icon
                                            ? <img src={c.icon} alt="" className="w-5 h-5 rounded" />
                                            : <FaucetChainSolanaMarkSmall className="w-5 h-5" />}
                                        {isWalletLoading ? t('auth.walletWaiting') : `${t('auth.signInWith')} ${c.name}`}
                                    </button>
                                ))}
                                {/* Navegacao de pagina inteira, de proposito: o
                                    popup do Google exigiria o script dele aqui
                                    dentro e connect-src aberto, e e connect-src
                                    'self' que impede um XSS de levar o token de
                                    sessao embora. Um <a> simples nao passa por
                                    CSP nenhum. */}
                                <a
                                    href={`${API_BASE_URL}/api/auth/google/start`}
                                    className="w-full flex items-center justify-center gap-4 bg-brand-surface border border-brand-border p-4 rounded-2xl font-bold text-white hover:border-brand-primary transition-all min-h-[56px]"
                                >
                                    <svg className="w-5 h-5" viewBox="0 0 48 48" aria-hidden="true">
                                        <path fill="#FFC107" d="M43.6 20.1H42V20H24v8h11.3C33.7 32.7 29.3 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.6-.4-3.9z" />
                                        <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34.1 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
                                        <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.3 0-9.7-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
                                        <path fill="#1976D2" d="M43.6 20.1H42V20H24v8h11.3c-.8 2.2-2.2 4.1-4.1 5.6l6.2 5.2C37 40.2 44 35 44 24c0-1.3-.1-2.6-.4-3.9z" />
                                    </svg>
                                    {t('auth.google')}
                                </a>
                                <button
                                    onClick={() => handleConnect('GUEST')}
                                    disabled={isGuestLoading}
                                    className="w-full flex items-center justify-center gap-4 bg-brand-surface border border-brand-border p-4 rounded-2xl font-bold text-white hover:border-brand-primary transition-all disabled:opacity-40"
                                >
                                    <CubeIcon className="w-5 h-5 text-brand-primary" />
                                    {isGuestLoading ? '...' : t('auth.guest')}
                                </button>
                                <button
                                    onClick={() => handleConnect('EMAIL')}
                                    className="w-full flex items-center justify-center gap-4 bg-brand-surface border border-brand-border p-4 rounded-2xl font-bold text-white hover:border-brand-primary transition-all"
                                >
                                    <GlobeAltIcon className="w-5 h-5 text-brand-primary" />
                                    {t('auth.email')}
                                </button>
                            </div>
                        ) : (
                            <div className="space-y-4">
                                {authError && <div className="p-3 bg-brand-error/20 text-brand-error text-sm rounded-xl text-center border border-brand-error/30">{authError}</div>}
                                <input 
                                    type="email" 
                                    placeholder={t('auth.emailPlaceholder')} 
                                    value={emailInput}
                                    onChange={(e) => setEmailInput(e.target.value)}
                                    className="w-full bg-brand-bg border border-brand-border rounded-xl px-4 py-3 text-sm text-white focus:border-brand-primary outline-none transition-all"
                                />
                                <input 
                                    type="password" 
                                    placeholder={t('auth.passwordPlaceholder')} 
                                    value={passwordInput}
                                    onChange={(e) => setPasswordInput(e.target.value)}
                                    className="w-full bg-brand-bg border border-brand-border rounded-xl px-4 py-3 text-sm text-white focus:border-brand-primary outline-none transition-all"
                                />
                                <div className="flex gap-4 mt-4">
                                    <button
                                        onClick={() => handleEmailAuth('login')}
                                        className="flex-1 bg-brand-surface border border-brand-border px-4 py-3 rounded-xl font-bold text-white hover:border-brand-primary transition-all"
                                    >
                                        {t('auth.login')}
                                    </button>
                                    <button
                                        onClick={() => handleEmailAuth('register')}
                                        className="flex-1 bg-brand-primary text-brand-bg px-4 py-3 rounded-xl font-bold hover:bg-white transition-all shadow-glow-primary"
                                    >
                                        {t('auth.register')}
                                    </button>
                                </div>
                                <button
                                    onClick={() => { setAuthModalView('MAIN'); setAuthError(''); }}
                                    className="w-full text-brand-muted text-xs font-bold hover:text-white mt-2 transition-all uppercase tracking-widest"
                                >
                                    {t('auth.back')}
                                </button>
                            </div>
                        )}
                    </div>
                </div>,
                document.body
            )}
        </header>
    );
};
