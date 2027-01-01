# Card 665 — prazo de repasse

O prazo de repasses pendentes é o parâmetro vigente do superadmin, cujo padrão é sete dias após a aprovação, respeitado o mínimo de 24 horas após o fim da sessão. Snapshots aceitos por venda permanecem no histórico; não definem o prazo operacional dos pendentes. Repasses pagos e retenções existentes não são alterados.

Se a aprovação estiver ausente e já existir repasse pendente do proprietário, usa-se a criação desse repasse para a parcela correspondente. Sem data e sem repasse prévio, a pendência permanece retida. A consulta administrativa `GET /admin/payouts/missing-approval` lista casos para revisão; somente superadmin pode registrar data comprovada e motivo em `POST /admin/payouts/missing-approval/{payment_id}`. A ação registra auditoria e não autoriza liberação imediata. Não foi criada tela para essa revisão; ela permanece pendente.

Os testes do card 598 que exigiam prazos distintos por snapshot foram atualizados para a decisão posterior, sem remover a cobertura do histórico. Os testes de integração e serialização PostgreSQL precisam passar no CI. Termos oficiais continuam dependentes de preparação e publicação pelo responsável autorizado.
