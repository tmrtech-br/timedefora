/**
 * MEL-0252: organiza o texto livre da análise de incidente em blocos legíveis.
 * Só apresentação: não cria campos, não resume e não altera o conteúdo. Cada trecho do texto
 * original aparece uma vez, na mesma ordem; títulos são os cabeçalhos que a própria IA escreveu.
 */
export type AnalysisBlock =
  | { kind: 'heading'; text: string }
  | { kind: 'paragraph'; text: string }
  | { kind: 'list'; items: string[] };

export type AnalysisBodyBlock = Exclude<AnalysisBlock, { kind: 'heading' }>;

export type AnalysisSection = {
  heading?: string;
  blocks: AnalysisBodyBlock[];
};

const MD_HEADING = /^#{1,6}\s+(.+?)\s*:?$/;
const BOLD_HEADING = /^\*\*([^*]{3,90}?)\*\*\s*:?$/;
const UPPER_TITLE = '(?:[A-ZÀ-ÖØ-Ý]{6,}|[A-ZÀ-ÖØ-Ý]{2,}(?:\\s+[A-ZÀ-ÖØ-Ý]+)+)';
const HEADING_QUALIFIER = '(?:\\s*(?:\\([^)\\n]{1,45}\\)|\\[[^\\]\\n]{1,45}\\]|[–—-]\\s*[^:.\\n]{1,30}))?';
const HEADING = new RegExp(`^(?:\\d{1,2}[.)]\\s+)?${UPPER_TITLE}${HEADING_QUALIFIER}\\s*:?$`);
const HEADING_WITH_TEXT = new RegExp(`^((?:\\d{1,2}[.)]\\s+)?${UPPER_TITLE}${HEADING_QUALIFIER})\\s*:\\s+(\\S.*)$`);
const BULLET = /^(?:[-*•–—]|\d{1,2}[.)])\s+(.+)$/;

function unwrapBold(line: string): string {
  return line.replace(/\*\*([^*]+)\*\*/g, '$1').trim();
}

export function parseAnalysis(content: string): AnalysisBlock[] {
  const blocks: AnalysisBlock[] = [];
  let paragraph: string[] = [];
  let items: string[] = [];
  const flushParagraph = () => {
    if (paragraph.length) blocks.push({ kind: 'paragraph', text: paragraph.join('\n') });
    paragraph = [];
  };
  const flushList = () => {
    if (items.length) blocks.push({ kind: 'list', items });
    items = [];
  };
  const flush = () => { flushParagraph(); flushList(); };

  for (const raw of String(content ?? '').replace(/\r\n?/g, '\n').split('\n')) {
    const trimmed = raw.trim();
    if (!trimmed) { flush(); continue; }
    const md = MD_HEADING.exec(trimmed);
    if (md) {
      flush();
      blocks.push({ kind: 'heading', text: unwrapBold(md[1]).replace(/\s*:$/, '') });
      continue;
    }
    const bold = BOLD_HEADING.exec(trimmed);
    if (bold) {
      flush();
      blocks.push({ kind: 'heading', text: bold[1].trim().replace(/\s*:$/, '') });
      continue;
    }
    const line = unwrapBold(trimmed);
    if (!line) { flush(); continue; }
    if (HEADING.test(line)) {
      flush();
      blocks.push({ kind: 'heading', text: line.replace(/\s*:$/, '') });
      continue;
    }
    const inline = HEADING_WITH_TEXT.exec(line);
    if (inline) {
      flush();
      blocks.push({ kind: 'heading', text: inline[1].trim() });
      paragraph.push(inline[2]);
      continue;
    }
    const bullet = BULLET.exec(line);
    if (bullet) {
      flushParagraph();
      items.push(bullet[1]);
      continue;
    }
    flushList();
    paragraph.push(line);
  }
  flush();
  return blocks;
}

export function groupAnalysisSections(blocks: AnalysisBlock[]): AnalysisSection[] {
  const sections: AnalysisSection[] = [];
  for (const block of blocks) {
    if (block.kind === 'heading') {
      sections.push({ heading: block.text, blocks: [] });
    } else if (sections.length) {
      sections[sections.length - 1].blocks.push(block);
    } else {
      sections.push({ blocks: [block] });
    }
  }
  return sections;
}
