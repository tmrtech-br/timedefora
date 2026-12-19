import { expect, test, type Locator, type Page } from '@playwright/test';
import { installMockApi, makeUserSession } from './fixtures/mockApi';
import { assertCleanGeometry } from './helpers/layout';

function makeLongReview() {
  return {
    id: 'rev-259',
    code: 'PS5-' + 'CODIGO'.repeat(6),
    name: 'ConsoleSemEspaco_' + 'X'.repeat(48),
    model: 'PS5Slim_' + 'M'.repeat(36),
    location: 'Fortaleza_' + 'L'.repeat(36),
    description: 'Obs_' + 'D'.repeat(80),
    is_published: false,
    platform_code: 'PS5',
    status: 'submitted' as const,
    notes: '',
    submitted_at: '2026-12-12T18:00:00-03:00',
    approved_at: null,
    pending: { rate: { min_minutes: 15, max_minutes: 120, rate_unit: 'hour', rate_cents: 1500 } },
    owner_name: 'Proprietario_' + 'P'.repeat(48),
    psn_status: 'linked',
    current_method: 'remote_play_native',
    current_route: 'internet_psn',
    current_resolution: '1080p',
    current_fps: 60,
    current_bitrate: 8000,
    validated_at: null,
    hours: [{ weekday: 1, opens_at: '08:00:00', closes_at: '22:00:00' }],
    agent_id: null,
    agent_name: null,
    owner_username: 'owner_259',
    owner_email: 'proprietario.' + 'e'.repeat(44) + '@exemplo.com.br',
    psn_label: 'PSN_' + 'A'.repeat(32),
    psn_online_id: 'online_' + 'B'.repeat(32),
    min_minutes: 15,
    max_minutes: 120,
    rate_unit: 'hour',
    rate_cents: 1500,
    windows: [
      {
        id: 'w-259',
        game_id: 'g-259',
        status: 'pending_review',
        starts_at: '2026-12-13T10:00:00-03:00',
        ends_at: '2026-12-13T20:00:00-03:00',
        title: 'JogoTituloSemEspaco_' + 'J'.repeat(42),
        game_status: 'published',
        slug: 'jogo-259',
        cover_url: null,
        banner_url: null,
        short_description: '',
        age_rating: '12',
        min_minutes: 15,
        max_minutes: 120,
      },
    ],
  };
}

