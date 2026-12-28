// Card 564: entrada fria mais rápida na home — pré-início de uso único (sem cache de reserva/preço),
// fim da tempestade de prefetch RSC na casca e carregamento sob demanda do assistente/próximo banner.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const readSrc = (rel) => fs.readFileSync(path.join(__dirname, '..', 'src', rel), 'utf8');

function loadApiModule({ fetchImpl, nowImpl }) {
  const code = ts.transpileModule(readSrc('lib/api.ts'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, esModuleInterop: true },
  }).outputText;
  const FakeDate = class extends Date {
    static now() {
      return nowImpl();
    }
  };
  const context = {
    exports: {},
    module: { exports: {} },
    window: {},
    document: { cookie: '' },
    Headers,
    AbortController,
    AbortSignal,
    Date: FakeDate,
    fetch: fetchImpl,
  };
  context.module.exports = context.exports;
  vm.runInNewContext(code, context);
  return context.module.exports;
}

test('prefetchOnce só permite /catalog/home?part=public e bloqueia rotas de reserva, cotação, fila e usuário', () => {
  const calls = [];
  const api = loadApiModule({
    nowImpl: () => 1_000,
    fetchImpl: (url, init) => {
      calls.push({ url, init });
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: new Headers({ 'Content-Type': 'application/json' }),
        text: async () => JSON.stringify({ featured_games: [] }),
      });
    },
  });

  for (const blocked of [
    '/catalog/home?part=live',
    '/catalog/home',
    '/catalog/games/gta-vi/quote',
    '/catalog/games/gta-vi',
    '/reservations',
    '/me/queues',
    '/me/session',
    '/checkout/123',
  ]) {
    api.prefetchOnce(blocked);
  }
  assert.equal(calls.length, 0, 'nenhuma rota fora da allowlist pode iniciar pré-busca');

  api.prefetchOnce('/catalog/home?part=public');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/catalog/home?part=public');
  assert.equal(calls[0].init.cache, 'no-store');
});

test('consumePrefetch é de uso único (sem cache) e deduplica chamadas simultâneas', async () => {
  let fetchCount = 0;
  let now = 5_000;
  const api = loadApiModule({
    nowImpl: () => now,
    fetchImpl: () => {
      fetchCount += 1;
      return Promise.resolve({
        ok: true,
        status: 200,
        headers: new Headers({ 'Content-Type': 'application/json' }),
        text: async () => JSON.stringify({ featured_games: [{ id: 'g1' }] }),
      });
    },
  });

  api.prefetchOnce('/catalog/home?part=public');
  api.prefetchOnce('/catalog/home?part=public');
  assert.equal(fetchCount, 1, 'duas chamadas simultâneas devem reusar a mesma requisição em voo');

  const first = api.consumePrefetch('/catalog/home?part=public');
  assert.ok(first, 'primeira leitura consome a promessa em voo');
  const data = await first;
  assert.equal(JSON.stringify(data), JSON.stringify({ featured_games: [{ id: 'g1' }] }));

  const second = api.consumePrefetch('/catalog/home?part=public');
  assert.equal(second, null, 'segunda leitura não pode devolver cache antigo');
});

test('abortPrefetch cancela o pedido em voo e expiração descarta entrada antiga', () => {
  let now = 10_000;
  const signals = [];
  const api = loadApiModule({
    nowImpl: () => now,
    fetchImpl: (_url, init) => {
      signals.push(init.signal);
      return new Promise(() => {});
    },
  });

  api.prefetchOnce('/catalog/home?part=public');
  api.abortPrefetch('/catalog/home?part=public');
  assert.equal(signals[0].aborted, true, 'abortPrefetch deve cancelar o AbortController');
  assert.equal(api.consumePrefetch('/catalog/home?part=public'), null);

  api.prefetchOnce('/catalog/home?part=public');
  now += 10_001;
  assert.equal(api.consumePrefetch('/catalog/home?part=public'), null, 'pré-busca vencida não pode ser aproveitada');
  assert.equal(signals[1].aborted, true);
});

test('consumePrefetch propaga abort do consumidor (timeout/desmontagem)', () => {
  const signals = [];
  const api = loadApiModule({
    nowImpl: () => 1_000,
    fetchImpl: (_url, init) => {
      signals.push(init.signal);
      return new Promise(() => {});
    },
  });

  api.prefetchOnce('/catalog/home?part=public');
  const consumerController = new AbortController();
  const promise = api.consumePrefetch('/catalog/home?part=public', consumerController.signal);
  assert.ok(promise);
  assert.equal(signals[0].aborted, false);
  consumerController.abort();
  assert.equal(signals[0].aborted, true);
});

test('MaintenanceGate inicia pré-busca da home em paralelo sem montar telas e aborta em manutenção', () => {
  const src = readSrc('components/MaintenanceGate.tsx');
  assert.match(src, /if \(pathname === '\/'\) prefetchOnce\('\/catalog\/home\?part=public'\)/);
  assert.match(src, /state\.state === 'active'\) abortPrefetch\('\/catalog\/home\?part=public'\)/);
  assert.match(src, /catch \{\s*abortPrefetch\('\/catalog\/home\?part=public'\)/);
});

test('Home, AppShell, GameCard e HeroCarousel evitam tempestade de prefetch RSC e adiamento seguro de recursos', () => {
  const pageSrc = readSrc('app/page.tsx');
  assert.match(pageSrc, /streams=\{features\?\.public_streams_enabled === true\}/);
  assert.match(pageSrc, /href="\/jogos" prefetch=\{false\}/);
  assert.match(pageSrc, /href="\/alugue-seu-console" prefetch=\{false\}/);

  const shellSrc = readSrc('components/AppShell.tsx');
  const shellLinks = shellSrc.match(/<Link\b[^>]*>/g) || [];
  assert.ok(shellLinks.length >= 10, 'AppShell deve conter links de navegação');
  for (const tag of shellLinks) {
    assert.match(tag, /prefetch=\{false\}/, `Link em AppShell sem prefetch={false}: ${tag}`);
  }

  const cardSrc = readSrc('components/GameCard.tsx');
  assert.match(cardSrc, /<Link className="btn-card"[^>]*prefetch=\{false\}/);

  const heroSrc = readSrc('components/HeroCarousel.tsx');
  assert.match(heroSrc, /if \(!playing \|\| !nextSlug\) return;/);
  assert.match(heroSrc, /window\.setTimeout\([\s\S]*nextSlug[\s\S]*2500\)/);

  const aiSrc = readSrc('components/AiAssistantGate.tsx');
  assert.match(aiSrc, /dynamic\(\(\) => import\('\.\/AiAssistant'\)/);
  assert.match(aiSrc, /if \(!me\) return null;/);
  assert.match(readSrc('app/layout.tsx'), /<AiAssistantGate \/>/);
});
