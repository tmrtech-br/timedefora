import fs from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { assertNotProduction } from './helpers/env';

const CAPTURES_DIR = process.env.CARD693_CAPTURES_DIR || '';
const WEEK_START = Date.parse('2026-11-29T03:00:00Z');
const iso = (day: number, hour: number) => new Date(WEEK_START + (day * 24 + hour) * 3600000).toISOString();

const MAIN_INTERVALS = [
  { starts_at: iso(0, 8), ends_at: iso(0, 22), consoles: ['PS5-01'] },
  { starts_at: iso(1, 8), ends_at: iso(1, 22), consoles: ['PS5-01'] },
  { starts_at: iso(2, 10), ends_at: iso(2, 20), consoles: ['PS5-01', 'PS5-02', 'PS5-03', 'PS5-04'] },
  { starts_at: iso(3, 8), ends_at: iso(3, 14), consoles: ['PS5-01'] },
  { starts_at: iso(3, 14), ends_at: iso(3, 18), consoles: ['PS5-01', 'PS5-02', 'PS5-03', 'PS5-04', 'PS5-05'] },
  { starts_at: iso(4, 8), ends_at: iso(4, 22), consoles: ['PS5-01'] },
  { starts_at: iso(5, 8), ends_at: iso(5, 22), consoles: ['PS5-01'] },
  { starts_at: iso(6, 8), ends_at: iso(6, 22), consoles: ['PS5-01'] },
];

const AGENTS = [
  {
    id: 'ag-1', name: 'ConsoleAgent Principal', host_name: 'pc-sala-01', endpoint_url: 'http://127.0.0.1:8765',
    location: 'Sala Principal', status: 'online', is_simulated: false, available_to_owners: true,
    max_simultaneous_consoles: 4, linked_consoles: 1, active_sessions: 1,
    last_heartbeat_at: '2026-11-29T03:05:00Z',
    occupancy: {
      capacity: 4, peak: 5, observed_from: '2026-11-29T03:00:00Z',
      consoles: [{ id: 'c1', code: 'PS5-01', name: 'PS5 Sala Principal', unrestricted_hours: false }],
      intervals: MAIN_INTERVALS,
    },
  },
  {
    id: 'ag-2', name: 'ConsoleAgent Sala 02', host_name: 'pc-sala-02', endpoint_url: 'https://agente-02.vpn.local',
    location: 'Sala 02', status: 'online', is_simulated: false, available_to_owners: true,
    max_simultaneous_consoles: 4, linked_consoles: 2, active_sessions: 1,
    last_heartbeat_at: '2026-11-29T03:04:00Z',
    occupancy: {
      capacity: 4, peak: 2, observed_from: '2026-11-29T03:00:00Z',
      consoles: [
        { id: 'c2', code: 'PS5-02', name: 'PS5 Sala 2A', unrestricted_hours: false },
        { id: 'c3', code: 'PS5-03', name: 'PS5 Sala 2B', unrestricted_hours: true },
      ],
      intervals: [{ starts_at: iso(0, 9), ends_at: iso(0, 21), consoles: ['PS5-02', 'PS5-03'] }],
    },
  },
  {
    id: 'ag-3', name: 'ConsoleAgent Sala 03', host_name: 'pc-sala-03', endpoint_url: 'https://agente-03.vpn.local',
    location: 'Sala 03', status: 'online', is_simulated: false, available_to_owners: false,
    max_simultaneous_consoles: 3, linked_consoles: 3, active_sessions: 0,
    last_heartbeat_at: '2026-11-29T03:03:00Z',
    occupancy: { capacity: 3, peak: 3, observed_from: '2026-11-29T03:00:00Z', consoles: [], intervals: [] },
  },
  {
    id: 'ag-4', name: 'ConsoleAgent Reserva Sul', host_name: 'pc-sul-01', endpoint_url: 'https://agente-sul.vpn.local',
    location: 'Unidade Sul', status: 'degraded', is_simulated: false, available_to_owners: false,
    max_simultaneous_consoles: 4, linked_consoles: 1, active_sessions: 0,
    last_heartbeat_at: '2026-11-29T02:55:00Z',
    occupancy: { capacity: 4, peak: 1, observed_from: '2026-11-29T03:00:00Z', consoles: [], intervals: [] },
  },
  {
    id: 'ag-5', name: 'ConsoleAgent Norte', host_name: 'pc-norte-01', endpoint_url: 'https://agente-norte.vpn.local',
    location: 'Unidade Norte', status: 'offline', is_simulated: false, available_to_owners: false,
    max_simultaneous_consoles: 2, linked_consoles: 1, active_sessions: 0,
    last_heartbeat_at: '2026-11-28T20:10:00Z',
    occupancy: { capacity: 2, peak: 0, observed_from: '2026-11-29T03:00:00Z', consoles: [], intervals: [] },
  },
  {
    id: 'ag-6', name: 'ConsoleAgent Homologação', host_name: 'pc-homolog', endpoint_url: null,
    location: 'Laboratório', status: 'online', is_simulated: true, available_to_owners: false,
    max_simultaneous_consoles: 2, linked_consoles: 0, active_sessions: 0,
    last_heartbeat_at: '2026-11-29T03:05:00Z',
    occupancy: { capacity: 2, peak: 0, observed_from: '2026-11-29T03:00:00Z', consoles: [], intervals: [] },
  },
  {
    id: 'ag-7', name: 'ConsoleAgent Backup 07', host_name: 'pc-backup-07', endpoint_url: 'https://agente-07.vpn.local',
    location: 'Rack 07', status: 'unknown', is_simulated: false, available_to_owners: false,
    max_simultaneous_consoles: 4, linked_consoles: 2, active_sessions: 0,
    last_heartbeat_at: null,
    occupancy: { capacity: 4, peak: 0, observed_from: '2026-11-29T03:00:00Z', consoles: [], intervals: [] },
  },
];

