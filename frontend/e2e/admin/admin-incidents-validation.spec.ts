import { expect, test } from '@playwright/test';
import { createQaBackendContext, runDbHelper } from '../helpers/qaBackend';

type QaCoreSeed = {
  password: string;
  admin_only: { email: string };
  console_id: string;
};

test.describe('[ADMIN][INCIDENTES] Validação de schema ao registrar incidente @admin @prioridade', () => {
  test('[ADMIN][INCIDENTS][CT-01][REAL] Controle positivo aceita kind válido (201) e exige 422 (não 500) para kind inválido', async ({
    request,
  }) => {
    const qa = await createQaBackendContext(request, 'admin-incidents-validation');
    const seed = runDbHelper<QaCoreSeed>('seed-qa-core', [], qa.databaseUrl);

    const adminApi = qa.newClient();
    await adminApi.loginWithMfa(seed.admin_only.email, seed.password, qa.databaseUrl);

    // Controle positivo: kind permitido pelo CHECK do banco -> 201
    const okRes = await adminApi.post('/admin/incidents', {
      console_id: seed.console_id,
      kind: 'other',
      description: 'Controle positivo QA para criação de incidente operacional.',
    });
    expect(okRes.status(), `Controle positivo falhou: ${await okRes.text()}`).toBe(201);

    // Defeito de produto (admin.py IncidentIn sem Literal): kind inválido deve retornar 422, hoje estoura CheckViolation HTTP 500
    const badRes = await adminApi.post('/admin/incidents', {
      console_id: seed.console_id,
      kind: 'kind_inexistente_qa',
      description: 'Teste negativo que deve validar kind antes do INSERT.',
    });
    expect(badRes.status(), `Esperado 422 de validação, recebido ${badRes.status()}: ${await badRes.text()}`).toBe(422);
  });
});
