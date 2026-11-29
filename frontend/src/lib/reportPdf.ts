/**
 * Relatórios em PDF gerados no navegador (sem dependências): capa com cabeçalho, cartões de resumo,
 * tabelas com larguras calculadas pelo conteúdo, números alinhados à direita e paginação.
 */
export type PdfTable = {
  title: string; headers: string[]; rows: (string | number)[][];
  /** Pesos opcionais das colunas; sem eles a largura segue o conteúdo. */
  printWidths?: number[];
};
export type PdfOptions = { landscape?: boolean };

// Larguras oficiais da Helvetica (milésimos do corpo) para os caracteres 32 a 126.
const REGULAR = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584];
const BOLD = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778, 722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278, 278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500, 389, 280, 389, 584];
// Sinais fora do Latin-1 que existem na codificação WinAnsi.
const WIN_ANSI: Record<string, number> = { '€': 0x80, '…': 0x85, '‘': 0x91, '’': 0x92, '“': 0x93, '”': 0x94, '•': 0x95, '–': 0x96, '—': 0x97 };
const clean = (value: string) => value.replace(/[   ]/g, ' ').replace(/−/g, '-').replace(/×/g, 'x').replace(/\r?\n/g, ' ');

function byteOf(char: string) {
  const code = char.charCodeAt(0);
  if (code >= 32 && code <= 126) return code;
  if (code >= 160 && code <= 255) return code;
  return WIN_ANSI[char] ?? 45;
}
const encode = (value: string) => Array.from(clean(value)).map((char) => byteOf(char).toString(16).padStart(2, '0')).join('');

export function textWidth(value: string, size: number, bold = false) {
  const table = bold ? BOLD : REGULAR;
  let total = 0;
  for (const char of clean(value)) {
    const base = char.normalize('NFD')[0];
    total += table[base.charCodeAt(0) - 32] ?? 556;
  }
  return (total * size) / 1000;
}

/** Quebra o texto para caber na largura; palavras maiores que a coluna são divididas. */
function wrap(value: string, width: number, size: number, bold = false): string[] {
  const lines: string[] = [];
  let line = '';
  for (const word of clean(value).split(' ')) {
    const candidate = line ? `${line} ${word}` : word;
    if (textWidth(candidate, size, bold) <= width) { line = candidate; continue; }
    if (line) lines.push(line);
    line = '';
    for (const char of word) {
      if (line && textWidth(line + char, size, bold) > width) { lines.push(line); line = ''; }
      line += char;
    }
  }
  lines.push(line);
  return lines;
}

const NUMERIC = /^(?:-\s?)?(?:R\$\s?)?-?[\d.]+(?:,\d+)?\s?%?$|^—$/;
const INK = '0.13 0.09 0.22';
const SOFT = '0.40 0.36 0.50';
const BRAND = '0.36 0.20 0.66';
const LINE = '0.87 0.85 0.92';

