// Card 506, P3: o Cancelar do aviso de demora só existe em consulta; nunca em escrita.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const src = path.join(__dirname, '..', 'src');
const files = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
  e.isDirectory() ? files(path.join(dir, e.name)) : e.name.endsWith('.tsx') ? [path.join(dir, e.name)] : []);

// Lê o JSX pela árvore do TypeScript: a tag pode ocupar várias linhas e títulos se repetem entre avisos.
function cancellable(code, file) {
  const source = ts.createSourceFile(file, code, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found = [];
  const visit = (node) => {
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) && node.tagName.getText(source) === 'BusyOverlay') {
      const attrs = {};
      for (const attr of node.attributes.properties) {
        // Um `{...props}` poderia trazer o Cancelar escondido.
        assert.ok(ts.isJsxAttribute(attr), `${file}: BusyOverlay com propriedades espalhadas`);
        attrs[attr.name.getText(source)] = attr.initializer ? attr.initializer.getText(source) : 'true';
      }
      if ('backOnCancel' in attrs || 'onCancel' in attrs) found.push(`${file} | nível ${attrs.level} | ${attrs.message}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

const ALLOWED = [
  'app/jogar/[sessionId]/page.tsx | nível {2} | "Carregando a sessão…"',
  'app/jogos/[slug]/page.tsx | nível {2} | "Carregando disponibilidade e fila…"',
  'app/minhas-filas/page.tsx | nível {2} | "Carregando suas filas…"',
  'app/sessoes/[id]/page.tsx | nível {2} | "Carregando os dados da reserva…"',
  'app/sessoes/historico/page.tsx | nível {2} | "Buscando suas sessões…"',
  'app/sessoes/page.tsx | nível {2} | "Buscando suas reservas…"',
];

const scan = () => files(src).filter((f) => !f.endsWith('Busy.tsx')).flatMap((f) =>
  cancellable(fs.readFileSync(f, 'utf8'), path.relative(src, f).replace(/\\/g, '/'))).sort();

test('só as seis consultas oferecem Cancelar', () => {
  assert.deepEqual(scan(), ALLOWED);
});

test('a leitura enxerga o Cancelar em tag de várias linhas e não confunde avisos de mesmo título', () => {
  const payment = `const a = <BusyOverlay level={3} active={paying !== null} title="Iniciando o pagamento"
    backOnCancel
    message={paying === 'card' ? 'Abrindo…' : 'Gerando…'} />;`;
  assert.equal(cancellable(payment, 'x.tsx').length, 1);
  const write = `const a = <BusyOverlay active={cancelling} level={2}
    title="Sua reserva" message="Enviando o pedido de cancelamento…" onCancel={stop} />;`;
  const [entry] = cancellable(write, 'app/sessoes/[id]/page.tsx');
  assert.ok(!ALLOWED.includes(entry), entry);
  assert.throws(() => cancellable('const a = <BusyOverlay {...props} />;', 'x.tsx'), /espalhadas/);
});

test('o botão não recebe Cancelar e mantém o rótulo ao avisar a demora', () => {
  const busy = fs.readFileSync(path.join(src, 'components', 'busy', 'Busy.tsx'), 'utf8');
  const button = busy.slice(busy.indexOf('export function BusyButton'), busy.indexOf('type OverlayProps'));
  assert.doesNotMatch(button, /onCancel|backOnCancel|>\s*Cancelar\s*</);
  assert.match(button, />\{busyLabel\}</);
});
