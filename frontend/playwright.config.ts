import { defineConfig, devices } from '@playwright/test';

// Para testes integrados reais, exige ambiente isolado (E2E_QA_OPT_IN=1, E2E_ALLOW_WRITE=1,
// backend APP_ENV=test + HEALTH_PUBLIC_DETAILS=1 + provedor simulado e banco descartável). Produção é bloqueada por default em helpers/env.ts.
const runId = (process.env.E2E_RUN_ID || '').replace(/[^a-zA-Z0-9._-]/g, '');
const reportFolder = runId ? `playwright-report/${runId}` : 'playwright-report';
const resultsBase = runId ? `test-results/${runId}` : 'test-results';

export default defineConfig({
  testDir: './e2e',
  outputDir: `${resultsBase}/artifacts`,
  timeout: 60_000,
  workers: 1,
  reporter: [
    ['list'],
    ['html', { open: 'never', outputFolder: reportFolder }],
    ['json', { outputFile: `${resultsBase}/results.json` }],
    ['junit', { outputFile: `${resultsBase}/junit.xml` }],
  ],
  use: {
    baseURL: process.env.E2E_BASE_URL || 'http://127.0.0.1:3018',
    launchOptions: process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH, args: ['--no-sandbox'] } : {},
    locale: 'pt-BR',
    timezoneId: 'America/Fortaleza',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
    video: 'retain-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
    {
      name: 'webkit',
      use: { ...devices['Desktop Safari'] },
    },
  ],
});
