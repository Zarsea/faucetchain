// Gera as figuras do whitepaper, em ingles e portugues, a partir de uma so
// descricao de cada desenho. Seis SVGs feitos a mao divergem na primeira edicao.
//
//     node scripts/gera_figuras_whitepaper.mjs
//
// Traco preto fino sobre branco, como as figuras do paper do Bitcoin. O fundo
// branco e explicito para o GitHub em tema escuro nao engolir o traco.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SAIDA = path.join(path.dirname(path.dirname(fileURLToPath(import.meta.url))), 'public', 'whitepaper');
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
const txt = (x, y, s, o = '') => `<text x="${x}" y="${y}" text-anchor="middle" ${o}>${esc(s)}</text>`;
// caixa com uma ou duas linhas de texto centradas
const box = (cx, y, w, h, linhas, o = '') => `<rect x="${cx - w / 2}" y="${y}" width="${w}" height="${h}" ${o}/>`
  + linhas.map((s, i) => txt(cx, y + h / 2 + 4.5 + (i - (linhas.length - 1) / 2) * 16, s, i ? 'class="s"' : '')).join('');
const seta = (x1, y1, x2, y2, o = '') => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" marker-end="url(#a)" ${o}/>`;
const svg = (w, h, corpo) => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${w} ${h}" width="${w}" font-family="Georgia, 'Times New Roman', serif" font-size="13" fill="#111">
<style>rect,line,path{stroke:#111;stroke-width:1.1;fill:none}.g{fill:#e4e4e4}.b{stroke-width:2.4}.d{stroke-dasharray:4 3}.s{font-size:11px}.t{font-weight:bold;font-size:14px}.n{font-size:11.5px}</style>
<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" style="fill:#111;stroke:none"/></marker></defs>
<rect width="${w}" height="${h}" style="fill:#fff;stroke:none"/>
${corpo}
</svg>
`;

const T = {
  en: {
    appchain: 'FaucetChain appchain', a1: 'Thousands of small claims an hour', a2: 'Proof of Claim, hourly quota, IP cap',
    a3: ['A campaign budget drips', '80% to the user, 20% to the treasury'], solana: 'Solana program',
    s1: "The vault holds the sponsor's tokens", s2: 'One Merkle root per closed batch', s3: 'Withdrawal with an inclusion proof',
    raiz: 'Merkle root', bytes: '32 bytes', root: 'Root', hash: 'Hash', leaf: 'Leaf', treasury: 'treasury',
    formula: 'leaf = keccak256(recipient || amount || index)',
    user: 'User', faucet: 'Web2 faucet', fc: 'FaucetChain',
    p: ['1. clicks', '2. pays its own reward, as always', '3. POST microclaim (may fail)',
      '4. drip: 80% user, 20% treasury', '5. links a Solana wallet (signature)', '6. batch closes: publish_root',
      '7. refused if the vault cannot cover it', '8. asks for the proof of the leaf', '9. withdraws with the proof',
      '10. tokens; the relayer paid the fee'],
  },
  'pt-BR': {
    appchain: 'Appchain da FaucetChain', a1: 'Milhares de pequenos claims por hora', a2: 'Proof of Claim, cota horária, limite por IP',
    a3: ['O orçamento da campanha goteja', '80% ao usuário, 20% à tesouraria'], solana: 'Programa na Solana',
    s1: 'O cofre guarda os tokens do patrocinador', s2: 'Uma raiz de Merkle por lote fechado', s3: 'Saque com prova de inclusão',
    raiz: 'Raiz de Merkle', bytes: '32 bytes', root: 'Raiz', hash: 'Hash', leaf: 'Folha', treasury: 'tesouraria',
    formula: 'folha = keccak256(destinatário || valor || índice)',
    user: 'Usuário', faucet: 'Torneira Web2', fc: 'FaucetChain',
    p: ['1. clica', '2. paga a própria recompensa, como sempre', '3. POST microclaim (pode falhar)',
      '4. gota: 80% usuário, 20% tesouraria', '5. vincula uma carteira Solana (assinatura)', '6. o lote fecha: publish_root',
      '7. recusada se o cofre não cobre', '8. pede a prova da folha', '9. saca com a prova',
      '10. tokens; o relayer pagou a taxa'],
  },
};

function camadas(t) {
  const col = (x, titulo, itens) => `<rect x="${x}" y="10" width="280" height="222"/>` + txt(x + 140, 34, titulo, 'class="t"')
    + itens.map((s, i) => box(x + 140, 50 + i * 60, 256, 46, [].concat(s))).join('')
    + [0, 1].map((i) => seta(x + 140, 96 + i * 60, x + 140, 109 + i * 60)).join('');
  return svg(680, 242, col(10, t.appchain, [t.a1, t.a2, t.a3]) + col(390, t.solana, [t.s1, t.s2, t.s3])
    + seta(292, 121, 388, 121, 'class="b"') + txt(340, 110, t.raiz, 'class="n"') + txt(340, 138, t.bytes, 'class="n"'));
}

function merkle(t) {
  const fx = [100, 260, 420, 580], hx = [180, 500];
  return svg(680, 268,
    box(340, 10, 130, 40, [t.root])
    + hx.map((x, i) => box(x, 92, 130, 40, [`${t.hash} ${i ? '23' : '01'}`], i ? '' : 'class="g"')
      + `<line x1="${x}" y1="92" x2="340" y2="50"/>`).join('')
    + fx.map((x, i) => box(x, 174, 130, 44, [`${t.leaf} ${i}`, i === 3 ? t.treasury : `H(key${i}, amount${i}, ${i})`],
      i === 2 ? 'class="b"' : i === 3 ? 'class="g"' : '') + `<line x1="${x}" y1="174" x2="${hx[i >> 1]}" y2="132"/>`).join('')
    + txt(340, 252, t.formula, 'class="n" font-family="Consolas, monospace"'));
}

function clique(t) {
  const X = [70, 250, 430, 610], y = (i) => 78 + i * 36;
  // [de, para, tracejada?]; de === para e uma nota na propria linha de vida
  const passos = [[0, 1], [1, 0, 1], [1, 2], [2, 2], [0, 2], [2, 3], [3, 3], [0, 2], [0, 3], [3, 0, 1]];
  return svg(680, 448,
    [t.user, t.faucet, t.fc, 'Solana'].map((s, i) => box(X[i], 10, 120, 34, [s])
      + `<line x1="${X[i]}" y1="44" x2="${X[i]}" y2="438" class="d" style="stroke:#999"/>`).join('')
    + passos.map(([a, b, tracejada], i) => {
      if (a === b) {
        const dir = a === 3 ? -1 : 1, w = 250;       // a nota da Solana abre para a esquerda, para caber
        return `<rect x="${dir > 0 ? X[a] - 6 : X[a] + 6 - w}" y="${y(i) - 15}" width="${w}" height="22" style="fill:#fff"/>`
          + txt(X[a] + dir * (w / 2 - 6), y(i), t.p[i], 'class="n"');
      }
      // o rotulo fica sobre o primeiro trecho, perto da origem: setas longas cruzam outras linhas de vida
      const perto = a < b ? Math.min(b, a + 1) : Math.max(b, a - 1);
      return seta(X[a], y(i) + 5, X[b], y(i) + 5, tracejada ? 'class="d"' : '')
        + `<rect x="${(X[a] + X[perto]) / 2 - t.p[i].length * 3.1}" y="${y(i) - 12}" width="${t.p[i].length * 6.2}" height="13" style="fill:#fff;stroke:none"/>`
        + txt((X[a] + X[perto]) / 2, y(i) - 1, t.p[i], 'class="n"');
    }).join(''));
}

fs.mkdirSync(SAIDA, { recursive: true });
for (const [lang, t] of Object.entries(T)) {
  const suf = lang === 'en' ? '' : '.' + lang;
  for (const [nome, f] of [['fig1-layers', camadas], ['fig2-merkle', merkle], ['fig3-click', clique]]) {
    fs.writeFileSync(path.join(SAIDA, `${nome}${suf}.svg`), f(t));
    console.log('ok', `${nome}${suf}.svg`);
  }
}
