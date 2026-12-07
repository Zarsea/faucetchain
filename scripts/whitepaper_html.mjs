// Markdown do whitepaper -> HTML. Usado pelo gera_whitepaper_pdf.mjs (Node) e pela
// aba Whitepaper do site (navegador), para os dois sairem do mesmo .md.
// Cobre so o markdown que o documento usa; um construto novo aparece como texto
// cru, visivel e portanto corrigivel.
//
// `figura(caminho, alt)` devolve o HTML de uma imagem `![alt](caminho)`: o PDF
// poe o SVG inline, o site aponta para /public.

export const REPO = 'https://github.com/Zarsea/faucetchain/blob/main/';

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
const inline = (s) => esc(s)
  .replace(/`([^`]+)`/g, '<code>$1</code>')
  .replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, t, u) => `<a href="${u.startsWith('http') ? u : REPO + u}">${t}</a>`)
  .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  .replace(/\*([^*]+)\*/g, '<em>$1</em>');

export function html(md, figura) {
  const L = md.split(/\r?\n/), out = [];
  let i = 0;
  // junta as linhas de continuacao de um bloco ate a proxima linha que abre outro
  const take = (stop) => { const b = []; while (i < L.length && L[i].trim() && !stop(L[i])) b.push(L[i++].trim()); return b.join(' '); };
  while (i < L.length) {
    const l = L[i];
    let m;
    if (!l.trim()) { i++; continue; }
    if (l.startsWith('```')) {
      const b = []; i++;
      while (i < L.length && !L[i].startsWith('```')) b.push(L[i++]);
      i++; out.push(`<pre>${esc(b.join('\n'))}</pre>`);
    } else if (/^#{1,3} /.test(l)) {
      const n = l.indexOf(' '); out.push(`<h${n}>${inline(l.slice(n + 1))}</h${n}>`); i++;
    } else if (l.trim() === '---') { out.push('<hr>'); i++; }
    // figura: o paragrafo em italico logo abaixo vira a legenda (figure + p)
    else if ((m = /^!\[(.*)\]\((.+)\)$/.exec(l))) { out.push('<figure>' + figura(m[2], m[1]) + '</figure>'); i++; }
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