async function assertDialogGeometry(page: Page, modal: Locator, label: string) {
  const pageOverflow = await page.evaluate(() =>
    Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth),
  );
  expect(pageOverflow, `Overflow horizontal da página em ${label}`).toBe(0);

  const dialogAudit = await modal.evaluate((dialog) => {
    const dRect = dialog.getBoundingClientRect();
    const horizontalOverflow = Math.max(0, dialog.scrollWidth - dialog.clientWidth);
    const isVisible = (el: Element) => {
      const st = window.getComputedStyle(el);
      if (st.display === 'none' || st.visibility === 'hidden' || Number(st.opacity) === 0) return false;
      const r = el.getBoundingClientRect();
      return r.width > 1 && r.height > 1;
    };

    const outsideDialog: string[] = [];
    dialog.querySelectorAll('section, div.card, button, select, textarea, details, p').forEach((el) => {
      if (!isVisible(el)) return;
      const r = el.getBoundingClientRect();
      if (r.right > dRect.right + 2 || r.left < dRect.left - 2) {
        outsideDialog.push(`${el.tagName.toLowerCase()}(${(el.textContent || '').trim().slice(0, 30)})`);
      }
    });

    const cardOverflows: string[] = [];
    dialog.querySelectorAll('.card, section').forEach((card, idx) => {
      if (!isVisible(card)) return;
      const cRect = card.getBoundingClientRect();
      const cStyle = window.getComputedStyle(card);
      if (cStyle.overflowX === 'auto' || cStyle.overflowX === 'scroll') return;
      card.querySelectorAll('h2,h3,h4,p,button,a,input,select,textarea,summary,li').forEach((child) => {
        if (!isVisible(child)) return;
        const r = child.getBoundingClientRect();
        if (r.right > cRect.right + 4 || r.left < cRect.left - 4) {
          cardOverflows.push(`box#${idx}:${child.tagName.toLowerCase()}(${(child.textContent || '').trim().slice(0, 30)})`);
        }
      });
    });

    const clippedButtons: string[] = [];
    dialog.querySelectorAll('button, a.btn').forEach((btn) => {
      if (!isVisible(btn)) return;
      const st = window.getComputedStyle(btn);
      if (st.whiteSpace === 'nowrap' && btn.scrollWidth > btn.clientWidth + 3) {
        clippedButtons.push(`h:${(btn.textContent || '').trim().slice(0, 30)}`);
      }
      if (st.overflowY !== 'auto' && st.overflowY !== 'scroll' && btn.scrollHeight > btn.clientHeight + 4) {
        clippedButtons.push(`v:${(btn.textContent || '').trim().slice(0, 30)}(${btn.scrollHeight}>${btn.clientHeight})`);
      }
    });

    const interactive = Array.from(
      dialog.querySelectorAll('button, a.btn, select, textarea, summary'),
    ).filter(isVisible);
    const overlaps: string[] = [];
    for (let i = 0; i < interactive.length; i++) {
      const a = interactive[i].getBoundingClientRect();
      for (let j = i + 1; j < interactive.length; j++) {
        if (interactive[i].contains(interactive[j]) || interactive[j].contains(interactive[i])) continue;
        const b = interactive[j].getBoundingClientRect();
        const xOverlap = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const yOverlap = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (xOverlap > 4 && yOverlap > 4) {
          overlaps.push(`${interactive[i].textContent?.trim().slice(0, 20)} <-> ${interactive[j].textContent?.trim().slice(0, 20)}`);
        }
      }
    }

    return {
      horizontalOverflow,
      outsideDialog: outsideDialog.slice(0, 10),
      cardOverflows: cardOverflows.slice(0, 10),
      clippedButtons: clippedButtons.slice(0, 10),
      overlaps,
    };
  });

  expect(dialogAudit.horizontalOverflow, `Overflow horizontal no modal em ${label}`).toBeLessThanOrEqual(1);
  expect(dialogAudit.outsideDialog, `Elementos fora do modal em ${label}`).toEqual([]);
  expect(dialogAudit.cardOverflows, `Overflow interno de cards no modal em ${label}`).toEqual([]);
  expect(dialogAudit.clippedButtons, `Botões cortados no modal em ${label}`).toEqual([]);
  expect(dialogAudit.overlaps, `Sobreposição de controles no modal em ${label}`).toEqual([]);
}

