import { expect, test } from '@playwright/test';
import { isProductionTarget } from '../helpers/env';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

const INVALID_HOURS = [
  { label: 'com fuso (+03:00)', opens_at: '10:00+03:00', closes_at: '18:00' },
  { label: 'com segundos (:30)', opens_at: '10:00:30', closes_at: '18:00' },
  { label: 'hora > 23 (25:00)', opens_at: '25:00', closes_at: '23:59' },
  { label: 'minuto > 59 (10:75)', opens_at: '10:75', closes_at: '18:00' },
  { label: 'texto não horário (abc)', opens_at: 'abc', closes_at: '18:00' },
  { label: 'fechamento inválido (10:00+03:00)', opens_at: '09:00', closes_at: '10:00+03:00' },
  { label: 'abertura >= fechamento', opens_at: '18:00', closes_at: '10:00' },
] as const;

test.describe('[AUD-0017] Validação estrita de horários de funcionamento (API + PostgreSQL descartável) @proprietario @prioridade', () => {
  test.skip(isProductionTarget(), 'Testes de escrita AUD-0017 são proibidos contra produção.');

  test('[AUD-0017][CT-01] Proprietário autenticado salva controle positivo (200) e recebe 422 estrito para formatos inválidos sem persistência', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'aud0017-hours');
    const seed = runDbHelper<{ email: string; password: string; console_id: string }>(
      'seed-aud0017',
      [],
      qa.databaseUrl,
    );

    const ownerApi = qa.newClient();
    await ownerApi.login(seed.email, seed.password);

    const endpoint = `/owner/consoles/${seed.console_id}/hours`;

    // 1. Controle positivo: horário estrito HH:MM deve ser aceito (200) e persistido
    const validPayload = { hours: [{ weekday: 1, opens_at: '09:00', closes_at: '18:30' }] };
    const okRes = await ownerApi.put(endpoint, validPayload);
    expect(okRes.status(), `Controle positivo deveria retornar 200, retornou ${okRes.status()}: ${await okRes.text()}`).toBe(200);
    const okBody = await okRes.json();
    expect(okBody.hours).toEqual(validPayload.hours);

    // 2. Entradas inválidas obrigatórias: exigir 422 estrito (jamais aceitar 401/403/404 ou 500)
    for (const item of INVALID_HOURS) {
      const badRes = await ownerApi.put(endpoint, {
        hours: [{ weekday: 1, opens_at: item.opens_at, closes_at: item.closes_at }],
      });
      const rawText = await badRes.text();
      expect(
        badRes.status(),
        `Payload inválido "${item.label}" (${item.opens_at} - ${item.closes_at}) retornou ${badRes.status()}: ${rawText}`,
      ).toBe(422);
      const parsed = JSON.parse(rawText) as { code?: string };
      expect(parsed.code).toBe('validation_error');
    }

    // 3. Comprovar ausência de persistência inválida via API e diretamente no PostgreSQL descartável
    const getRes = await ownerApi.get(endpoint);
    expect(getRes.status()).toBe(200);
    const apiHours = (await getRes.json()) as { hours: Array<{ weekday: number; opens_at: string; closes_at: string }> };
    expect(apiHours.hours).toEqual(validPayload.hours);

    const dbState = runDbHelper<{
      hours: Array<{ weekday: number; opens_at: string; closes_at: string }>;
      owner_pending: Record<string, unknown> | null;
    }>('get-aud0017-hours', [seed.console_id], qa.databaseUrl);

    expect(dbState.hours).toEqual(validPayload.hours);
    expect(dbState.owner_pending?.hours ?? null).toBeNull();
  });
});
