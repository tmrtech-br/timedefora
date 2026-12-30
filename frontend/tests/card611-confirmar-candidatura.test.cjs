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

test('Card 611: isDefinitiveInvalidLinkError distingue link inválido (invalid_link/410/422) de falha temporária (404 genérico/rede/5xx/429)', () => {
  const { isDefinitiveInvalidLinkError } = loadTs('src/lib/streamerApplication.ts');
  assert.strictEqual(typeof isDefinitiveInvalidLinkError, 'function');

  // Erros definitivos de link inválido/expirado/truncado
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 404, code: 'invalid_link' }), true);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 410, code: 'error' }), true);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 422, code: 'error' }), true);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 400, code: 'invalid_link' }), true);

  // Falhas temporárias (inclusive 404 genérico de proxy/deploy sem invalid_link)
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 404, code: 'error' }), false);
  assert.strictEqual(isDefinitiveInvalidLinkError(new TypeError('Failed to fetch')), false);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 500, code: 'service_unavailable' }), false);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 502, code: 'service_unavailable' }), false);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 503, code: 'service_unavailable' }), false);
  assert.strictEqual(isDefinitiveInvalidLinkError({ status: 429, code: 'rate_limited' }), false);
  assert.strictEqual(isDefinitiveInvalidLinkError(null), false);
  assert.strictEqual(isDefinitiveInvalidLinkError(undefined), false);
});

test('Card 611: ApplicationSummary renderiza <dl> válido em HTML (dl > div > dt + dd diretamente, sem wrapper inválido)', () => {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const { ApplicationSummary } = (() => {
    const source = read('src/app/parceiro-streamer/confirmar/ApplicationSummary.tsx');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        jsx: ts.JsxEmit.ReactJSX,
      },
    });
    const streamerApp = loadTs('src/lib/streamerApplication.ts');
    const fakeStyles = new Proxy({}, { get: (_, prop) => String(prop) });
    const fakeStylesMod = { __esModule: true, default: fakeStyles };
    const fakeIcon = () => React.createElement('svg', { 'aria-hidden': true });
    const customRequire = (id) => {
      if (id === 'react') return React;
      if (id === 'react/jsx-runtime') return require('react/jsx-runtime');
      if (id === 'next/link') return ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children);
      if (id === 'lucide-react') return new Proxy({}, { get: () => fakeIcon });
      if (id === '@/components/busy/Busy') return { BusyButton: ({ children, ...rest }) => React.createElement('button', rest, children) };
      if (id === '@/components/ui') return { Alert: ({ children }) => React.createElement('div', null, children), Skeleton: () => React.createElement('div') };
      if (id === '@/lib/api') return { ApiError: class ApiError extends Error {}, post: async () => ({}) };
      if (id === '@/lib/streamerApplication') return streamerApp;
      if (id === './confirm.module.css') return fakeStylesMod;
      return require(id);
    };
    const module = { exports: {} };
    vm.runInNewContext(outputText, {
      module,
      exports: module.exports,
      require: customRequire,
      URL,
      URLSearchParams,
      String,
      Object,
    });
    return module.exports;
  })();

  assert.strictEqual(typeof ApplicationSummary, 'function');
  const html = renderToStaticMarkup(
    React.createElement(ApplicationSummary, {
      preview: { name: 'Teste Streamer', channel_url: 'https://twitch.tv/testestreamer', confirmed: false },
    }),
  );

  // Deve haver 1 <dl> com 2 grupos <div>, e cada <div> contendo exatamente <dt>...</dt><dd>...</dd> como filhos diretos.
  assert.ok(html.startsWith('<dl ') && html.endsWith('</dl>'), `HTML inesperado: ${html}`);
  assert.ok(html.includes('Teste Streamer'));
  assert.ok(html.includes('https://twitch.tv/testestreamer'));
  assert.ok(html.includes('Twitch'));
  assert.ok(!html.includes('<a '), 'Link do canal não pode ser âncora clicável');

  // Valida que não existe <span> ou <div> irmão direto de <dt>/<dd> dentro de <dl> > <div>.
  const groups = html.match(/<div class="detailRow">[\s\S]*?<\/div>/g) || [];
  assert.strictEqual(groups.length, 2, `Esperados 2 grupos <div class="detailRow">, encontrados ${groups.length}`);
  for (const group of groups) {
    const inner = group.slice('<div class="detailRow">'.length, -'</div>'.length);
    assert.ok(
      /^<dt\b[\s\S]*<\/dt><dd\b[\s\S]*<\/dd>$/.test(inner),
      `Grupo <dl> > <div> deve conter somente <dt> seguido de <dd> diretamente: ${inner}`,
    );
  }
});

test('Card 611: tela cobre erro temporário com Tentar novamente, região viva persistente e foco após confirmação', () => {
  const source = read('src/app/parceiro-streamer/confirmar/page.tsx');

  // Remove o bloco antigo em texto corrido e não inventa campos ausentes da API.
  assert.ok(!source.includes('<b>{preview.name}</b><br />{preview.channel_url}'));
  assert.ok(!source.includes('href={preview.channel_url}'));
  assert.ok(!source.includes('email_masked') && !source.includes('masked_email'));

  // Erro temporário com botão Tentar novamente separado de Link indisponível e validação de código truncado.
  assert.ok(source.includes('isDefinitiveInvalidLinkError'));
  assert.ok(source.includes('code.length < 20'));
  assert.ok(source.includes('temporary_error'));
  assert.ok(source.includes('Tentar novamente'));
  assert.ok(source.includes('Link indisponível'));

  // Hierarquia, estados e acessibilidade (região viva persistente + foco no título).
  assert.ok(source.includes('kind="info"'));
  assert.ok(source.includes('Se não foi você que enviou, apenas feche esta página.'));
  assert.ok(source.includes('Confirmar meu e-mail'));
  assert.ok(source.includes('Enviar uma nova candidatura'));
  assert.ok(source.includes('aria-busy'));
  assert.ok(source.includes('E-mail já confirmado'));
  assert.ok(source.includes('E-mail confirmado'));
  assert.ok(source.includes('Se os dados puderem ser analisados, respondemos por e-mail.'));
  assert.ok(source.includes('aria-live="polite"'));
  assert.ok(source.includes('tabIndex={-1}'));
  assert.ok(source.includes('.focus()'));
});

test('Card 611: estilos dedicados garantem quebra segura de URL, alvos de 44px e redução de movimento', () => {
  const css = read('src/app/parceiro-streamer/confirmar/confirm.module.css');

  assert.ok(css.includes('overflow-wrap: anywhere'));
  assert.ok(css.includes('min-height: 44px'));
  assert.ok(css.includes(':focus-visible'));
  assert.ok(css.includes('prefers-reduced-motion'));
});