export function buildReportPdf(title: string, subtitle: string, tables: PdfTable[], issuedAt: string, options: PdfOptions = {}): string {
  const [pageWidth, pageHeight] = options.landscape ? [842, 595] : [595, 842];
  const margin = 36;
  const inner = pageWidth - margin * 2;
  const bottom = 58;

  const text = (value: string, x: number, y: number, size: number, bold = false, color = INK) =>
    `${color} rg BT /F${bold ? 2 : 1} ${size} Tf ${x.toFixed(2)} ${y.toFixed(2)} Td <${encode(value)}> Tj ET\n`;
  const right = (value: string, x: number, y: number, size: number, bold = false, color = INK) =>
    text(value, x - textWidth(value, size, bold), y, size, bold, color);
  const box = (x: number, y: number, width: number, height: number, color: string) =>
    `${color} rg ${x.toFixed(2)} ${y.toFixed(2)} ${width.toFixed(2)} ${height.toFixed(2)} re f\n`;

  const pages: string[] = [];
  const cover = box(0, pageHeight - 104, pageWidth, 104, '0.13 0.07 0.24') + box(0, pageHeight - 108, pageWidth, 4, '0.55 0.36 0.90')
    + text('timedefora', margin, pageHeight - 36, 12, true, '0.78 0.68 1')
    + text(title, margin, pageHeight - 62, 20, true, '1 1 1')
    + text(subtitle, margin, pageHeight - 83, 10, false, '0.86 0.83 0.94')
    + right(`Emitido em ${issuedAt}`, pageWidth - margin, pageHeight - 36, 9, false, '0.78 0.74 0.88');
  const running = text('timedefora', margin, pageHeight - 34, 10, true, BRAND)
    + right(title, pageWidth - margin, pageHeight - 34, 9, false, SOFT) + box(margin, pageHeight - 44, inner, 0.8, LINE);
  let page = cover;
  let y = pageHeight - 138;
  const nextPage = () => { pages.push(page); page = running; y = pageHeight - 72; };
  const room = (height: number) => { if (y - height < bottom) { nextPage(); return false; } return true; };

  const sectionTitle = (label: string, count?: number) => {
    page += box(margin, y - 2, 4, 13, '0.55 0.36 0.90') + text(label, margin + 11, y, 12.5, true);
    if (count !== undefined) page += right(`${count.toLocaleString('pt-BR')} ${count === 1 ? 'registro' : 'registros'}`, pageWidth - margin, y, 8.5, false, SOFT);
    y -= 20;
  };

  /** Resumo (indicador, valor) vira uma grade de cartões. */
  const cards = (table: PdfTable) => {
    const perRow = options.landscape ? 5 : 3;
    const gap = 8;
    const width = (inner - gap * (perRow - 1)) / perRow;
    const height = 50;
    room(20 + height);
    sectionTitle(table.title);
    table.rows.forEach((row, index) => {
      const column = index % perRow;
      if (column === 0) { if (index) y -= height + gap; room(height); }
      const x = margin + column * (width + gap);
      page += box(x, y - height + 10, width, height, '0.965 0.953 0.992') + box(x, y + 8, width, 2, '0.55 0.36 0.90');
      page += text(wrap(String(row[0]), width - 18, 8.5)[0], x + 9, y - 8, 8.5, false, SOFT);
      const value = String(row[1]);
      const size = textWidth(value, 15, true) > width - 18 ? 11 : 15;
      page += text(wrap(value, width - 18, size, true)[0], x + 9, y - 29, size, true);
    });
    y -= height + 18;
  };

  const grid = (table: PdfTable) => {
    const size = table.headers.length > 6 ? 8 : 9;
    const pad = 6;
    const lineHeight = size + 3.5;
    const numeric = table.headers.map((_, i) => i > 0 && table.rows.length > 0 && table.rows.every((row) => NUMERIC.test(clean(String(row[i] ?? '')).trim())));
    // Largura natural de cada coluna (limitada), distribuída na largura útil.
    const natural = table.headers.map((header, i) => {
      const longest = Math.max(textWidth(header, size, true), ...table.rows.slice(0, 200).map((row) => textWidth(String(row[i] ?? ''), size)));
      return Math.min(Math.max(longest + pad * 2, 38), inner * 0.5);
    });
    const weights = table.printWidths?.length === table.headers.length ? table.printWidths : natural;
    const total = weights.reduce((sum, w) => sum + w, 0);
    const widths = weights.map((w) => (w / total) * inner);
    const left = widths.map((_, i) => margin + widths.slice(0, i).reduce((sum, w) => sum + w, 0));
    const cell = (value: string, i: number, atY: number, bold: boolean, color: string) =>
      numeric[i] ? right(value, left[i] + widths[i] - pad, atY, size, bold, color) : text(value, left[i] + pad, atY, size, bold, color);

    const header = () => {
      const labels = table.headers.map((label, i) => wrap(label, widths[i] - pad * 2, size, true));
      const height = Math.max(...labels.map((l) => l.length)) * lineHeight + 8;
      page += box(margin, y - height + size + 4, inner, height, '0.925 0.900 0.980') + box(margin, y - height + size + 3, inner, 1.1, '0.55 0.36 0.90');
      labels.forEach((lines, i) => lines.forEach((line, n) => { page += cell(line, i, y - n * lineHeight, true, BRAND); }));
      y -= height + 2;
    };

    room(80);
    sectionTitle(table.title, table.rows.length);
    if (!table.rows.length) {
      page += box(margin, y - 14, inner, 28, '0.97 0.965 0.985') + text('Nenhum registro no período.', margin + 10, y - 4, 9.5, false, SOFT);
      y -= 40;
      return;
    }
    header();
    table.rows.forEach((row, index) => {
      const cells = table.headers.map((_, i) => wrap(String(row[i] ?? ''), widths[i] - pad * 2, size));
      const height = Math.max(...cells.map((c) => c.length)) * lineHeight + 7;
      if (!room(height)) { sectionTitle(`${table.title} (continuação)`); header(); }
      if (index % 2) page += box(margin, y - height + size + 3, inner, height, '0.975 0.968 0.990');
      page += box(margin, y - height + size + 3, inner, 0.5, LINE);
      cells.forEach((lines, i) => lines.forEach((line, n) => { page += cell(line, i, y - n * lineHeight, false, INK); }));
      y -= height;
    });
    y -= 22;
  };

  for (const table of tables) {
    if (/^(resumo|indicadores)/i.test(table.title) && table.headers.length === 2 && table.rows.length) cards(table);
    else grid(table);
  }
  pages.push(page);

  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    `<< /Type /Pages /Count ${pages.length} /Kids [${pages.map((_, i) => `${5 + i * 2} 0 R`).join(' ')}] >>`,
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>',
  ];
  pages.forEach((body, i) => {
    const stream = body + box(margin, 42, inner, 0.8, LINE) + text(`timedefora · ${title}`, margin, 29, 8.5, false, SOFT)
      + right(`Página ${i + 1} de ${pages.length}`, pageWidth - margin, 29, 8.5, false, SOFT);
    objects.push(`<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${pageWidth} ${pageHeight}] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents ${6 + i * 2} 0 R >>`,
      `<< /Length ${stream.length} >>\nstream\n${stream}endstream`);
  });
  let pdf = '%PDF-1.4\n';
  const offsets = objects.map((object, i) => {
    const offset = pdf.length;
    pdf += `${i + 1} 0 obj\n${object}\nendobj\n`;
    return offset;
  });
  const xref = pdf.length;
  pdf += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  pdf += offsets.map((offset) => `${String(offset).padStart(10, '0')} 00000 n \n`).join('');
  pdf += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return pdf;
}

export function downloadReportPdf(title: string, subtitle: string, tables: PdfTable[], filename: string, options: PdfOptions = {}) {
  const issuedAt = new Date().toLocaleString('pt-BR', { timeZone: 'America/Fortaleza', dateStyle: 'short', timeStyle: 'short' });
  const pdf = buildReportPdf(title, subtitle, tables, issuedAt, options);
  const url = URL.createObjectURL(new Blob([pdf], { type: 'application/pdf' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
