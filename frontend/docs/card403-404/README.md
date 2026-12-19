# Cards 403 e 404 — comparação visual

Capturas de uma grade sintética, com dados fictícios e os estilos reais da revisão anterior (`912c649a`) e da implementação atual. A grade é reproduzida pelo teste `e2e/card404-grid-layout.spec.ts`; ela não representa dados de produção nem captura de uma tela autenticada.

- `antes-1400.png` / `depois-1400.png`: desktop.
- `antes-390.png` / `depois-390.png`: largura de iPhone.
- `antes-360.png` / `depois-360.png`: largura Android.

O identificador longo sem espaços evidencia uma limitação: manter o texto integral visível em largura estreita sem rolagem requer quebrar esse tipo de sequência. Nos cartões móveis, `overflow-wrap: anywhere` evita truncamento e rolagem horizontal mesmo para e-mails em elementos internos; palavras que cabem permanecem inteiras.

Para regenerar: `CARD403_CAPTURES=1 npx playwright test e2e/card404-grid-layout.spec.ts --project=chromium` (no PowerShell: `$env:CARD403_CAPTURES='1'`).
