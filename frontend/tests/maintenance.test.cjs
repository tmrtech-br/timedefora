const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function load(file, imports = {}, globals = {}) {
  const context = { exports: {}, require: name => {
    if (name in imports) return imports[name];
    throw Error(`Import inesperado: ${name}`);
  }, ...globals };
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}
const rules = load('lib/maintenanceGame.ts');
const { HERO, SIZES, WORLD, newGame, jump, step, collides, score } = rules;
const jsx = (type, props) => ({ type, props });
const runtime = { jsx, jsxs: jsx };

test('cada obstáculo de chão permite um salto em toda a faixa de velocidades', () => {
  for (let speed = 4.2; speed <= 9.001; speed += .1) {
    for (const kind of ['tapes', 'tv', 'bin']) {
      let possible = false;
      for (let delay = 0; delay < 130 && !possible; delay++) {
        const game = { ...newGame(), speed, nextGap: Infinity, obstacles: [{ x: WORLD.width, kind }] };
        for (let frame = 0; frame < 180; frame++) {
          if (frame === delay) jump(game);
          step(game);
          if (game.over) break;
          if (game.obstacles[0]?.x + SIZES[kind].width < HERO.x) { possible = true; break; }
        }
      }
      assert(possible, `${kind} a ${speed.toFixed(1)}`);
    }
  }
});

test('disco passa sobre quem fica no chão e colide com quem pula', () => {
  assert.equal(collides(0, { x: HERO.x, kind: 'disc' }), false);
  assert.equal(collides(-30, { x: HERO.x, kind: 'disc' }), true);
  for (const speed of [4.2, 6, 9]) {
    const game = { ...newGame(), speed, nextGap: Infinity, obstacles: [{ x: WORLD.width, kind: 'disc' }] };
    for (let i = 0; i < 180; i++) step(game);
    assert.equal(game.over, false);
  }
});

test('intervalo mínimo permite pousar entre dois obstáculos, inclusive disco seguido de TV', () => {
  for (const speed of [4.2, 6, 9]) for (const first of Object.keys(SIZES)) for (const second of Object.keys(SIZES)) {
    let possible = false;
    // Política simples: disco no chão; saltar quando o próximo obstáculo chega à distância escolhida.
    for (let trigger = 40; trigger <= 160 && !possible; trigger++) {
      const game = { ...newGame(), speed, nextGap: Infinity, obstacles: [
        { x: WORLD.width, kind: first }, { x: WORLD.width + speed * 48 + 60, kind: second },
      ] };
      for (let frame = 0; frame < 320 && !game.over; frame++) {
        const target = game.obstacles.find(o => o.x + SIZES[o.kind].width > HERO.x + 4);
        if (target && target.kind !== 'disc' && target.x - HERO.x < trigger && game.y === 0) jump(game);
        step(game);
      }
      possible = !game.over && game.obstacles.length === 0;
    }
    assert(possible, `${first}/${second} a ${speed}`);
  }
});

test('não há salto duplo; derrota congela estado e pontuação; velocidade tem teto', () => {
  const game = newGame();
  jump(game); step(game);
  const velocity = game.velocity;
  jump(game); assert.equal(game.velocity, velocity);
  game.obstacles = [{ kind: 'tv', x: HERO.x }]; game.y = 0;
  step(game); assert.equal(game.over, true);
  const frozen = JSON.stringify(game), points = score(game);
  jump(game); step(game);
  assert.equal(JSON.stringify(game), frozen); assert.equal(score(game), points);
  const fast = { ...newGame(), speed: 9, nextGap: Infinity };
  for (let i = 0; i < 10000; i++) step(fast);
  assert.equal(fast.speed, 9);
});

function gate({ status, unavailable = false, me = null, pathname = '/' } = {}) {
  const states = [status, unavailable, false];
  return load('components/MaintenanceGate.tsx', {
    react: { useState: () => [states.shift(), () => {}], useEffect() {} },
    'react/jsx-runtime': runtime, 'next/link': 'link', 'next/dynamic': () => 'game',
    'next/navigation': { usePathname: () => pathname }, '@/lib/api': {}, '@/lib/polling': {},
    '@/lib/auth': { useAuth: () => ({ me, refresh() {} }) },
    './LogoIcon': 'logo', './HomeLoading': 'home-loading', './busy/Busy': { BusyOverlay: 'busy' }, './TestModeNotice': { TestModeSpace: 'test-mode' }, './ui': { Alert: 'alert' }, './MaintenanceGate.module.css': {},
  }).default({ children: 'TELA DO SISTEMA' });
}
function contains(node, value) {
  if (node === value) return true;
  return !!node && typeof node === 'object' && [node.props?.children].flat(Infinity).some(child => contains(child, value));
}
test('gate não monta as telas enquanto a primeira consulta está pendente', () => {
  assert.equal(contains(gate(), 'TELA DO SISTEMA'), false);
});
test('somente /entrar e /mfa são exceções públicas, e apenas acesso autorizado libera outras rotas', () => {
  for (const pathname of ['/entrar', '/mfa']) assert(contains(gate({ pathname, status: { state: 'active' } }), 'TELA DO SISTEMA'));
  for (const pathname of ['/', '/jogos', '/cadastrar', '/recuperar-senha', '/redefinir-senha', '/verificar-email', '/configuracoes', '/admin', '/entrar/extra', '/mfa/extra']) {
    for (const me of [null, { roles: ['client'] }, { roles: ['superadmin'], maintenance_access: false }])
      assert.equal(contains(gate({ pathname, me, status: { state: 'active' } }), 'TELA DO SISTEMA'), false, pathname);
    assert(contains(gate({ pathname, me: { maintenance_access: true }, status: { state: 'active' } }), 'TELA DO SISTEMA'));
  }
  for (const state of ['off', 'scheduled']) assert(contains(gate({ status: { state } }), 'TELA DO SISTEMA'));
});
test('indisponibilidade inicial bloqueia público mas preserva acesso já autorizado do superadmin', () => {
  assert.equal(contains(gate({ unavailable: true }), 'TELA DO SISTEMA'), false);
  assert(contains(gate({ unavailable: true, me: { maintenance_access: true } }), 'TELA DO SISTEMA'));
});

test('ativação sem pointer/teclado (leitor de tela) inicia o jogo', () => {
  const phases = [], effects = [];
  const component = load('components/MaintenanceGame.tsx', {
    react: { useRef: current => ({ current }), useCallback: fn => fn,
      useState: value => [value, next => phases.push(next)], useEffect: fn => effects.push(fn) },
    'react/jsx-runtime': runtime, '@/lib/maintenanceGame': rules, './MaintenanceGame.module.css': {},
  }, { document: { hidden: false } }).default();
  const button = component.props.children.find(child => child.type === 'button');
  button.props.onClick({ detail: 0, preventDefault() {} });
  assert(phases.includes('running'));
});
