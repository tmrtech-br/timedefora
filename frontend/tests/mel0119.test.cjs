const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const FRONTEND = path.resolve(__dirname, '..');
const read = (rel) => fs.readFileSync(path.join(FRONTEND, rel), 'utf8');

function assertTsxParses(rel) {
  const source = read(rel);
  const result = ts.transpileModule(source, {
    fileName: path.join(FRONTEND, rel),
    reportDiagnostics: true,
    compilerOptions: {
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  });
  const errors = (result.diagnostics || []).filter(
    (d) => d.category === ts.DiagnosticCategory.Error,
  );
  assert.equal(errors.length, 0, `${rel} apresentou erro de sintaxe TS/TSX`);
  return source;
}

test('MELH-10 e MELH-11: /favoritos trata erro, libera botao apos falha e usa grade responsiva', () => {
  const src = assertTsxParses('src/app/favoritos/page.tsx');
  assert.match(src, /<ErrorBox\s+error=\{error\}\s+onRetry=\{reload\}/);
  assert.match(src, /!error\s*&&\s*<div[^>]*>\s*<Skeleton/);
  assert.match(src, /try\s*\{[\s\S]*?del\(`\/me\/favorites\/\$\{id\}`\)[\s\S]*?\}\s*catch[\s\S]*?toast\('error'/);
  assert.match(src, /finally\s*\{[\s\S]*?setBusyIds/);
  assert.match(src, /className="games-grid"/);
  assert.doesNotMatch(src, /favorites-row/);
  assert.doesNotMatch(src, /slice\(row \* 6/);
});

test('MELH-10: /jogos/[slug] trata erro ao favoritar com toast e libera botao no finally', () => {
  const src = assertTsxParses('src/app/jogos/[slug]/page.tsx');
  assert.match(src, /import\s*\{\s*toast\s*\}\s*from\s*'@\/components\/Toaster'/);
  assert.match(src, /try\s*\{[\s\S]*?\/me\/favorites\/\$\{g\.id\}[\s\S]*?\}\s*catch[\s\S]*?toast\('error'/);
  assert.match(src, /finally\s*\{[\s\S]*?setFavBusy\(false\)/);
  assert.match(src, /disabled=\{favBusy\}\s+onClick=\{toggleFav\}/);
});

test('MELH-13 e MELH-16: /configuracoes mostra carregando/erro e desabilita Confirmar com codigo incompleto', () => {
  const src = assertTsxParses('src/app/configuracoes/page.tsx');
  assert.match(src, /<BlockError\s+what="as notificações"\s+error=\{prefs\.error\}\s+onRetry=\{prefs\.reload\}/);
  assert.match(src, /!prefs\.error\s*&&\s*<div[^>]*>\s*<Skeleton/);
  assert.match(src, /<BlockError\s+what="os seus pedidos de privacidade"\s+error=\{drs\.error\}\s+onRetry=\{drs\.reload\}/);
  assert.match(src, /<BusyButton[^>]*disabled=\{code\.length !== 6\}[^>]*onClick=\{\(\) => void confirmMfa\(\)\}>Confirmar<\/BusyButton>/);
});

test('MELH-13, MELH-14 e MELH-15: /perfil trata stats/links, padroniza URL em Field e usa maxLength=120', () => {
  const src = assertTsxParses('src/app/perfil/page.tsx');
  assert.match(src, /<BlockError\s+what="as estatísticas"\s+error=\{stats\.error\}\s+onRetry=\{stats\.reload\}/);
  assert.match(src, /!stats\.error\s*&&\s*<div[^>]*>\s*<Skeleton/);
  assert.match(src, /<BlockError\s+what="as contas vinculadas"\s+error=\{links\.error\}\s+onRetry=\{links\.reload\}/);
  assert.match(src, /!links\.data\s*&&\s*!links\.error\s*&&\s*<div[^>]*>\s*<Skeleton/);
  assert.match(src, /<Field\s+label="URL do perfil público"[^>]*>/);
  assert.doesNotMatch(src, /<input\s+className="btn"/);
  assert.match(src, /disabled=\{!profile\.public_url\.trim\(\)\}/);
  assert.match(src, /label="Nome completo \(privado\)"[^>]*><input\s+maxLength=\{120\}/);

  const css = read('src/app/perfil/profile.module.css');
  assert.match(css, /@media\s*\(max-width:\s*600px\)[\s\S]*?\.linkForm\s*\{\s*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
});

test('MELH-15: /cadastrar usa maxLength=120 no campo Nome completo', () => {
  const src = assertTsxParses('src/app/cadastrar/page.tsx');
  assert.match(src, /label="Nome completo"[^>]*><input\s+maxLength=\{120\}/);
});
