const test = require('node:test');
const assert = require('node:assert');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const read = (file) => readFileSync(path.join(__dirname, '..', file), 'utf8');

function loadTs(file) {
  const { outputText } = ts.transpileModule(read(file), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const module = { exports: {} };
  vm.runInNewContext(outputText, {
    module,
    exports: module.exports,
    URL,
    crypto,
    TextEncoder,
    Uint8Array,
    Math,
    String,
  });
  return module.exports;
}

test('Card 611: detectChannelPlatform identifica plataformas conhecidas e recusa domínios parecidos', () => {
  const { detectChannelPlatform } = loadTs('src/lib/streamerApplication.ts');
  assert.strictEqual(typeof detectChannelPlatform, 'function');
  const detect = (url) => ({ ...detectChannelPlatform(url) });

  assert.deepStrictEqual(detect('https://twitch.tv/testestreamer'), { key: 'twitch', label: 'Twitch' });
  assert.deepStrictEqual(detect('https://www.twitch.tv/canal'), { key: 'twitch', label: 'Twitch' });
  assert.deepStrictEqual(detect('https://youtube.com/@canal'), { key: 'youtube', label: 'YouTube' });
  assert.deepStrictEqual(detect('https://youtu.be/canal'), { key: 'youtube', label: 'YouTube' });
  assert.deepStrictEqual(detect('https://kick.com/canal'), { key: 'kick', label: 'Kick' });
  assert.deepStrictEqual(detect('https://www.tiktok.com/@canal'), { key: 'tiktok', label: 'TikTok' });
  assert.deepStrictEqual(detect('https://instagram.com/canal'), { key: 'instagram', label: 'Instagram' });

  // Domínio parecido não pode ser confundido com a plataforma oficial.
  assert.deepStrictEqual(detect('https://twitch.tv.exemplo.com/canal'), { key: 'other', label: null });
  assert.deepStrictEqual(detect('https://meusite.com.br/live'), { key: 'other', label: null });
  assert.deepStrictEqual(detect(''), { key: 'other', label: null });
});

test('Card 611: tela de confirmação separa os dados em lista semântica com rótulos, ícones e aviso informativo', () => {
  const source = read('src/app/parceiro-streamer/confirmar/page.tsx');

  // Remove o bloco antigo em texto corrido.
  assert.ok(!source.includes('<b>{preview.name}</b><br />{preview.channel_url}'));

  // Dados em linhas/cartões separados (<dl>, <dt>, <dd>) com rótulos claros e ícones.
  assert.ok(source.includes('<dl'));
  assert.ok(source.includes('<dt'));
  assert.ok(source.includes('<dd'));
  assert.ok(source.includes('Nome'));
  assert.ok(source.includes('Link do canal'));
  assert.ok(source.includes('UserRound'));
  assert.ok(source.includes('detectChannelPlatform'));

  // Aviso em caixa informativa, botão principal e link secundário discreto.
  assert.ok(source.includes('kind="info"'));
  assert.ok(source.includes('Se não foi você que enviou, apenas feche esta página.'));
  assert.ok(source.includes('Confirmar meu e-mail'));
  assert.ok(source.includes('Enviar uma nova candidatura'));

  // Segurança: o link do canal vindo do formulário continua texto simples, nunca <a href={preview.channel_url}>.
  assert.ok(!source.includes('href={preview.channel_url}'));

  // Só usa os campos devolvidos pela API (name, channel_url, confirmed).
  assert.ok(!source.includes('email_masked') && !source.includes('masked_email'));
});

test('Card 611: cobre todos os estados (carregando, inválido/expirado, já confirmada e sucesso) no mesmo padrão visual', () => {
  const source = read('src/app/parceiro-streamer/confirmar/page.tsx');

  assert.ok(source.includes('aria-busy'));
  assert.ok(source.includes('Link indisponível'));
  assert.ok(source.includes('E-mail já confirmado'));
  assert.ok(source.includes('E-mail confirmado'));
  assert.ok(source.includes('Se os dados puderem ser analisados, respondemos por e-mail.'));
});

test('Card 611: estilos dedicados garantem quebra segura de URL, alvos de 44px e redução de movimento', () => {
  const css = read('src/app/parceiro-streamer/confirmar/confirm.module.css');

  assert.ok(css.includes('overflow-wrap: anywhere'));
  assert.ok(css.includes('min-height: 44px'));
  assert.ok(css.includes(':focus-visible'));
  assert.ok(css.includes('prefers-reduced-motion'));
});
