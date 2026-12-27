# 132: termo de sessão, conta PSN e saves no checkout (`MEL-0015-v3`, card 582)

- Aditiva e idempotente: insere a nova versão `MEL-0015-v3` em `policy_documents` (`kind='cancellation'`, `is_current=false`, `requires_legal_review=false`) sem alterar `MEL-0015-v1-minuta`, `MEL-0015-v2`, `cancellation 2.0` nem `policy_acceptances`.
- Aponta `global_settings.checkout_connection_policy_version` para `'MEL-0015-v3'`.
- Não liga `checkout_connection_consent_enabled` (ativação posterior via `PUT /admin/settings/checkout_connection_consent_enabled` por superadmin, após conferência dos dados do fornecedor).
- Desfazer: apontar `checkout_connection_policy_version` para a versão anterior ou desligar `checkout_connection_consent_enabled`. A linha `MEL-0015-v3` deve permanecer para preservar eventual histórico.
