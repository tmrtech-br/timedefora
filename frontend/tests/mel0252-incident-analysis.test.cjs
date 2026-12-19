const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

function loadTs(rel) {
  const source = fs.readFileSync(path.join(__dirname, '..', rel), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const mod = { exports: {} };
  new Function('module', 'exports', outputText)(mod, mod.exports);
  return mod.exports;
}

const { parseAnalysis, groupAnalysisSections } = loadTs('src/lib/analysisBlocks.ts');

test('MEL-0252: organiza os quatro títulos da IA em blocos e seções, sem perder texto', () => {
  const content = [
    'LINHA DO TEMPO',
    '12:00 reserva confirmada',
    '12:05 preparo falhou',
    '',
    'CAUSA PROVÁVEL (certeza média)',
    'Console sem sinal HDMI após o wake.',
    '',
    'EVIDÊNCIAS',
    '- Preparo com status failed',
    '- Agente online',
    '',
    'PRÓXIMOS PASSOS:',
    '1. Verificar o cabo',
    '2. Reiniciar o console',
  ].join('\n');
  const blocks = parseAnalysis(content);
  assert.deepEqual(blocks.filter((b) => b.kind === 'heading').map((b) => b.text),
    ['LINHA DO TEMPO', 'CAUSA PROVÁVEL (certeza média)', 'EVIDÊNCIAS', 'PRÓXIMOS PASSOS']);
  assert.deepEqual(blocks[1], { kind: 'paragraph', text: '12:00 reserva confirmada\n12:05 preparo falhou' });
  assert.deepEqual(blocks[5], { kind: 'list', items: ['Preparo com status failed', 'Agente online'] });
  assert.deepEqual(blocks[7], { kind: 'list', items: ['Verificar o cabo', 'Reiniciar o console'] });

  const sections = groupAnalysisSections(blocks);
  assert.equal(sections.length, 4);
  assert.deepEqual(sections.map((s) => s.heading),
    ['LINHA DO TEMPO', 'CAUSA PROVÁVEL (certeza média)', 'EVIDÊNCIAS', 'PRÓXIMOS PASSOS']);
  assert.deepEqual(sections[2].blocks, [{ kind: 'list', items: ['Preparo com status failed', 'Agente online'] }]);
});

test('MEL-0252: título com texto na mesma linha, numerado ou Markdown vira título + parágrafo', () => {
  const blocks = parseAnalysis([
    '1. LINHA DO TEMPO:',
    '12:00 abertura',
    'CAUSA PROVÁVEL (certeza alta): agente offline desde 12:00.',
    '## Próximos passos:',
    '- Conferir energia',
  ].join('\n'));
  assert.deepEqual(blocks, [
    { kind: 'heading', text: '1. LINHA DO TEMPO' },
    { kind: 'paragraph', text: '12:00 abertura' },
    { kind: 'heading', text: 'CAUSA PROVÁVEL (certeza alta)' },
    { kind: 'paragraph', text: 'agente offline desde 12:00.' },
    { kind: 'heading', text: 'Próximos passos' },
    { kind: 'list', items: ['Conferir energia'] },
  ]);
});

test('MEL-0252: texto sem títulos continua legível e siglas curtas com dois-pontos não viram título', () => {
  const blocks = parseAnalysis('HDMI: sem sinal após o wake.\nPS5 reiniciou.\n\nSegundo parágrafo.');
  assert.deepEqual(blocks, [
    { kind: 'paragraph', text: 'HDMI: sem sinal após o wake.\nPS5 reiniciou.' },
    { kind: 'paragraph', text: 'Segundo parágrafo.' },
  ]);
  assert.deepEqual(groupAnalysisSections(blocks), [{
    blocks: [
      { kind: 'paragraph', text: 'HDMI: sem sinal após o wake.\nPS5 reiniciou.' },
      { kind: 'paragraph', text: 'Segundo parágrafo.' },
    ],
  }]);
});

test('MEL-0252: conteúdo vazio não gera blocos e HTML é preservado como texto', () => {
  assert.deepEqual(parseAnalysis(''), []);
  assert.deepEqual(parseAnalysis(undefined), []);
  assert.deepEqual(parseAnalysis('<script>alert(1)</script>'), [{ kind: 'paragraph', text: '<script>alert(1)</script>' }]);
});

test('MEL-0252: Ops usa o texto integral nos botões e não inventa campos estruturados', () => {
  const ops = fs.readFileSync(path.join(__dirname, '..', 'src/components/admin/Ops.tsx'), 'utf8');
  assert.match(ops, /label: 'Analisar com a IA'/);
  assert.match(ops, /setAnalysis\(\{ id: String\(r\.id\), label: String\(r\.description\) \}\)/);
  assert.match(ops, /parseAnalysis\(current\.content\)/);
  assert.match(ops, /ai-analysis-section/);
  assert.doesNotMatch(ops, /dangerouslySetInnerHTML/);
  const css = fs.readFileSync(path.join(__dirname, '..', 'src/app/admin.css'), 'utf8');
  assert.match(css, /\.btn\.btn-wrap\s*\{[^}]*height:\s*auto[^}]*white-space:\s*normal/);
});
