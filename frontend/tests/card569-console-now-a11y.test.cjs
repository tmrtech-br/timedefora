const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

function readFrontend(...segments) {
  return fs.readFileSync(path.join(__dirname, '..', ...segments), 'utf8');
}

test('PR 854 residual (MEDIA): area rolavel de ConsoleNow tem foco por teclado, role region e nome acessivel', () => {
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  const css = readFrontend('src', 'components', 'admin', 'ConsoleNow.module.css');

  const scrollDivMatch = tsx.match(/<div[^>]*data-testid="card-scroll"[^>]*>/s);
  assert.ok(scrollDivMatch, 'div data-testid="card-scroll" deve existir');
  const attrs = scrollDivMatch[0];
  assert.match(attrs, /\btabIndex=\{0\}/, 'area rolavel deve ter tabIndex={0}');
  assert.match(attrs, /\brole="region"/, 'area rolavel deve ter role="region"');
  assert.match(attrs, /\baria-label=\{`Detalhes de \$\{card\.name\}`\}/, 'area rolavel deve ter aria-label com o nome do console');

  assert.match(css, /\.body:focus-visible\s*\{[^}]*outline:/, '.body:focus-visible deve ter foco visivel');
});

test('PR 854 residual (BAIXAS seguras): sinal de falha em aberto no topo e esmaecimento no rodape rolavel', () => {
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  const css = readFrontend('src', 'components', 'admin', 'ConsoleNow.module.css');

  assert.match(tsx, /card\.failure\?\.open\s*&&\s*<span[^>]*styles\.openAlert[^>]*>.*Falha em aberto<\/span>/);
  assert.match(css, /\.openAlert\s*\{[^}]*color:\s*var\(--red\)/);
  assert.match(css, /\.openAlert\s*\{[^}]*white-space:\s*nowrap/);

  assert.match(tsx, /<span[^>]*styles\.scrollFade[^>]*aria-hidden="true"/);
  assert.match(css, /\.scrollFade\s*\{[^}]*position:\s*sticky[^}]*pointer-events:\s*none/s);
});

test('Card 569b: filtro Falha em aberto (n) conta e filtra corretamente e combina com busca', async () => {
  const mod = await import('../src/lib/consoleNow.mjs');
  const { CONSOLE_NOW_FILTERS, countConsoleNowFilters, filterConsoleNow, hasOpenFailure } = mod;

  const openFailure = { open: true, code: 'tela_inicial', what: 'Tela inicial', stage: 'Etapa', reason: 'Motivo' };
  const closedFailure = { open: false, code: 'tela_inicial', what: 'Resolvida', stage: 'Etapa', reason: 'Motivo' };
  const demoConsoles = [
    { id: 'c1', code: 'DEMO-01', name: 'Console Laranja', state: 'livre', agent_name: 'PC Sala A', owner_name: 'dona_marina', failure: openFailure },
    { id: 'c2', code: 'DEMO-02', name: 'Console Azul', state: 'sessao', agent_name: 'PC Sala B', owner_name: 'dono_rafael', failure: null },
    { id: 'c3', code: 'DEMO-03', name: 'Console Verde', state: 'livre', agent_name: 'PC Sala C', owner_name: 'dona_beatriz', failure: closedFailure },
    { id: 'c4', code: 'DEMO-04', name: 'Console Roxo', state: 'livre', agent_name: 'PC Escritorio', owner_name: 'proprietaria_longa_01', failure: openFailure },
  ];

  // Botão "Falha em aberto" presente na barra de filtros.
  const openBtn = CONSOLE_NOW_FILTERS.find((item) => item.key === 'falha_aberta');
  assert.ok(openBtn, 'barra de filtros deve incluir Falha em aberto');
  assert.equal(openBtn.label, 'Falha em aberto');

  // Contagem correta nos dados de demo: 2 de 4 com falha em aberto (ignora failure.open === false e failure === null).
  assert.equal(hasOpenFailure(demoConsoles[0]), true);
  assert.equal(hasOpenFailure(demoConsoles[1]), false);
  assert.equal(hasOpenFailure(demoConsoles[2]), false);
  assert.equal(hasOpenFailure(demoConsoles[3]), true);

  const counts = countConsoleNowFilters(demoConsoles);
  assert.equal(counts.todos, 4);
  assert.equal(counts.livre, 3);
  assert.equal(counts.sessao, 1);
  assert.equal(counts.falha_aberta, 2);

  // Filtrar por falha_aberta retorna somente os 2 consoles com falha em aberto.
  const onlyOpen = filterConsoleNow(demoConsoles, 'falha_aberta');
  assert.deepEqual(onlyOpen.map((c) => c.id), ['c1', 'c4']);

  // Combina com busca textual (por nome, código, agente ou proprietário).
  const searchOpen = filterConsoleNow(demoConsoles, 'falha_aberta', 'roxo');
  assert.deepEqual(searchOpen.map((c) => c.id), ['c4']);
  const countsWithSearch = countConsoleNowFilters(demoConsoles, 'roxo');
  assert.equal(countsWithSearch.todos, 1);
  assert.equal(countsWithSearch.falha_aberta, 1);
  assert.equal(countsWithSearch.sessao, 0);

  // Componente renderiza o filtro na barra usando o mesmo estilo dos demais botões.
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  assert.match(tsx, /CONSOLE_NOW_FILTERS/);
  assert.match(tsx, /filterConsoleNow/);
  assert.match(tsx, /countConsoleNowFilters/);
});

