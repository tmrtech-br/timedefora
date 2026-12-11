import { expect, type Page } from '@playwright/test';

export type ViewportSpec = {
  name: string;
  width: number;
  height: number;
};

export const REQUIRED_VIEWPORTS: readonly ViewportSpec[] = [
  { name: 'iPhone SE', width: 375, height: 667 },
  { name: 'iPhone 13', width: 390, height: 844 },
  { name: 'Android', width: 360, height: 800 },
  { name: 'Android maior', width: 412, height: 915 },
  { name: 'Tablet', width: 820, height: 1180 },
  { name: 'Notebook', width: 1366, height: 768 },
  { name: 'Desktop', width: 1920, height: 1080 },
] as const;

export type GeometryAudit = {
  scrollWidth: number;
  clientWidth: number;
  horizontalOverflowPx: number;
  cardOverflows: string[];
  clippedButtons: string[];
  overlaps: string[];
};

/**
 * Executa auditoria geométrica do DOM no viewport atual:
 * - rolagem horizontal indevida
 * - elementos ultrapassando cards (.card)
 * - textos cortados em botões/links-botão
 * - sobreposição relevante entre elementos interativos visíveis
 */
export async function auditDomGeometry(page: Page): Promise<GeometryAudit> {
  return page.evaluate(() => {
    const docEl = document.documentElement;
    const scrollWidth = docEl.scrollWidth;
    const clientWidth = docEl.clientWidth;

    const isVisible = (el: Element): boolean => {
      const style = window.getComputedStyle(el);
      if (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) === 0) return false;
      const rect = el.getBoundingClientRect();
      return rect.width > 1 && rect.height > 1;
    };

    const cardOverflows: string[] = [];
    document.querySelectorAll('.card, article.card, section.card').forEach((card, idx) => {
      if (!isVisible(card)) return;
      const cardRect = card.getBoundingClientRect();
      const cardStyle = window.getComputedStyle(card);
      if (cardStyle.overflowX === 'auto' || cardStyle.overflowX === 'scroll') return;

      card.querySelectorAll('h1,h2,h3,h4,p,button,a,input,select,textarea,table,pre').forEach((child) => {
        if (!isVisible(child)) return;
        const cStyle = window.getComputedStyle(child);
        if (cStyle.overflowX === 'auto' || cStyle.overflowX === 'scroll') return;
        const r = child.getBoundingClientRect();
        if (r.right > cardRect.right + 4 || r.left < cardRect.left - 4) {
          const label = (child.textContent || child.tagName).trim().slice(0, 40);
          cardOverflows.push(`card#${idx}:${child.tagName.toLowerCase()}(${label})`);
        }
      });
    });

    const clippedButtons: string[] = [];
    document.querySelectorAll('button, a.btn, [role="button"]').forEach((btn) => {
      if (!isVisible(btn)) return;
      const style = window.getComputedStyle(btn);
      if (style.whiteSpace === 'nowrap' && btn.scrollWidth > btn.clientWidth + 3) {
        const label = (btn.textContent || btn.getAttribute('aria-label') || 'btn').trim().slice(0, 40);
        clippedButtons.push(`${label} (${btn.scrollWidth}px>${btn.clientWidth}px)`);
      }
    });

    const overlaps: string[] = [];
    const interactive = Array.from(
      document.querySelectorAll('header a, header button, nav a, nav button, main button, main a.btn'),
    ).filter((el) => {
      if (!isVisible(el)) return false;
      const r = el.getBoundingClientRect();
      return r.top >= 0 && r.bottom <= window.innerHeight * 2;
    });

    for (let i = 0; i < interactive.length; i++) {
      const a = interactive[i];
      const ra = a.getBoundingClientRect();
      const aInNav = Boolean(a.closest('header, nav'));
      for (let j = i + 1; j < interactive.length; j++) {
        const b = interactive[j];
        if (a.contains(b) || b.contains(a)) continue;
        const bInNav = Boolean(b.closest('header, nav'));
        // Drawer/menu aberto sobrepõe propositalmente o conteúdo de <main>
        if (aInNav !== bInNav) continue;
        const rb = b.getBoundingClientRect();
        const xOverlap = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
        const yOverlap = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
        if (xOverlap > 6 && yOverlap > 6) {
          const la = (a.textContent || a.getAttribute('aria-label') || a.tagName).trim().slice(0, 25);
          const lb = (b.textContent || b.getAttribute('aria-label') || b.tagName).trim().slice(0, 25);
          overlaps.push(`${la} <-> ${lb}`);
        }
      }
    }

    return {
      scrollWidth,
      clientWidth,
      horizontalOverflowPx: Math.max(0, scrollWidth - clientWidth),
      cardOverflows: cardOverflows.slice(0, 10),
      clippedButtons: clippedButtons.slice(0, 10),
      overlaps: overlaps.slice(0, 10),
    };
  });
}

export async function assertCleanGeometry(page: Page, contextLabel: string): Promise<GeometryAudit> {
  const audit = await auditDomGeometry(page);
  expect(
    audit.horizontalOverflowPx,
    `Rolagem horizontal indevida em ${contextLabel}: scrollWidth=${audit.scrollWidth} > clientWidth=${audit.clientWidth}`,
  ).toBe(0);
  expect(audit.clippedButtons, `Textos cortados em botões em ${contextLabel}`).toEqual([]);
  expect(audit.overlaps, `Sobreposição de elementos interativos em ${contextLabel}`).toEqual([]);
  return audit;
}
