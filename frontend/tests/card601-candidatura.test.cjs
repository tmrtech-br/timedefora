const test = require('node:test');
const assert = require('node:assert');
const { createHash } = require('node:crypto');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const read = (file) => readFileSync(path.join(__dirname, '..', file), 'utf8');

function load(file) {
  const { outputText } = ts.transpileModule(read(file), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
  const module = { exports: {} };
  vm.runInNewContext(outputText, { module, exports: module.exports, crypto, TextEncoder, Uint8Array, Math, String });
  return module.exports;
}

test('Card 601: o desafio resolvido no navegador tem os bits zero exigidos pelo servidor', async () => {
  const { solveChallenge } = load('src/lib/streamerApplication.ts');
  const solution = await solveChallenge('123.10.abc.assinatura', 10);
  const digest = createHash('sha256').update(`123.10.abc.assinatura:${solution}`).digest();
  assert.strictEqual(digest.readUInt32BE(0) >>> 22, 0);
});

test('Card 601: o e-mail só é confirmado pelo clique, e o código vem depois do #', () => {
  const source = read('src/app/parceiro-streamer/confirmar/page.tsx');
  const effect = source.slice(source.indexOf('useEffect('), source.indexOf('const confirm = async'));
  assert.ok(effect.includes('window.location.hash') && effect.includes('/confirm/preview'));
  assert.ok(!effect.includes("'/streamer-applications/confirm'"));
  assert.ok(source.includes('onClick={confirm}'));
});

test('Card 601: a fila tem colunas Sim/Não, sem Plataformas, e "Proprietário" não vira "Não" para quem não pode ver', () => {
  const source = read('src/components/admin/StreamerApplications.tsx');
  const columns = source.slice(source.indexOf('cols={['));
  for (const title of ["['Proprietário'", "['Quer alugar'", "['Duplicata'"]) assert.ok(columns.includes(title), title);
  assert.ok(!columns.includes("['Plataformas'"));
  assert.ok(columns.includes("r.owner_match_labels ? ") && columns.includes(": '—'"));
});

test('Card 601: a recusa escolhe um motivo da lista (sem texto livre) e a tela de motivos avisa o que não escrever', () => {
  const source = read('src/components/admin/StreamerApplications.tsx');
  assert.ok(source.includes('reason_id: id') && source.includes('.filter((r) => r.active)'));
  assert.ok(!source.includes('Motivo (vai no e-mail ao candidato)'));
  const reasons = read('src/components/admin/RejectionReasons.tsx');
  assert.ok(reasons.includes('não cite terceiros, suspeitas, antifraude nem características pessoais.'));
});
