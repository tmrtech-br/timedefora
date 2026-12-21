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
