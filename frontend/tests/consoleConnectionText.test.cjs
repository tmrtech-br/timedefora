const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const ts = require('typescript');
const vm = require('node:vm');

const source = fs.readFileSync(require('node:path').join(__dirname, '../src/lib/consoleConnectionText.ts'), 'utf8');
const context = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText, context);
const { connectionBannerText, videoOverlayText } = context.exports;

test('primeira conexão exibe Conectando ao console sem contagem de segundos', () => {
  const banner = connectionBannerText({ hadVideo: false, reopeningGame: false, reconnectSeconds: 45 });
  assert.equal(banner.title, 'Conectando ao console');
  assert.equal(banner.body, 'Aguarde o vídeo iniciar.');
  assert.doesNotMatch(banner.body, /45|segundos|Reconectando/i);

  const paused = videoOverlayText({ mode: 'paused', hadVideo: false, reconnectSeconds: 45 });
  assert.equal(paused.title, 'Conectando ao console…');
  assert.equal(paused.body, 'Aguarde o vídeo iniciar.');

  const retrying = videoOverlayText({ mode: 'retrying', hadVideo: false, attempt: 2, maxAttempts: 8 });
  assert.equal(retrying.title, 'Conectando ao console…');
  assert.equal(retrying.body, 'Aguarde o vídeo iniciar.');
});

test('queda após vídeo mantém Reconectando ao console com contagem e Reabrindo o jogo contratado', () => {
  const banner = connectionBannerText({ hadVideo: true, reopeningGame: false, reconnectSeconds: 30 });
  assert.equal(banner.title, 'Reconectando ao console');
  assert.equal(
    banner.body,
    'Estamos tentando recuperar a conexão por mais 30 segundos. Os controles estão pausados. O tempo perdido será acrescentado à sessão ou ficará disponível para remarcar ou estornar.',
  );

  const reopening = connectionBannerText({ hadVideo: true, reopeningGame: true, reconnectSeconds: 20 });
  assert.equal(reopening.title, 'Reabrindo o jogo contratado');
  assert.match(reopening.body, /por mais 20 segundos/);

  const paused = videoOverlayText({ mode: 'paused', hadVideo: true, reconnectSeconds: 30 });
  assert.equal(paused.title, 'Reconectando ao console');
  assert.equal(paused.body, 'Tentaremos reconectar por mais 30 segundos. Os controles estão pausados.');

  const pausedOtherTab = videoOverlayText({ mode: 'paused', hadVideo: false, reconnectSeconds: undefined });
  assert.equal(pausedOtherTab.title, 'Vídeo e controles pausados');
  assert.equal(pausedOtherTab.body, 'A sessão está em outra aba ou aparelho.');

  const retrying = videoOverlayText({ mode: 'retrying', hadVideo: true, attempt: 3, maxAttempts: 8 });
  assert.equal(retrying.title, 'Reconectando ao console…');
  assert.match(retrying.body, /tentativa 3 de 8/);
});


test('screen recovery keeps the player informed until confirmation', () => {
  const { screenRecoveryText } = context.exports;
  assert.match(screenRecoveryText('checking'), /controle continua pausado/i);
  assert.match(screenRecoveryText('reopening'), /reabrindo/i);
  assert.match(screenRecoveryText('failed'), /suporte/i);
  assert.match(screenRecoveryText('released'), /controle foi liberado/i);
  assert.equal(screenRecoveryText('confirmed'), null);
});

test('card 457: vídeo fica coberto só enquanto a tela é conferida ou o jogo reaberto', () => {
  const { screenCoverActive, SCREEN_COVER_MAX_MS } = context.exports;
  assert.equal(screenCoverActive('checking', false), true);
  assert.equal(screenCoverActive('reopening', false), true);
  for (const state of ['confirmed', 'failed', 'released', 'desconhecido', null, undefined]) {
    assert.equal(screenCoverActive(state, false), false, String(state));
  }
  // Prazo esgotado sem resposta: a cobertura sai mesmo que o último estado lido continue pendente.
  assert.equal(screenCoverActive('checking', true), false);
  assert.equal(screenCoverActive('reopening', true), false);
  assert.ok(SCREEN_COVER_MAX_MS > 120_000 && SCREEN_COVER_MAX_MS <= 150_000);
});

test('card 457: página cobre o vídeo, silencia e não bloqueia os botões', () => {
  const page = fs.readFileSync(require('node:path').join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  assert.match(page, /muted=\{muted \|\| screenCovered\}/);
  assert.match(page, /screenCovered && <div className="screen-cover"/);
  assert.match(page, /setTimeout\(\(\) => setCoverExpired\(true\), SCREEN_COVER_MAX_MS\)/);
  const css = fs.readFileSync(require('node:path').join(__dirname, '../src/app/globals.css'), 'utf8');
  const rule = css.match(/\.screen-cover \{[^}]*\}/)[0];
  assert.match(rule, /pointer-events: none/);
  assert.match(rule, /background: #050409;/);
});
