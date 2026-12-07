// Gera os PDFs do whitepaper a partir dos markdowns que sao o registro.
//
//     node scripts/gera_whitepaper_pdf.mjs
//
// Mesmo motivo do gera_whitepaper_docx.mjs: o .md muda, e um PDF feito a mao
// envelhece sem avisar. Cobre so o markdown que o documento usa; um construto
// novo aparece como texto cru, visivel e portanto corrigivel.
// Usa o Chrome instalado (channel: 'chrome'), sem baixar navegador.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const RAIZ = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const REPO = 'https://github.com/Zarsea/faucetchain/blob/main/';
const DOCS = [
  ['FaucetChain_Master_WhitePaper.md', 'FaucetChain_WhitePaper.pdf', 'en'],
  ['FaucetChain_Master_WhitePaper.pt-BR.md', 'FaucetChain_WhitePaper.pt-BR.pdf', 'pt-BR'],
];

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const inline = (s) => esc(s)
  .replace(/`([^`]+)`/g, '<code>$1</code>')
  .replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, t, u) => `<a href="${u.startsWith('http') ? u : REPO + u}">${t}</a>`)
  .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  .replace(/\*([^*]+)\*/g, '<em>$1</em>');

export function html(md) {
  const L = md.split(/\r?\n/), out = [];
  let i = 0;
  // junta as linhas de continuacao de um bloco ate a proxima linha que abre outro
  const take = (stop) => { const b = []; while (i < L.length && L[i].trim() && !stop(L[i])) b.push(L[i++].trim()); return b.join(' '); };
  while (i < L.length) {
    const l = L[i];
    if (!l.trim()) { i++; continue; }
    if (l.startsWith('```')) {
      const b = []; i++;
      while (i < L.length && !L[i].startsWith('```')) b.push(L[i++]);
      i++; out.push(`<pre>${esc(b.join('\n'))}</pre>`);
    } else if (/^#{1,3} /.test(l)) {
      const n = l.indexOf(' '); out.push(`<h${n}>${inline(l.slice(n + 1))}</h${n}>`); i++;
    } else if (l.trim() === '---') { out.push('<hr>'); i++; }
    // figura: o SVG entra inline, e o paragrafo em italico logo abaixo vira a legenda (figure + p)
    else if (/^!\[.*\]\((.+)\)$/.test(l)) { out.push('<figure>' + fs.readFileSync(path.join(RAIZ, RegExp.$1), 'utf8') + '</figure>'); i++; }
    else if (l.startsWith('>')) {
      const b = []; while (i < L.length && L[i].startsWith('>')) b.push(L[i++].replace(/^> ?/, ''));
      out.push(`<blockquote>${inline(b.join(' '))}</blockquote>`);
    } else if (l.startsWith('|')) {
      const rows = []; while (i < L.length && L[i].startsWith('|')) rows.push(L[i++]);
      const cells = (r) => r.trim().slice(1, -1).split('|').map((c) => inline(c.trim()));
      const [head, , ...body] = rows;
      // cabecalho vazio (tabela de chave e valor) nao vira uma faixa cinza sem nada
      out.push('<table>' + (cells(head).some(Boolean) ? '<tr>' + cells(head).map((c) => `<th>${c}</th>`).join('') + '</tr>' : '')
        + body.map((r) => '<tr>' + cells(r).map((c) => `<td>${c}</td>`).join('') + '</tr>').join('') + '</table>');
    } else if (l.startsWith('- ')) {
      const items = [];
      while (i < L.length && L[i].startsWith('- ')) {
        let t = L[i++].slice(2);
        while (i < L.length && /^\s+\S/.test(L[i])) t += ' ' + L[i++].trim();
        items.push(`<li>${inline(t)}</li>`);
      }
      out.push(`<ul>${items.join('')}</ul>`);
    } else out.push(`<p>${inline(take((x) => /^(#{1,3} |```|\||- |>|!\[)/.test(x) || x.trim() === '---'))}</p>`);
  }
  return out.join('\n').replace(/<p>(<strong>(Abstract|Resumo)\.)/, '<p class="abstract">$1');
}

const CSS = `
@page { size: A4; margin: 25mm 24mm 24mm; }
body { font: 10.5pt/1.5 'Palatino Linotype', 'Book Antiqua', Georgia, serif; color: #111; }
/* bloco de titulo centrado, como a primeira pagina do paper do Bitcoin */
img.logo { width: 54mm; display: block; margin: 0 auto 9mm; }
h1 { font-size: 27pt; margin: 0 0 1.5mm; text-align: center; }
h1 + p { text-align: center; font-size: 12.5pt; margin-bottom: 4mm; }
h1 + p + p, h1 + p + p + p { text-align: center; font-size: 9pt; color: #555; margin-bottom: 1.5mm; }
p.abstract { margin: 9mm 14mm 6mm; font-size: 9.8pt; }
h2 { font-size: 13.5pt; margin: 9mm 0 3mm; break-after: avoid; }
h3 { font-size: 11pt; font-style: italic; margin: 6mm 0 2mm; break-after: avoid; }
p { margin: 0 0 2.8mm; text-align: justify; hyphens: auto; orphans: 3; widows: 3; }
ul { margin: 0 0 3mm; padding-left: 5mm; } li { margin-bottom: 1.3mm; text-align: justify; hyphens: auto; }
hr { display: none; }
a { color: #0b4f8a; text-decoration: none; }
code, pre { font: 8.6pt Consolas, monospace; overflow-wrap: anywhere; }
pre { margin: 3mm 0 4mm; padding: 2.5mm 4mm; border-left: 0.5mm solid #111; white-space: pre-wrap; break-inside: avoid; }
blockquote { margin: 5mm 14mm; padding: 2.5mm 4mm; border: 0.25mm solid #111; font-size: 9.5pt; }
/* tabela so com fios horizontais */
table { border-collapse: collapse; width: 100%; margin: 3mm 0 5mm; font-size: 9.2pt; line-height: 1.4; break-inside: avoid;
  border-top: 0.4mm solid #111; border-bottom: 0.4mm solid #111; }
th, td { padding: 1.6mm 2.5mm 1.6mm 0; text-align: left; vertical-align: top; border-bottom: 0.15mm solid #bbb; }
th { border-bottom: 0.25mm solid #111; }
tr:last-child td { border-bottom: 0; }
figure { margin: 6mm 0 2mm; text-align: center; break-inside: avoid; break-after: avoid; }
figure svg { max-width: 100%; height: auto; }
figure + p { text-align: center; font-size: 9pt; margin: 0 12mm 6mm; }
`;

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  // checagem minima: se o conversor quebrar, falha aqui e nao num PDF torto
  const t = html('# T\n\n- a **b**\n  c\n\n| x | y |\n| --- | --- |\n| `1` | [l](f.md) |\n');
  for (const s of ['<h1>T</h1>', '<li>a <strong>b</strong> c</li>', '<td><code>1</code></td>', `href="${REPO}f.md"`]) {
    if (!t.includes(s)) throw new Error('conversor quebrado: faltou ' + s);
  }
  const logo = fs.readFileSync(path.join(RAIZ, 'public', 'faucetchain-lockup.png')).toString('base64');
  const browser = await chromium.launch({ channel: 'chrome' });
  const page = await browser.newPage();
  for (const [origem, destino, lang] of DOCS) {
    const corpo = html(fs.readFileSync(path.join(RAIZ, origem), 'utf8'));
    await page.setContent(`<!doctype html><html lang="${lang}"><meta charset="utf-8"><style>${CSS}</style>`
      + `<img class="logo" src="data:image/png;base64,${logo}">${corpo}</html>`);
    await page.pdf({
      path: path.join(RAIZ, destino), format: 'A4', printBackground: true, displayHeaderFooter: true,
      headerTemplate: '<span></span>',
      footerTemplate: '<div style="font:8pt Georgia;color:#5a5a5a;width:100%;text-align:center">FaucetChain · <span class="pageNumber"></span> / <span class="totalPages"></span></div>',
    });
    console.log('ok', destino);
  }
  await browser.close();
}