const CAPTURES = [
  { id: 'cap-1', agent_id: 'ag-1', agent_name: 'ConsoleAgent Principal', manufacturer: 'Elgato', model: '4K60 Pro', device_identifier: 'HDMI-CAP-01', input_port: 'HDMI-1', supports_simultaneous_inputs: false, used_by_console: true },
];
const ADAPTERS = [
  { id: 'ctl-1', agent_id: 'ag-1', agent_name: 'ConsoleAgent Principal', adapter_type: 'remote_play_input', identifier: 'RP-CTRL-01', authorized: true, used_by_console: true },
];

async function mockAgentsPage(page: Page) {
  await page.clock.install({ time: new Date('2026-11-29T03:00:00Z') });
  await page.route('**/api/**', async (route) => {
    const p = new URL(route.request().url()).pathname;
    if (p.endsWith('/me/session')) {
      return route.fulfill({
        json: {
          authenticated: true,
          user: {
            id: 'adm-1', username: 'admin_qa', full_name: 'Admin QA', roles: ['superadmin'],
            admin_mfa_required: false, email_verified: true, has_password: true, unread_notifications: 0,
          },
        },
      });
    }
    if (p.endsWith('/maintenance')) return route.fulfill({ json: { state: 'off' } });
    if (p === '/api/admin/agents') return route.fulfill({ json: AGENTS });
    if (p === '/api/admin/capture-devices') return route.fulfill({ json: CAPTURES });
    if (p === '/api/admin/control-adapters') return route.fulfill({ json: ADAPTERS });
    return route.fulfill({ json: [] });
  });
}

async function saveShot(page: Page, name: string, opts: { fullPage?: boolean } = {}) {
  if (!CAPTURES_DIR) return;
  fs.mkdirSync(CAPTURES_DIR, { recursive: true });
  await page.screenshot({ path: path.join(CAPTURES_DIR, name), animations: 'disabled', ...opts });
}

