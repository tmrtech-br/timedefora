const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadTs(relFromSrc, mocks = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', relFromSrc), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const context = {
    exports: mod.exports,
    module: mod,
    require: (name) => (name in mocks ? mocks[name] : require(name)),
  };
  vm.runInNewContext(outputText, context);
  return mod.exports;
}

const guides = loadTs('lib/linkVideoGuides.ts');
const readSrc = (rel) => fs.readFileSync(path.join(__dirname, '../src', rel), 'utf8');

test('Card 465: caminhos dos dois vídeos MP4 limpos e metadados iniciais', () => {
  assert.equal(guides.LINK_VIDEO_DIR, 'frontend/public/assets/videos');
  assert.equal(guides.LINK_VIDEO_GUIDES.sony.src, '/assets/videos/vinculo-sony.mp4?v=3');
  assert.equal(guides.LINK_VIDEO_GUIDES.sony.durationSeconds, 35);
  assert.equal(guides.LINK_VIDEO_GUIDES.sony.durationLabel, '35 segundos');
  assert.equal(guides.LINK_VIDEO_GUIDES.sony.title, 'Ver como fazer');

  assert.equal(guides.LINK_VIDEO_GUIDES.app.src, '/assets/videos/vinculo-app.mp4?v=4');
  assert.equal(guides.LINK_VIDEO_GUIDES.app.fileName, 'vinculo-app.mp4');
  assert.equal(guides.LINK_VIDEO_GUIDES.app.durationSeconds, 44);
  assert.equal(guides.LINK_VIDEO_GUIDES.app.durationLabel, '44 segundos');
  assert.equal(guides.LINK_VIDEO_GUIDES.app.title, 'Ver como fazer');

  // Os dois MP4 limpos aprovados pelo dono estão presentes, possuem cabeçalho ISO BMFF (ftyp) e faststart (moov antes de mdat).
  for (const key of ['sony', 'app']) {
    const filePath = path.join(__dirname, '..', 'public', guides.LINK_VIDEO_GUIDES[key].src.split('?')[0].replace(/^\//, ''));
    assert.equal(fs.existsSync(filePath), true, `arquivo ${filePath} deve existir`);
    const head = fs.readFileSync(filePath).subarray(0, 65536);
    assert.equal(head.subarray(4, 8).toString('ascii'), 'ftyp', `${filePath} deve ser um MP4 válido`);
    const moov = head.indexOf('moov');
    const mdat = head.indexOf('mdat');
    assert.ok(moov > 0 && mdat > 0 && moov < mdat, `${filePath} deve estar otimizado com faststart (moov antes de mdat)`);
    // Os vídeos têm som: o índice (moov) declara uma faixa de áudio ('soun') em AAC ('mp4a').
    const index = fs.readFileSync(filePath);
    assert.ok(index.includes('soun') && index.includes('mp4a'), `${filePath} deve ter faixa de áudio AAC`);
    assert.ok(index.length < 3 * 1024 * 1024, `${filePath} deve pesar menos de 3 MB`);
  }
});

test('Card 465: formatVideoDuration formata segundos e minutos corretamente', () => {
  assert.equal(guides.formatVideoDuration(0), '');
  assert.equal(guides.formatVideoDuration(-3), '');
  assert.equal(guides.formatVideoDuration(Number.NaN), '');
  assert.equal(guides.formatVideoDuration(1), '1 segundo');
  assert.equal(guides.formatVideoDuration(15), '15 segundos');
  assert.equal(guides.formatVideoDuration(42.4), '42 segundos');
  assert.equal(guides.formatVideoDuration(60), '1 min');
  assert.equal(guides.formatVideoDuration(75), '1 min 15 s');
});

test('Card 465: verificação HEAD só libera vídeo real MP4 e oculta ausente/HTML/vazio/erro', async () => {
  const mkHeaders = (map) => ({
    get: (name) => map[name.toLowerCase()] ?? null,
  });

  assert.equal(
    guides.isVideoHeadResponseAvailable({ ok: true, headers: mkHeaders({ 'content-type': 'video/mp4', 'content-length': '1234' }) }),
    true,
  );
  assert.equal(
    guides.isVideoHeadResponseAvailable({ ok: true, headers: mkHeaders({ 'content-type': 'video/mp4; codecs="avc1"' }) }),
    true,
  );
  assert.equal(
    guides.isVideoHeadResponseAvailable({ ok: false, headers: mkHeaders({ 'content-type': 'video/mp4' }) }),
    false,
  );
  assert.equal(
    guides.isVideoHeadResponseAvailable({ ok: true, headers: mkHeaders({ 'content-type': 'text/html; charset=utf-8' }) }),
    false,
  );
  assert.equal(
    guides.isVideoHeadResponseAvailable({ ok: true, headers: mkHeaders({ 'content-type': 'video/mp4', 'content-length': '0' }) }),
    false,
  );

  const methods = [];
  const okFetch = async (_url, opts) => {
    methods.push(opts.method);
    return { ok: true, headers: mkHeaders({ 'content-type': 'video/mp4', 'content-length': '900' }) };
  };
  assert.equal(await guides.checkLinkVideoAvailable('/assets/videos/vinculo-sony.mp4', okFetch), true);
  assert.deepEqual(methods, ['HEAD']);

  const failFetch = async () => { throw new Error('offline'); };
  assert.equal(await guides.checkLinkVideoAvailable('/assets/videos/vinculo-sony.mp4', failFetch), false);
});

test('Card 465: cache de disponibilidade reutiliza HEAD e não envenena após erro de rede', async () => {
  guides.clearLinkVideoAvailabilityCache();
  let calls = 0;
  const flakyFetch = async () => {
    calls += 1;
    if (calls === 1) throw new Error('transient');
    return {
      ok: true,
      headers: { get: (k) => (k.toLowerCase() === 'content-type' ? 'video/mp4' : '1024') },
    };
  };

  assert.equal(await guides.getCachedLinkVideoAvailable('/assets/videos/teste.mp4', flakyFetch), false);
  assert.equal(await guides.getCachedLinkVideoAvailable('/assets/videos/teste.mp4', flakyFetch), true);
  assert.equal(await guides.getCachedLinkVideoAvailable('/assets/videos/teste.mp4', flakyFetch), true);
  assert.equal(calls, 2);
  guides.clearLinkVideoAvailabilityCache();
});

test('Card 465: LinkVideoGuide começa oculto enquanto disponibilidade não é confirmada', () => {
  const Icon = () => null;
  const LinkVideoGuide = loadTs('components/LinkVideoGuide.tsx', {
    'lucide-react': { ChevronDown: Icon, ChevronUp: Icon, Maximize2: Icon, Play: Icon, X: Icon },
    '@/lib/linkVideoGuides': guides,
    './LinkVideoGuide.module.css': { default: {} },
  }).default;

  assert.equal(renderToStaticMarkup(React.createElement(LinkVideoGuide, { guideKey: 'sony' })), '');
  assert.equal(renderToStaticMarkup(React.createElement(LinkVideoGuide, { guideKey: 'app' })), '');
});

test('Card 465: integração nas abas Conta Sony e PlayStation App e no passo 3, sem alterar Consultar PS5', () => {
  const psnWizard = readSrc('components/PsnLinkWizard.tsx');
  const appWizard = readSrc('components/PsAppLinkWizard.tsx');
  const videoGuide = readSrc('components/LinkVideoGuide.tsx');

  const sonyBlock = psnWizard.slice(psnWizard.indexOf("{view === 'sony'"), psnWizard.indexOf("{view === 'app'"));
  const appBlock = psnWizard.slice(psnWizard.indexOf("{view === 'app'"), psnWizard.indexOf("{view === 'query'"));
  const queryBlock = psnWizard.slice(psnWizard.indexOf("{view === 'query'"));

  assert.match(sonyBlock, /<LinkVideoGuide\b[^>]*guideKey="sony"/);
  assert.match(appBlock, /<LinkVideoGuide\b[^>]*guideKey="app"/);
  assert.doesNotMatch(queryBlock, /LinkVideoGuide/);

  const codigoBlock = appWizard.slice(appWizard.indexOf("{step === 'codigo'"), appWizard.indexOf("{step === 'senha'"));
  const otherAppBlocks = appWizard.replace(codigoBlock, '');
  assert.match(codigoBlock, /<LinkVideoGuide\b[^>]*guideKey="app"/);
  assert.doesNotMatch(otherAppBlocks, /<LinkVideoGuide\b/);

  // Contrato do player: <video> MP4, controles, playsInline, sem autoplay, carrega só ao abrir.
  const videoTags = videoGuide.match(/<video\s+ref=[\s\S]*?\/>/g) || [];
  assert.equal(videoTags.length, 2, 'esperados dois elementos <video> (inline e ampliado)');
  for (const tag of videoTags) {
    assert.match(tag, /\bcontrols\b/);
    assert.match(tag, /\bplaysInline\b/);
    assert.doesNotMatch(tag, /\bautoPlay\b/i);
    assert.doesNotMatch(tag, /\bmuted\b/i);
  }
  assert.match(videoGuide, /\{open && \(/);
  assert.match(videoGuide, /aria-expanded=\{open\}/);
  assert.match(videoGuide, /aria-controls=\{panelId\}/);
  assert.match(videoGuide, /<dialog\b[\s\S]*?aria-modal="true"/);

  // Nenhum nome ou caminho dos GIFs sensíveis pode existir no código.
  for (const src of [psnWizard, appWizard, videoGuide, readSrc('lib/linkVideoGuides.ts')]) {
    assert.doesNotMatch(src, /Vinculosony|vincularapp|locaplay[\\/]GIF/i);
  }
});
