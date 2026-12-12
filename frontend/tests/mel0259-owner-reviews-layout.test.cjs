const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ownerReviewsPath = path.join(
  __dirname,
  '..',
  'src',
  'components',
  'admin',
  'OwnerReviews.tsx',
);

test('MEL-259: OwnerReviews organiza card Agente, isola pré-análise da IA em largura total e preserva contenção/foco', () => {
  const src = fs.readFileSync(ownerReviewsPath, 'utf8');

  // Seções semânticas organizadas na aba Decisão: Agente, Observações e Pré-análise da IA separadas
  const agentIdx = src.indexOf('aria-label="Vínculo do agente"');
  const notesIdx = src.indexOf('aria-label="Observações da decisão"');
  const aiAssistIdx = src.indexOf('aria-label="Assistente de pré-análise"');
  const aiResultIdx = src.indexOf('aria-label="Resultado da pré-análise da IA"');

  assert.ok(agentIdx > 0, 'seção "Vínculo do agente" deve existir');
  assert.ok(notesIdx > agentIdx, 'seção "Observações da decisão" deve vir ao lado de "Vínculo do agente"');
  assert.ok(aiAssistIdx > notesIdx, 'seção "Assistente de pré-análise" deve ficar fora da grade 2 colunas para não esticar o card Agente');
  assert.ok(aiResultIdx > aiAssistIdx, 'região "Resultado da pré-análise da IA" deve ficar dentro do bloco da IA');

  // Estados carregando, vazio e erro de capacidade do agente e da pré-análise da IA
  assert.match(src, /Carregando capacidade dos agentes…/);
  assert.match(src, /Nenhum agente cadastrado\./);
  assert.match(src, /Gerando pré-análise…/);
  assert.match(src, /A pré-análise não retornou observações\./);

  // Texto longo sem espaços contido e região da IA navegável por teclado
  assert.match(src, /role="region"\s+aria-label="Resultado da pré-análise da IA"\s+tabIndex=\{0\}/);
  assert.match(src, /overflowWrap:\s*'anywhere'/);
  assert.match(src, /wordBreak:\s*'break-word'/);
  assert.match(src, /overflowX:\s*'hidden'/);

  // Foco restaurado no botão de pré-análise da IA após conclusão assíncrona e navegação por setas nas abas
  assert.match(src, /restoreAiFocus\.current/);
  assert.match(src, /aiBtnRef\.current\?\.focus/);
  assert.match(src, /ArrowRight/);
  assert.match(src, /ArrowLeft/);

  // Não duplica chamadas de API (apenas 1 useApi para agent-capacity, owner-reviews, detections, agents e game-changes)
  assert.equal((src.match(/\/agent-capacity/g) || []).length, 1);
  assert.equal((src.match(/\/ai-review/g) || []).length, 1);
  assert.equal((src.match(/useApi<Review\[\]>\('\/admin\/owner-reviews'/g) || []).length, 1);
});
