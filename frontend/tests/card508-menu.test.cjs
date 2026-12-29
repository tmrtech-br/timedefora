const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');

const shell = fs.readFileSync(path.join(__dirname, '..', 'src', 'components', 'AppShell.tsx'), 'utf8');
const menu = shell.slice(shell.indexOf('{SIDE_MAIN.map(link)}'), shell.indexOf('</nav>', shell.indexOf('{SIDE_MAIN.map(link)}')));

test('Card 508: barra lateral nos três grupos aprovados pelo dono', async () => {
  const groups = menu.split('<div className="side-divider" />');
  assert.equal(groups.length, 3);
  const labels = groups.map((group) => [...group.matchAll(/label: '([^']+)'|>(Sair)</g)].map((m) => m[1] || m[2]));
  assert.deepEqual(labels, [
    ['Disponíveis'],
    ['Perfil', 'Pagamentos', 'Painel administrativo'],
    ['Configurações', 'Teclado e mouse', 'Sair'],
  ]);
  assert.match(groups[1], /portalEntry && link/);
  const { sidebarPortalEntry } = await import('../src/lib/streamerPortal.mjs');
  assert.equal(sidebarPortalEntry({ roles: ['client'] }).label, 'Alugue seu console');
  assert.equal(sidebarPortalEntry({ roles: ['client', 'owner'] }).label, 'Portal do proprietário');
  assert.equal(sidebarPortalEntry({ roles: ['client'], isStreamer: true }).label, 'Portal do streamer');
  assert.equal(sidebarPortalEntry({ roles: ['client', 'owner'], isStreamer: true }).label, 'Meu portal');
  assert.equal(sidebarPortalEntry({ roles: ['superadmin'], staff: true, superadmin: true }).label, 'Portal do proprietário');
});
