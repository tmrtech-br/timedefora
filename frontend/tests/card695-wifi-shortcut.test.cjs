// Card 695: atalho para ligar/desligar o indicador de rede (Wi-Fi) com padrão desligado e persistência.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(relPath, globals = {}, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', relPath), 'utf8');
  const context = {
    exports: {},
    require: (name) => {
      if (name in imports) return imports[name];
      throw new Error(`Unexpected import ${name}`);
    },
    ...globals,
  };
  vm.runInNewContext(
    ts.transpileModule(source, {
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        jsx: ts.JsxEmit.ReactJSX,
        target: ts.ScriptTarget.ES2020,
      },
    }).outputText,
    context,
  );
  return context.exports;
}

const qualityLib = loadTs('lib/connectionQuality.ts');

test('card 695: padrão da preferência é desligado na primeira abertura e com storage indisponível', () => {
  const data = new Map();
  const store = () => ({ getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, v) });
  const broken = () => { throw new Error('SecurityError'); };

  assert.equal(qualityLib.QUALITY_STORAGE_KEY, 'tdf.connection_quality');
  assert.equal(qualityLib.readQualityPreference(store), false);

  qualityLib.writeQualityPreference(store, true);
  assert.equal(data.get('tdf.connection_quality'), '1');
  assert.equal(qualityLib.readQualityPreference(store), true);

  qualityLib.writeQualityPreference(store, false);
  assert.equal(data.get('tdf.connection_quality'), '0');
  assert.equal(qualityLib.readQualityPreference(store), false);

  // Qualquer valor inesperado também cai no padrão seguro desligado.
  data.set('tdf.connection_quality', 'invalido');
  assert.equal(qualityLib.readQualityPreference(store), false);

  assert.equal(qualityLib.readQualityPreference(broken), false);
  assert.doesNotThrow(() => qualityLib.writeQualityPreference(broken, true));
});

test('card 695: useQualityPreference inicia desligado (SSR-safe), hidrata do storage e sincroniza', () => {
  const storageMap = new Map();
  const listeners = new Map();
  const win = {
    localStorage: {
      getItem: (k) => storageMap.get(k) ?? null,
      setItem: (k, v) => storageMap.set(k, v),
    },
    addEventListener: (type, fn) => listeners.set(type, fn),
    removeEventListener: (type, fn) => {
      if (listeners.get(type) === fn) listeners.delete(type);
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
  };

  let stateValue;
  const setCalls = [];
  const effects = [];
  const react = {
    useState: (initial) => {
      stateValue = initial;
      return [stateValue, (v) => { stateValue = typeof v === 'function' ? v(stateValue) : v; setCalls.push(stateValue); }];
    },
    useEffect: (fn) => effects.push(fn),
    useCallback: (fn) => fn,
  };
  const jsx = (type, props) => ({ type, props });

  const mod = loadTs('components/ConnectionQuality.tsx', { window: win, document: { hidden: false } }, {
    react,
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Wifi: 'Wifi', WifiLow: 'WifiLow', WifiZero: 'WifiZero' },
    '@/lib/connectionQuality': qualityLib,
  });

  // 1. Primeira abertura sem valor salvo: inicia false (SSR/hidratação consistente).
  const [initial, change] = mod.useQualityPreference();
  assert.equal(initial, false);
  const cleanup = effects.pop()();
  assert.equal(stateValue, false);

  // 2. Usuário liga: atualiza estado e persiste '1'.
  change(true);
  assert.equal(stateValue, true);
  assert.equal(storageMap.get('tdf.connection_quality'), '1');

  // 3. Evento storage de outra aba desligando sincroniza para false.
  storageMap.set('tdf.connection_quality', '0');
  listeners.get('storage')({ key: 'tdf.connection_quality' });
  assert.equal(stateValue, false);
  cleanup();

  // 4. Recarregamento com '1' salvo: SSR inicia false e efeito restaura true.
  storageMap.set('tdf.connection_quality', '1');
  const [beforeHydration] = mod.useQualityPreference();
  assert.equal(beforeHydration, false);
  const cleanup2 = effects.pop()();
  assert.equal(stateValue, true);
  cleanup2();
});

test('card 695: ConnectionQuality fica oculto quando visible=false e aparece ao ligar sem perder aquecimento', () => {
  const states = [qualityLib.INITIAL_QUALITY, false];
  let idx = 0;
  const effects = [];
  const react = {
    useState: (initial) => {
      const i = idx++;
      if (states[i] === undefined) states[i] = initial;
      return [states[i], (v) => { states[i] = typeof v === 'function' ? v(states[i]) : v; }];
    },
    useEffect: (fn) => effects.push(fn),
    useCallback: (fn) => fn,
  };
  const jsx = (type, props) => ({ type, props });
  const mod = loadTs('components/ConnectionQuality.tsx', {
    window: { setTimeout: () => 1, clearTimeout: () => {} },
    document: { hidden: false },
  }, {
    react,
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'lucide-react': { Wifi: 'Wifi', WifiLow: 'WifiLow', WifiZero: 'WifiZero' },
    '@/lib/connectionQuality': qualityLib,
  });

  const sample = { rtt_ms: 25, jitter_ms: 4, fps: 60, bitrate_kbps: 10000, packet_loss_pct: 0 };
  // Aquece 6 amostras com visible=false: não renderiza selo sobre o vídeo.
  for (let i = 0; i < 6; i += 1) {
    idx = 0;
    effects.length = 0;
    const out = mod.default({ stats: sample, visible: false });
    assert.equal(out, null);
    for (const ef of effects) ef();
  }
  assert.equal(states[0].level, 'good');

  // Ainda oculto com visible=false mesmo aquecido.
  idx = 0;
  assert.equal(mod.default({ stats: sample, visible: false }), null);

  // Ao ligar visible=true, exibe imediatamente o indicador sem novo aquecimento.
  idx = 0;
  const shown = mod.default({ stats: sample, visible: true });
  assert.ok(shown && shown.props.className.includes('conn-quality--good'));
  assert.equal(shown.props.role, 'status');
});

test('card 695: tela da sessão e mapa de atalhos expõem botão acessível e atalho Alt+F10', () => {
  const keymapSrc = fs.readFileSync(path.join(__dirname, '../src/lib/keymap.ts'), 'utf8');
  assert.match(keymapSrc, /SESSION_SHORTCUTS\s*=\s*\{[^}]*quality:\s*'F10'/);

  const playerSrc = fs.readFileSync(path.join(__dirname, '../src/app/jogar/[sessionId]/page.tsx'), 'utf8');
  assert.match(playerSrc, /aria-pressed=\{qualityOn\}/);
  assert.match(playerSrc, /aria-keyshortcuts=\{`Alt\+\$\{SESSION_SHORTCUTS\.quality\}`\}/);
  assert.match(playerSrc, /Ocultar indicador de rede \(Wi-Fi\)/);
  assert.match(playerSrc, /Mostrar indicador de rede \(Wi-Fi\)/);
  assert.match(playerSrc, /SESSION_SHORTCUTS\.quality\)\s*toggleQuality\(\)/);
  assert.match(playerSrc, /badge=\{<ConnectionQuality stats=\{vstats\} visible=\{qualityOn\} \/>\}/);

  const kbSrc = fs.readFileSync(path.join(__dirname, '../src/components/KeyBindings.tsx'), 'utf8');
  assert.match(kbSrc, /SESSION_SHORTCUTS\.quality/);
});
