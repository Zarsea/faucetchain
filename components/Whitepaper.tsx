import React, { useMemo } from 'react';
import { useLanguage } from './LanguageContext';
import { html } from '../scripts/whitepaper_html.mjs';
import en from '../FaucetChain_Master_WhitePaper.md?raw';
import pt from '../FaucetChain_Master_WhitePaper.pt-BR.md?raw';

// A aba mostra o proprio FaucetChain_Master_WhitePaper.md (e a traducao), pelo
// mesmo conversor do PDF. Antes ela tinha 570 linhas de texto proprio, que
// continuaram prometendo consenso hibrido PoC + PoS depois que o documento
// deixou de prometer. Agora so existe um texto para ficar desatualizado.

// As figuras vao dentro do bundle, como data URI. Servidas de /whitepaper/ elas
// davam 403 no nginx de producao (permissao dos arquivos no servidor), e o
// bundle e o unico arquivo que o pipeline sempre grava de novo.
const svgs = import.meta.glob('../public/whitepaper/*.svg', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
const figura = (f: string, alt: string) =>
    `<img src="data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgs['../' + f] ?? '')}" alt="${alt.replace(/[<>"&]/g, '')}">`;

const CSS = `
.wp-md { color: #D6E0F6; line-height: 1.7; font-size: 15px; }
.wp-md h1 { font-size: 2.6rem; font-weight: 900; color: #fff; text-align: center; letter-spacing: -0.02em; margin: 1.5rem 0 0.5rem; }
.wp-md h1 + p { text-align: center; font-size: 1.15rem; color: #2B9FE8; font-weight: 700; }
.wp-md h1 + p + p, .wp-md h1 + p + p + p { text-align: center; font-size: 0.8rem; color: #6B8299; }
.wp-md h2 { font-size: 1.45rem; font-weight: 900; color: #fff; margin: 2.5rem 0 0.8rem; padding-bottom: 0.4rem; border-bottom: 1px solid #1C2E3D; }
.wp-md h3 { font-size: 1.1rem; font-weight: 800; color: #fff; margin: 1.6rem 0 0.5rem; }
.wp-md p { margin: 0 0 0.9rem; }
.wp-md p.abstract { background: #111E2A; border: 1px solid #1C2E3D; border-radius: 12px; padding: 1rem 1.2rem; margin: 1.5rem 0; }
.wp-md strong { color: #fff; }
.wp-md a { color: #2B9FE8; text-decoration: underline; text-underline-offset: 2px; }
.wp-md ul { list-style: disc; padding-left: 1.4rem; margin: 0 0 1rem; }
.wp-md li { margin-bottom: 0.35rem; }
.wp-md code { font-family: ui-monospace, Consolas, monospace; font-size: 0.85em; background: #0C1620; border: 1px solid #1C2E3D; border-radius: 4px; padding: 0 0.3em; overflow-wrap: anywhere; }
.wp-md pre { font-family: ui-monospace, Consolas, monospace; font-size: 0.82rem; background: #0C1620; border: 1px solid #1C2E3D; border-radius: 10px; padding: 0.9rem 1rem; margin: 0 0 1rem; white-space: pre-wrap; overflow-wrap: anywhere; }
.wp-md blockquote { border-left: 4px solid #2B9FE8; background: rgba(43,159,232,0.06); padding: 0.6rem 1rem; margin: 1rem 0; border-radius: 0 8px 8px 0; }
.wp-md table { width: 100%; border-collapse: collapse; margin: 0 0 1.2rem; font-size: 0.88rem; display: block; overflow-x: auto; }
.wp-md th { text-align: left; color: #6B8299; font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; border-bottom: 1px solid #1C2E3D; padding: 0.5rem 0.8rem 0.5rem 0; }
.wp-md td { vertical-align: top; border-bottom: 1px solid rgba(28,46,61,0.5); padding: 0.5rem 0.8rem 0.5rem 0; }
.wp-md hr { border: 0; border-top: 1px solid #1C2E3D; margin: 2rem 0; }
/* as figuras sao tinta preta sobre transparente, feitas para o PDF */
.wp-md figure { background: #fff; border-radius: 12px; padding: 1rem; margin: 1.5rem 0 0.5rem; }
.wp-md figure img { width: 100%; height: auto; display: block; }
.wp-md figure + p { text-align: center; font-size: 0.82rem; color: #6B8299; }
`;

export const Whitepaper: React.FC = () => {
    const { lang } = useLanguage();
    const corpo = useMemo(() => html(lang === 'pt' ? pt : en, figura), [lang]);

    return (
        <article className="wp-md max-w-3xl mx-auto px-2 pb-20 animate-fadeIn">
            <style>{CSS}</style>
            <div dangerouslySetInnerHTML={{ __html: corpo }} />
        </article>
    );
};