for (const vp of [{ name: '1440', width: 1440, height: 900 }, { name: '390', width: 390, height: 844 }]) {
  test(`cards retraídos (>5 com rolagem) e Vagas por horário claros (${vp.name}px)`, async ({ page }) => {
    assertNotProduction('card-693-agentes-vagas');
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await mockAgentsPage(page);
    await page.goto('/admin/agentes', { waitUntil: 'networkidle' });

    const list = page.getByTestId('agent-cards-list');
    await expect(list).toBeVisible();

    const cards = list.locator('article');
    await expect(cards).toHaveCount(7);

    // 1) Todos os cards iniciam retraídos (sem aria-controls pendente)
    for (let i = 0; i < 7; i++) {
      await expect(cards.nth(i)).toHaveAttribute('data-expanded', 'false');
    }
    await expect(page.getByRole('button', { name: 'Expandir ConsoleAgent Principal' })).not.toHaveAttribute('aria-controls', /.+/);
    await expect(page.getByText('Ocupação semanal')).toHaveCount(0);

    const measureList = () => list.evaluate((el) => {
      const box = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      const visible = Array.from(el.querySelectorAll('article')).filter((card) => {
        const r = card.getBoundingClientRect();
        const overlap = Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top);
        return overlap > 24;
      }).length;
      return {
        height: Math.round(box.height),
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
        overflowY: cs.overflowY,
        overscrollY: cs.overscrollBehaviorY,
        visible,
      };
    });

    // 2) Lista com > 5 agentes exibe rolagem interna, altura fixa (< viewport) e no máximo 5 cards visíveis
    const collapsedInfo = await measureList();
    expect(collapsedInfo.overflowY).toBe('auto');
    expect(collapsedInfo.overscrollY).not.toBe('contain');
    expect(collapsedInfo.scrollHeight).toBeGreaterThan(collapsedInfo.clientHeight);
    expect(collapsedInfo.visible).toBeLessThanOrEqual(5);
    expect(collapsedInfo.visible).toBeGreaterThanOrEqual(4);
    expect(collapsedInfo.height).toBeLessThan(vp.height * 0.75);

    // Sem rolagem horizontal
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);

    // Captura tela completa retraída (inclui KPIs, tabela, lista retraída + Capturadoras + Adaptadores)
    await page.evaluate(() => window.scrollTo(0, 0));
    await saveShot(page, `depois-retraido-completo-${vp.name}.png`, { fullPage: true });

    // Enquadramento focado na lista retraída
    await list.evaluate((el) => { el.scrollIntoView({ block: 'center' }); });
    await saveShot(page, `depois-lista-retraida-${vp.name}.png`);

    // 3) Expandir o último card (7º) não pode crescer a caixa nem expor >5 cards no topo
    await page.getByRole('button', { name: 'Expandir ConsoleAgent Backup 07' }).click();
    await list.evaluate((el) => { el.scrollTop = 0; });
    const lastExpandedInfo = await measureList();
    expect(Math.abs(lastExpandedInfo.height - collapsedInfo.height)).toBeLessThanOrEqual(2);
    expect(lastExpandedInfo.visible).toBeLessThanOrEqual(5);
    await page.getByRole('button', { name: 'Retrair ConsoleAgent Backup 07' }).click();

    // 4) Expandir o primeiro card mantém altura fixa da lista, revela Sessões ativas agora e Vagas por horário
    await list.evaluate((el) => { el.scrollTop = 0; });
    const expandFirst = page.getByRole('button', { name: 'Expandir ConsoleAgent Principal' });
    await expandFirst.click();
    await expect(cards.first()).toHaveAttribute('data-expanded', 'true');
    const retractFirst = page.getByRole('button', { name: 'Retrair ConsoleAgent Principal' });
    await expect(retractFirst).toBeVisible();
    await expect(retractFirst).toHaveAttribute('aria-controls', /.+/);

    const expandedInfo = await measureList();
    expect(Math.abs(expandedInfo.height - collapsedInfo.height)).toBeLessThanOrEqual(2);
    expect(expandedInfo.visible).toBeLessThanOrEqual(5);
    expect(expandedInfo.scrollHeight).toBeGreaterThan(expandedInfo.clientHeight);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1)).toBe(true);

    const firstCard = cards.first();
    await expect(firstCard.getByText('Sessões ativas agora')).toBeVisible();
    await expect(firstCard.getByRole('heading', { name: 'Vagas por horário' })).toBeVisible();
    await expect(firstCard.getByRole('tab', { name: 'Vagas por horário', exact: true })).toHaveAttribute('aria-selected', 'true');
    await expect(firstCard.getByText('Vagas livres', { exact: true })).toBeVisible();
    await expect(firstCard.getByText('Sem console ofertado', { exact: true })).toBeVisible();
    await expect(firstCard.getByText('Lotado', { exact: true }).first()).toBeVisible();
    await expect(firstCard.getByText('Excesso', { exact: true })).toBeVisible();
    await expect(firstCard.getByText(/3 vagas livres \(1 console ofertado: PS5-01\)/).first()).toBeVisible();
    await expect(firstCard.getByText(/sem console ofertado \(4 vagas ociosas\)/).first()).toBeVisible();
    await expect(firstCard.getByText(/não são reservas confirmadas/)).toBeVisible();

    // Captura tela completa com 7 agentes e 1 card expandido dentro da lista de altura fixa
    await list.evaluate((el) => { el.scrollTop = 0; });
    await page.evaluate(() => window.scrollTo(0, 0));
    await saveShot(page, `depois-card-expandido-completo-${vp.name}.png`, { fullPage: true });

    // Captura focada da lista de altura fixa com 1 card expandido e demais seções visíveis ao redor
    await list.evaluate((el) => { el.scrollIntoView({ block: 'center' }); });
    await saveShot(page, `depois-lista-expandida-${vp.name}.png`);

    // Rola dentro da lista até o bloco Vagas por horário do card expandido e captura enquadramento direto
    await list.evaluate((el) => {
      const heading = el.querySelector('h4');
      if (heading) {
        const delta = heading.getBoundingClientRect().top - el.getBoundingClientRect().top;
        el.scrollTop = Math.max(0, el.scrollTop + delta - 12);
      }
    });
    await saveShot(page, `depois-vagas-horario-${vp.name}.png`);

    // 5) No celular (390x844), rolar até o fim da lista repassa a rolagem para a página sem prender a janela
    if (vp.width <= 390) {
      await list.evaluate((el) => {
        el.scrollIntoView({ block: 'center' });
        el.scrollTop = el.scrollHeight;
      });
      const box = (await list.boundingBox())!;
      const beforeScrollY = await page.evaluate(() => window.scrollY);
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.wheel(0, 600);
      await expect.poll(async () => page.evaluate(() => window.scrollY)).toBeGreaterThan(beforeScrollY);
    }

    // 6) Retrair novamente volta ao estado compacto
    await list.evaluate((el) => { el.scrollTop = 0; });
    await retractFirst.click();
    await expect(cards.first()).toHaveAttribute('data-expanded', 'false');
  });
}
