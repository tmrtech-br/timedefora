// Card 506, P3: o Cancelar do aviso de demora só existe em consulta; nunca em escrita.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const src = path.join(__dirname, '..', 'src');
const files = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
  e.isDirectory() ? files(path.join(dir, e.name)) : e.name.endsWith('.tsx') ? [path.join(dir, e.name)] : []);

test('só as seis consultas oferecem Cancelar', () => {
  const found = files(src).filter((f) => !f.endsWith('Busy.tsx')).flatMap((f) =>
    fs.readFileSync(f, 'utf8').split('\n').filter((l) => l.includes('<BusyOverlay') && /backOnCancel|onCancel=/.test(l))
      .map((l) => {
        assert.ok(l.includes('level={2}'), `Cancelar em bloqueio total: ${l.trim()}`);
        return /title="([^"]+)"/.exec(l)[1];
      }));
  assert.deepEqual(found.sort(), ['Abrindo o jogo', 'Disponibilidade', 'Histórico', 'Minhas filas', 'Minhas sessões', 'Sua reserva']);
});
