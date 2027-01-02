const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const Module = require('node:module');

const capacitySrc = fs.readFileSync(path.join(__dirname, '../src/lib/agentCapacity.ts'), 'utf8');
const compiled = ts.transpileModule(capacitySrc, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const mod = new Module('agentCapacity');
mod._compile(compiled, 'agentCapacity.js');
const { offerTimeline, formatOfferBand } = mod.exports;

const agentsSrc = fs.readFileSync(path.join(__dirname, '../src/components/admin/Agents.tsx'), 'utf8');
const agentsCss = fs.readFileSync(path.join(__dirname, '../src/components/admin/agents.module.css'), 'utf8');

test('capacidade 4 com 1 console ofertado gera 3 vagas livres e 4 vagas ociosas sem oferta', () => {
  const dayStart = Date.parse('2026-11-29T03:00:00Z');
  const dayEnd = dayStart + 24 * 3600 * 1000;
  const intervals = [
    { starts_at: '2026-11-29T11:00:00Z', ends_at: '2026-11-30T01:00:00Z', consoles: ['PS5-01'] },
  ];
  const bands = offerTimeline(intervals, 4, dayStart, dayEnd, dayStart);
  assert.equal(bands.length, 3);
  assert.deepEqual(bands.map((b) => [b.kind, b.remaining]), [
    ['idle', 4],
    ['free', 3],
    ['idle', 4],
  ]);

  const morning = formatOfferBand(bands[0], 4);
  assert.equal(morning.track, 'Sem oferta (4)');
  assert.equal(morning.detail, 'sem console ofertado (4 vagas ociosas)');

  const offered = formatOfferBand(bands[1], 4);
  assert.equal(offered.track, '3 livres');
  assert.equal(offered.detail, '3 vagas livres (1 console ofertado: PS5-01)');

  // Faixa curta (< 3 h) usa texto compacto na barra sem cortar e mantém detalhe completo
  const night = formatOfferBand(bands[2], 4);
  assert.equal(night.track, '4');
  assert.equal(night.detail, 'sem console ofertado (4 vagas ociosas)');
});

test('formatOfferBand cobre singular, lotado e excesso com linguagem clara', () => {
  const h = 3600 * 1000;
  const oneFree = formatOfferBand({ start: 0, end: 4 * h, consoles: ['PS5-01', 'PS5-02', 'PS5-03'], remaining: 1, kind: 'free' }, 4);
  assert.equal(oneFree.track, '1 livre');
  assert.equal(oneFree.detail, '1 vaga livre (3 consoles ofertados: PS5-01, PS5-02, PS5-03)');

  const full = formatOfferBand({ start: 0, end: 4 * h, consoles: ['PS5-01', 'PS5-02'], remaining: 0, kind: 'full' }, 2);
  assert.equal(full.track, 'Lotado');
  assert.equal(full.detail, 'lotado (2/2 consoles ofertados: PS5-01, PS5-02)');

  const excess = formatOfferBand({ start: 0, end: 4 * h, consoles: ['PS5-01', 'PS5-02', 'PS5-03'], remaining: -1, kind: 'excess' }, 2);
  assert.equal(excess.track, '+1 excesso');
  assert.equal(excess.detail, 'excesso de 1 (3/2 consoles ofertados: PS5-01, PS5-02, PS5-03)');

  const oneIdle = formatOfferBand({ start: 0, end: 4 * h, consoles: [], remaining: 1, kind: 'idle' }, 1);
  assert.equal(oneIdle.detail, 'sem console ofertado (1 vaga ociosa)');
});

test('Agents.tsx inicia cards retraídos, limita 5 visíveis com rolagem fixa e usa Vagas por horário', () => {
  assert.match(agentsSrc, /MAX_VISIBLE_AGENT_CARDS\s*=\s*5/);
  assert.match(agentsSrc, /useState<Record<string,\s*boolean>>\(\{\}\)/);
  assert.match(agentsSrc, /aria-expanded=\{expanded\}/);
  assert.match(agentsSrc, /aria-controls=\{expanded \? bodyId : undefined\}/);
  assert.match(agentsSrc, /expanded\s*\?\s*'Retrair'\s*:\s*'Expandir'/);
  assert.match(agentsSrc, /Sessões ativas agora/);
  assert.doesNotMatch(agentsSrc, /Ocupação semanal/);
  assert.doesNotMatch(agentsSrc, /agentCardsHasExpanded/);
  assert.match(agentsSrc, /<h4>Vagas por horário<\/h4>/);
  assert.match(agentsSrc, /Vagas livres/);
  assert.match(agentsSrc, /Sem console ofertado/);
  assert.match(agentsCss, /\.agentCardsScrollable\s*\{[\s\S]*overflow-y:\s*auto/);
  assert.doesNotMatch(agentsCss, /agentCardsHasExpanded/);
  const scrollRule = agentsCss.match(/\.agentCardsScrollable\s*\{[^}]*\}/);
  assert.ok(scrollRule, 'regra .agentCardsScrollable deve existir');
  assert.doesNotMatch(scrollRule[0], /overscroll-behavior:\s*contain/);
});