test.describe('[MEL-259] Card Agente e pré-análise da IA em Admin/Aprovações', () => {
  test('organiza card Agente, preserva alinhamento após pré-análise IA, cobre estados, texto longo e foco/teclado', async ({ page }) => {
    let capacityMode: 'empty' | 'error' | 'conflicts' = 'empty';
    let capacityDelayMs = 250;
    let capacityCalls = 0;
    let reviewsCalls = 0;
    let aiMode: 'empty' | 'error' | 'long' = 'empty';
    let aiDelayMs = 200;
    let aiCalls = 0;

    const review = makeLongReview();

    await installMockApi(page, makeUserSession(['admin', 'superadmin']), async ({ route, path, method }) => {
      if (path === '/api/admin/owner-reviews/agent-pending') { await route.fulfill({ json: { consoles: [], released_agents: 0 } }); return true; }
      if (path === '/api/admin/owner-reviews' && method === 'GET') {
        reviewsCalls += 1;
        await route.fulfill({ json: [review] });
        return true;
      }
      if (path === '/api/admin/agents' && method === 'GET') {
        await route.fulfill({ json: [{ id: 'ag-1', name: 'Agente_' + 'A'.repeat(40) }] });
        return true;
      }
      if (path === `/api/admin/owner-reviews/${review.id}/agent-capacity` && method === 'GET') {
        capacityCalls += 1;
        if (capacityDelayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, capacityDelayMs));
        }
        if (capacityMode === 'error') {
          await route.fulfill({ status: 500, json: { detail: 'Falha ao consultar capacidade dos agentes.' } });
          return true;
        }
        if (capacityMode === 'empty') {
          await route.fulfill({ json: [] });
          return true;
        }
        await route.fulfill({
          json: [
            {
              id: 'ag-full',
              name: 'AgenteLotado_' + 'Z'.repeat(36),
              max_simultaneous_consoles: 2,
              peak: 2,
              projected_peak: 3,
              suggestions: [{ starts_at: '2026-12-14T08:00:00-03:00', ends_at: '2026-12-14T12:00:00-03:00' }],
              conflicts: [
                {
                  starts_at: '2026-12-13T10:00:00-03:00',
                  ends_at: '2026-12-13T20:00:00-03:00',
                  consoles: ['ConsoleConflito_' + 'K'.repeat(45)],
                },
              ],
            },
          ],
        });
        return true;
      }
      if (path === `/api/admin/owner-reviews/${review.id}/ai-review` && method === 'POST') {
        aiCalls += 1;
        if (aiDelayMs > 0) {
          await new Promise((resolve) => setTimeout(resolve, aiDelayMs));
        }
        if (aiMode === 'error') {
          await route.fulfill({ status: 503, json: { detail: 'Serviço de IA indisponível no momento.' } });
          return true;
        }
        if (aiMode === 'empty') {
          await route.fulfill({ json: { content: '   ' } });
          return true;
        }
        const longUnbroken = 'TOKEN_IA_SEM_ESPACO_' + 'W'.repeat(160);
        const body = [
          '1. Verificação geral: conexão Remote Play configurada, conta PSN vinculada e jogo publicado.',
          `2. Identificador auditado: ${longUnbroken}`,
          '3. Recomendação: revisar conflito de capacidade do agente antes de concluir a aprovação.',
          ...Array.from({ length: 12 }, (_, i) => `Item complementar ${i + 1}: conferência de janela e tarifa dentro dos parâmetros operacionais.`),
        ].join('\n');
        await route.fulfill({ json: { content: body } });
        return true;
      }
      return false;
    });

    await page.setViewportSize({ width: 1366, height: 768 });
    await page.goto('/admin/aprovacoes', { waitUntil: 'domcontentloaded' });
    await expect(page.getByRole('heading', { level: 1, name: 'Aprovação de consoles' })).toBeVisible();
    expect(capacityCalls).toBe(0);

    // Abre o modal de análise e navega nas abas via teclado (ArrowRight)
    await page.getByRole('button', { name: `Ações de ${review.name}` }).click();
    await page.getByRole('menuitem', { name: 'Ver cadastro' }).click();
    const modal = page.getByRole('dialog', { name: 'Análise do cadastro' });
    await expect(modal).toBeVisible();

    const summaryTab = modal.getByRole('tab', { name: 'Resumo' });
    await summaryTab.focus();
    await page.keyboard.press('End');
    const decisionTab = modal.getByRole('tab', { name: 'Decisão' });
    await expect(decisionTab).toBeFocused();
    await expect(decisionTab).toHaveAttribute('aria-selected', 'true');

    // Estado carregando -> vazio de capacidade do agente (1 única chamada a agent-capacity)
    await expect(modal.getByText('Carregando capacidade dos agentes…')).toBeVisible();
    await expect(modal.getByText('Nenhum agente cadastrado.')).toBeVisible();
    expect(capacityCalls).toBe(1);

    // Estado de erro de capacidade ao reabrir aba Decisão
    capacityDelayMs = 0;
    capacityMode = 'error';
    await modal.getByRole('tab', { name: 'Resumo' }).click();
    await decisionTab.click();
    await expect(modal.getByText('Falha ao consultar capacidade dos agentes.')).toBeVisible();
    expect(capacityCalls).toBe(2);

    // Estado populado com conflitos e texto longo sem espaços
    capacityMode = 'conflicts';
    await modal.getByRole('tab', { name: 'Horários' }).click();
    await decisionTab.click();
    await expect(modal.getByText('Nenhum agente tem vaga em todas as faixas. Solicite ajustes nos horários e reavalie o cadastro.')).toBeVisible();
    const conflictSummary = modal.locator('details summary');
    await conflictSummary.click();
    await expect(modal.getByText(/ConsoleConflito_/)).toBeVisible();
    expect(capacityCalls).toBe(3);

    const agentSection = modal.getByRole('region', { name: 'Vínculo do agente' });
    const notesSection = modal.getByRole('region', { name: 'Observações da decisão' });
    const aiSection = modal.getByRole('region', { name: 'Assistente de pré-análise' });
    const aiBtn = modal.getByRole('button', { name: 'Pré-análise da IA' });

    const beforeAgent = await agentSection.boundingBox();
    const beforeNotes = await notesSection.boundingBox();
    expect(beforeAgent).not.toBeNull();
    expect(beforeNotes).not.toBeNull();
    // Desktop: Card Agente à esquerda e Observações à direita, alinhados no topo
    expect(Math.abs(beforeAgent!.y - beforeNotes!.y)).toBeLessThanOrEqual(2);
    expect(beforeNotes!.x).toBeGreaterThan(beforeAgent!.x + beforeAgent!.width);

    const reviewsBeforeAi = reviewsCalls;

    // 1) Teclado + estado carregando + retorno vazio da pré-análise da IA + preservação de foco
    aiMode = 'empty';
    aiDelayMs = 200;
    await aiBtn.focus();
    await expect(aiBtn).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(aiBtn).toBeDisabled();
    await expect(modal.getByText('Gerando pré-análise…')).toBeVisible();
    await expect(modal.getByText('A pré-análise não retornou observações.')).toBeVisible();
    await expect(aiBtn).toBeEnabled();
    await expect(aiBtn).toBeFocused();
    expect(aiCalls).toBe(1);

    // 2) Estado de erro da pré-análise da IA com foco preservado
    aiMode = 'error';
    aiDelayMs = 0;
    await page.keyboard.press('Enter');
    await expect(page.getByText('Serviço de IA indisponível no momento.')).toBeVisible();
    await expect(aiBtn).toBeFocused();
    expect(aiCalls).toBe(2);

    // 3) Resultado longo com token sem espaços na pré-análise da IA (sem quebrar Card Agente nem duplicar loads)
    aiMode = 'long';
    await page.keyboard.press('Enter');
    const aiResult = modal.getByRole('region', { name: 'Resultado da pré-análise da IA' });
    await expect(aiResult).toBeVisible();
    await expect(aiResult).toContainText('TOKEN_IA_SEM_ESPACO_');
    await expect(aiBtn).toBeFocused();
    expect(aiCalls).toBe(3);
    expect(capacityCalls).toBe(3);
    expect(reviewsCalls).toBe(reviewsBeforeAi);

    // Tab a partir do botão leva direto à região rolável do resultado da IA
    await page.keyboard.press('Tab');
    await expect(aiResult).toBeFocused();

    // Verifica que o Card Agente e Observações continuam perfeitamente alinhados e sem esticar após abrir a IA
    const [afterAgent, afterNotes, afterAiSection] = await Promise.all([
      agentSection.boundingBox(),
      notesSection.boundingBox(),
      aiSection.boundingBox(),
    ]);
    expect(afterAgent).not.toBeNull();
    expect(afterNotes).not.toBeNull();
    expect(afterAiSection).not.toBeNull();
    expect(Math.abs(afterAgent!.y - afterNotes!.y)).toBeLessThanOrEqual(2);
    expect(Math.abs(afterAgent!.height - beforeAgent!.height)).toBeLessThanOrEqual(2);
    expect(afterAiSection!.y).toBeGreaterThanOrEqual(Math.max(afterAgent!.y + afterAgent!.height, afterNotes!.y + afterNotes!.height) - 2);
    expect(Math.abs(afterAiSection!.width - (afterNotes!.x + afterNotes!.width - afterAgent!.x))).toBeLessThanOrEqual(4);

    // Auditoria geométrica completa em Desktop, Tablet e Mobile (sem sobreposição, corte ou rolagem lateral)
    for (const vp of [
      { name: 'Desktop 1366', width: 1366, height: 768 },
      { name: 'Tablet 820', width: 820, height: 1180 },
      { name: 'Mobile 390', width: 390, height: 844 },
      { name: 'Mobile 360', width: 360, height: 800 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await assertDialogGeometry(page, modal, `${vp.name} com pré-análise IA aberta`);
    }

    // Fecha modal com Esc e valida também a tabela principal com textos longos em Desktop, Tablet e Mobile
    await page.keyboard.press('Escape');
    await expect(modal).toBeHidden();
    for (const vp of [
      { name: 'Desktop 1366', width: 1366, height: 768 },
      { name: 'Tablet 820', width: 820, height: 1180 },
      { name: 'Mobile 390', width: 390, height: 844 },
      { name: 'Mobile 360', width: 360, height: 800 },
    ]) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const pageAudit = await assertCleanGeometry(page, `${vp.name} tabela principal`);
      expect(pageAudit.cardOverflows).toEqual([]);
    }
  });
});