test('Card 569b: cartoes tem mesma altura real e area rolavel ocupa toda a altura restante sem faixa vazia', () => {
  const tsx = readFrontend('src', 'components', 'admin', 'ConsoleNow.tsx');
  const css = readFrontend('src', 'components', 'admin', 'ConsoleNow.module.css');

  // Grade com altura uniforme por linha e cartões com mesma altura.
  assert.match(css, /\.grid\s*\{[^}]*grid-auto-rows:\s*440px/s, '.grid deve fixar grid-auto-rows uniforme');
  assert.match(css, /\.card\s*\{[^}]*display:\s*flex[^}]*flex-direction:\s*column[^}]*height:\s*440px/s);

  // Área rolável ocupa todo o espaço restante (flex: 1; min-height: 0; overflow-y: auto).
  const bodyBlock = css.match(/\.body\s*\{[^}]*\}/s)?.[0] ?? '';
  assert.match(bodyBlock, /\bflex:\s*1\s*;/, '.body deve usar flex: 1;');
  assert.match(bodyBlock, /\bmin-height:\s*0\s*;/, '.body deve usar min-height: 0;');
  assert.match(bodyBlock, /\boverflow-y:\s*auto\s*;/, '.body deve usar overflow-y: auto;');

  // Conteúdo interno não encolhe e o esmaecimento não cria faixa vazia nem mascara com var(--panel) opaco.
  assert.match(tsx, /className=\{styles\.bodyContent\}/, 'Details deve ficar dentro de .bodyContent para evitar gap extra no rodapé');
  assert.match(css, /\.bodyContent\s*\{[^}]*flex:\s*1\s+0\s+auto/s, '.bodyContent não pode encolher');
  const fadeBlock = css.match(/\.scrollFade\s*\{[^}]*\}/s)?.[0] ?? '';
  assert.match(fadeBlock, /margin-top:\s*-\d+px/, '.scrollFade deve compensar a própria altura com margin-top negativo');
  assert.doesNotMatch(fadeBlock, /var\(--panel\)/, '.scrollFade não pode mascarar o fim do cartão com var(--panel) opaco');

  // Cabeçalho mantém linha de metadados em largura total com flex para que pílulas largas
  // não quebrem o topo, truncando apenas código·plataforma (com title) e preservando Falha em aberto intacto.
  assert.match(tsx, /className=\{styles\.headTop\}/);
  assert.match(tsx, /className=\{styles\.headMeta\}/);
  assert.match(tsx, /className=\{styles\.headCode\}\s+title=\{/);
  const headMetaBlock = css.match(/\.headMeta\s*\{[^}]*\}/s)?.[0] ?? '';
  assert.match(headMetaBlock, /display:\s*flex/);
  assert.match(headMetaBlock, /gap:/);
  assert.doesNotMatch(headMetaBlock, /text-overflow:\s*ellipsis/);
  const headCodeBlock = css.match(/\.headCode\s*\{[^}]*\}/s)?.[0] ?? '';
  assert.match(headCodeBlock, /min-width:\s*0/);
  assert.match(headCodeBlock, /overflow:\s*hidden/);
  assert.match(headCodeBlock, /text-overflow:\s*ellipsis/);
  assert.match(headCodeBlock, /white-space:\s*nowrap/);
  const openAlertBlock = css.match(/\.openAlert\s*\{[^}]*\}/s)?.[0] ?? '';
  assert.match(openAlertBlock, /flex:\s*none/);
});
