const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadTs(relPath, mocks = {}) {
  const fullPath = path.join(__dirname, '..', 'src', relPath);
  const code = ts.transpileModule(fs.readFileSync(fullPath, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const context = {
    exports: {},
    module: { exports: {} },
    require: (name) => (name in mocks ? mocks[name] : require(name)),
    window: { setInterval: () => 1, clearInterval() {} },
  };
  context.module.exports = context.exports;
  vm.runInNewContext(code, context);
  return context.module.exports;
}

const cssStub = new Proxy({}, { get: (_, prop) => String(prop) });

const EXPECTED_STAGES = {
  device_validated: 'Verificando o console',
  session_created: 'Chamando o console',
  console_join: 'Console respondeu, conectando',
  control_ack: 'Estabelecendo a conexão',
  media_video: 'Recebendo a imagem e abrindo o jogo',
};

const EXPECTED_ESTIMATE = 'O preparo costuma levar 30 a 45 s';

function loadModules() {
  const stageMod = loadTs('lib/preparationStage.ts');
  const compMod = loadTs('components/PreparationLoading.tsx', {
    './PreparationLoading.module.css': { __esModule: true, default: cssStub },
    '@/lib/preparationStage': stageMod,
  });
  return { stageMod, PreparationLoading: compMod.default };
}

test('Card 561: mapeia exatamente as 5 etapas do PR 811 para português claro e estimativa do preparo', () => {
  const { stageMod } = loadModules();
  assert.equal(stageMod.PREPARATION_STAGE_ESTIMATE, EXPECTED_ESTIMATE);
  assert.deepEqual(Object.keys(stageMod.PREPARATION_STAGE_LABELS).sort(), Object.keys(EXPECTED_STAGES).sort());
  for (const [stage, label] of Object.entries(EXPECTED_STAGES)) {
    assert.equal(stageMod.getPreparationStageLabel(stage), label, stage);
  }
});

test('Card 561: etapa ausente, vazia, desconhecida ou de protótipo retorna null com segurança', () => {
  const { stageMod } = loadModules();
  for (const invalid of [
    undefined,
    null,
    '',
    ' ',
    'network_firewall',
    'control_udp',
    'etapa_desconhecida',
    'toString',
    'constructor',
    '__proto__',
    123,
  ]) {
    assert.equal(stageMod.getPreparationStageLabel(invalid), null, String(invalid));
  }
});

test('Card 561 (RV813): sem stage (ou stage desconhecido) mantém contêiner aria-live vazio e exibe só loader e frases', () => {
  const { PreparationLoading } = loadModules();
  for (const stage of [undefined, null, '', 'network_firewall', 'segredo_interno']) {
    const html = renderToStaticMarkup(React.createElement(PreparationLoading, { stage }));
    assert.match(html, /class="liveRegion"[^>]*aria-live="polite"[^>]*><\/div>/, `aria-live sempre montado e vazio para ${String(stage)}`);
    assert.match(html, /class="loader"/, `loader presente para ${String(stage)}`);
    assert.match(html, /class="phrase"/, `frases presentes para ${String(stage)}`);
    assert.doesNotMatch(html, /costuma levar 30 a 45 s/i, `sem estimativa para ${String(stage)}`);
    assert.doesNotMatch(html, /data-stage=/, `sem data-stage para ${String(stage)}`);
    assert.doesNotMatch(html, /network_firewall|segredo_interno/, 'não vaza valor desconhecido');
  }
});

test('Card 561 (RV813): cada etapa conhecida renderiza rótulo em português + estimativa dentro do contêiner aria-live junto das frases', () => {
  const { PreparationLoading } = loadModules();
  for (const [stage, label] of Object.entries(EXPECTED_STAGES)) {
    const html = renderToStaticMarkup(React.createElement(PreparationLoading, { stage }));
    assert.match(html, /class="liveRegion"[^>]*aria-live="polite"[^>]*><div class="stage" data-stage="/, `etapa dentro de aria-live para ${stage}`);
    assert.match(html, new RegExp(`data-stage="${stage}"`), stage);
    assert.ok(html.includes(label), `rótulo esperado para ${stage}: ${label}`);
    assert.ok(html.includes(EXPECTED_ESTIMATE), `estimativa esperada para ${stage}`);
    assert.doesNotMatch(html, /role="status"/, 'não duplica role="status" da sala de espera');
    assert.match(html, /class="loader"/, `loader preservado para ${stage}`);
    assert.match(html, /class="phrase"/, `frases preservadas para ${stage}`);
  }
});

test('Card 561 (RV813): CSS preserva espaçamento sem etapa e não esconde liveRegion com display:none', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'src', 'components', 'PreparationLoading.module.css'), 'utf8');
  assert.doesNotMatch(css, /\.root\s*\{[^}]*margin-block/, '.root não altera margem quando não há etapa');
  assert.doesNotMatch(css, /\.liveRegion[^{]*\{[^}]*display:\s*none/, 'liveRegion nunca usa display:none');
  assert.match(css, /\.stage\s*\{[^}]*margin:/, 'espaçamento vertical fica só em .stage');
});

test('Card 561 (RV813): sala de espera passa preparation.stage, protege estados negativos e mantém frases e polling', () => {
  const roomSrc = fs.readFileSync(path.join(__dirname, '..', 'src', 'app', 'sessoes', '[id]', 'page.tsx'), 'utf8');
  assert.match(roomSrc, /<PreparationLoading\s+stage=\{r\.preparation\?\.stage\}\s*\/>/);
  // Card 593: a base continua 2500; o intervalo só muda quando a consulta falha.
  assert.match(roomSrc, /useState\(2500\)/);
  assert.match(roomSrc, /useApi<Room>\(`\/reservations\/\$\{id\}\/waiting-room`,\s*pollMs\)/);
  assert.match(roomSrc, /prepExpired\s*\?[\s\S]*?:\s*preparingConsole\s*\?/);
  assert.match(roomSrc, /!err && !\['error', 'failed', 'blocked'\]\.includes\(r\.preparation\?\.status \?\? ''\) && <PreparationLoading stage=\{r\.preparation\?\.stage\} \/>/);

  const compSrc = fs.readFileSync(path.join(__dirname, '..', 'src', 'components', 'PreparationLoading.tsx'), 'utf8');
  for (const phrase of [
    'Prepare o controle para a partida.',
    'Seu tempo de jogo ainda não começou.',
    'Dica: mantenha o navegador sempre atualizado.',
  ]) {
    assert.ok(compSrc.includes(phrase), `frase atual preservada: ${phrase}`);
  }
});
