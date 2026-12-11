import { expect, type Page } from '@playwright/test';

export class PublicPage {
  constructor(private readonly page: Page) {}

  async goto(path: string) {
    const response = await this.page.goto(path, { waitUntil: 'domcontentloaded' });
    expect(response, `Sem resposta HTTP em ${path}`).not.toBeNull();
    expect(response!.ok(), `Status ${response!.status()} em ${path}`).toBe(true);
    await expect(this.page.getByRole('heading', { level: 1 }).first()).toBeVisible({ timeout: 15_000 });
  }

  async openCatalogAndGetFirstGamePath(): Promise<string | null> {
    await this.goto('/jogos');
    const cardLink = this.page.getByRole('link', { name: /^Ver detalhes de /i }).first();
    const empty = this.page.getByText('Nenhum jogo encontrado para estes filtros.');
    await expect(cardLink.or(empty)).toBeVisible({ timeout: 15_000 });
    if (await cardLink.isVisible()) {
      const href = await cardLink.getAttribute('href');
      return href ? href.split('#')[0] : null;
    }
    return null;
  }
}
