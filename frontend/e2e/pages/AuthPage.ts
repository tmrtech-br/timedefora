import { expect, type Page } from '@playwright/test';

export class AuthPage {
  constructor(private readonly page: Page) {}

  async gotoLogin() {
    await this.page.goto('/entrar', { waitUntil: 'domcontentloaded' });
    await expect(this.page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 15_000 });
  }

  async fillLogin(email: string, password: string) {
    await this.page.locator('input[type="email"], input[name="email"]').first().fill(email);
    await this.page.locator('input[type="password"], input[name="password"]').first().fill(password);
  }

  async submitLogin() {
    await this.page.locator('button[type="submit"]').first().click();
  }
}
