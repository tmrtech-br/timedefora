import { test } from '@playwright/test';
import { phoneTests } from './bug0258-phone';

// BUG #258 no WebKit, motor do Safari: só este arquivo troca de navegador; a configuração global continua no Chromium.
// Precisa do WebKit do Playwright instalado (npx playwright install webkit).
test.use({ browserName: 'webkit' });

phoneTests('webkit', [
  { name: '375x667', width: 375, height: 667 },
  { name: '390x844 retrato', width: 390, height: 844 },
  { name: '844x390 paisagem', width: 844, height: 390 },
]);
