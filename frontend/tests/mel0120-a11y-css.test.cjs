const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const vm = require('node:vm');

function readRepoFile(...segments) {
  return fs.readFileSync(path.join(__dirname, '..', '..', ...segments), 'utf8');
}

function loadTs(relFromFrontend, mocks = {}) {
  const source = fs.readFileSync(path.join(__dirname, '..', relFromFrontend), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const context = {
    exports: mod.exports,
    module: mod,
    require: (id) => (id in mocks ? mocks[id] : {}),
    React: { createElement: () => null },
  };
  vm.runInNewContext(outputText, context);
  return mod.exports;
}

test('MELH-20: platformLabel reutiliza PLATFORM_SHORT cobrindo XBOX_ONE e fallback', () => {
  const format = loadTs('src/lib/format.ts');
  const { platformLabel } = loadTs('src/components/GameCard.tsx', {
    '@/lib/format': format,
  });

  assert.equal(
    platformLabel({ platforms: [{ code: 'PS5' }, { code: 'XBOX_ONE' }, { code: 'SWITCH' }] }),
    'PS5 · Xbox One · Nintendo Switch',
  );
  assert.equal(
    platformLabel({ platforms: [{ code: 'XBOX_SERIES' }, { code: 'PS4' }, { code: 'CUSTOM' }] }),
    'Xbox Series · PS4 · CUSTOM',
  );
  assert.equal(platformLabel({ platforms: [] }), '—');
});

test('MELH-12 e MELH-19: TouchGamepad usa icones/rotulos de som e ARIA de grupo nos analogicos', () => {
  const src = readRepoFile('frontend', 'src', 'components', 'TouchGamepad.tsx');

  assert.match(src, /import\s*\{[^}]*\bVolume2\b[^}]*\bVolumeX\b[^}]*\}\s*from\s*'lucide-react'/);
  assert.doesNotMatch(src, /\bMicOff\b|\bMic\b/);
  assert.match(src, /aria-label=\{muted \? 'Ativar som' : 'Silenciar som'\}/);
  assert.doesNotMatch(src, /microfone/i);
  assert.match(src, /<VolumeX\b/);
  assert.match(src, /<Volume2\b/);

  assert.match(src, /role="group"\s+aria-roledescription="analógico virtual"/);
  assert.doesNotMatch(src, /role="slider"/);
  assert.doesNotMatch(src, /aria-valuenow/);
});

test('MELH-17 e MELH-18: globals.css preserva focus-visible em .share-ico e ajusta --dim', () => {
  const css = readRepoFile('frontend', 'src', 'app', 'globals.css');

  assert.match(css, /--dim:\s*#a8a6b9;/);
  const shareFocusRule = css.match(/\.share-ico:hover,\s*\.share-ico:focus-visible\s*\{[^}]*\}/);
  assert.ok(shareFocusRule, 'regra .share-ico:hover, .share-ico:focus-visible deve existir');
  assert.doesNotMatch(shareFocusRule[0], /outline\s*:\s*none/i);
});

test('MELH-18 e MELH-21: painel do agente ajusta --dim e remove bloco CSS duplicado do menu lateral', () => {
  const html = readRepoFile('agent', 'painel', 'static', 'index.html');
  const styleMatch = html.match(/<style>([\s\S]*?)<\/style>/);
  assert.ok(styleMatch, 'bloco <style> deve existir no painel do agente');
  const style = styleMatch[1];

  assert.match(style, /--dim:\s*#a8a6b9;/);
  assert.equal((style.match(/^\.shell\s*\{/gm) || []).length, 1);
  assert.equal((style.match(/^\.side\s*\{/gm) || []).length, 1);
  assert.equal((style.match(/^\.nav-item\s*\{/gm) || []).length, 1);
});

test('MELH-22: design.css consolida breakpoints de .games-grid sem seletores conflitantes', () => {
  const css = readRepoFile('frontend', 'src', 'app', 'design.css');

  assert.doesNotMatch(css, /\.content\s*>\s*\.games-grid/);
  assert.match(css, /\.games-grid\s*\{[^}]*grid-template-columns:\s*repeat\(6,\s*minmax\(0,\s*1fr\)\);/);
  assert.match(css, /@media\s*\(max-width:\s*1280px\)\s*\{\s*\.games-grid\s*\{\s*grid-template-columns:\s*repeat\(3,\s*minmax\(0,\s*1fr\)\);\s*\}\s*\}/);
  assert.match(css, /@media\s*\(max-width:\s*760px\)\s*\{\s*\.games-grid\s*\{\s*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\);\s*gap:\s*10px;\s*\}\s*\}/);
});
