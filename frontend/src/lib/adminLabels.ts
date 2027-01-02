/** Card 503 (A17, A18): códigos internos do painel em português. Sem tradução cadastrada, mostra o próprio código. */
const AUDIT_ACTIONS: Record<string, string> = {
  'admin.multiplayer_changed': 'Multiplayer do console alterado',
  'admin.multiplayer_game_decided': 'Jogo multiplayer revisado',
  'owner.multiplayer_changed': 'Multiplayer do proprietário alterado',
  'owner.multiplayer_game_requested': 'Jogo multiplayer enviado para análise',
  'payment.multiplayer_resolution_required': 'Pagamento multiplayer aguardando resolução',
  'reservation.multiplayer_late_payment': 'Pagamento multiplayer tardio',
  'reservation.multiplayer_resolution': 'Reserva multiplayer aguardando resolução',
  INSERT: 'Inclusão', UPDATE: 'Alteração', DELETE: 'Exclusão',
  'agent.capacity_rejected': 'Agente recusado por falta de capacidade', 'agent.cloud_orphan_removed': 'Vínculo órfão do agente removido',
  'agent.credentials_rotated': 'Credenciais do agente trocadas', 'agent.deleted': 'Agente excluído',
  'ai.config_updated': 'Configuração da IA alterada', 'ai.chat': 'Conversa com a IA', 'ai.conversation_viewed': 'Conversa com a IA consultada', 'ai.history_viewed': 'Histórico da IA consultado', 'ai.suspicious_input': 'Mensagem suspeita para a IA',
  'assignment.cancelled': 'Vínculo de jogo cancelado', 'assignment.changed': 'Vínculo de jogo alterado', 'blackout.cancelled': 'Bloqueio de agenda cancelado',
  'capture_device.deleted': 'Capturadora excluída', 'channel.deleted': 'Canal excluído', 'channel.updated': 'Canal alterado',
  'console.cloud_binding_removed': 'Vínculo cloud removido', 'console.cloud_binding_set': 'Vínculo cloud definido', 'console.cloud_orphan_removed': 'Vínculo cloud órfão removido',
  'console.cloud_suspension_released': 'Suspensão cloud liberada', 'console.deleted': 'Console excluído', 'console.detection_approved': 'Detecção de jogo aprovada',
  'console.diagnostics_cancelled': 'Diagnóstico cancelado', 'console.diagnostics_finished': 'Diagnóstico concluído', 'console.diagnostics_queued': 'Diagnóstico pedido',
  'console.multiplayer_gate_enrolled': 'Trava multiplayer cadastrada',
  'console.multiplayer_gate_released': 'Trava multiplayer liberada',
  'console.multiplayer_gate_recovery_requested': 'Recuperação multiplayer solicitada',
  'console.multiplayer_gate_recovery_result': 'Resultado da recuperação multiplayer',
  'console.multiplayer_gate_agent_restart': 'Trava multiplayer após reinício do agente',
  'console.multiplayer_gate_signal': 'Transição da trava multiplayer',
  'console.game_title_saved': 'Título do jogo no console salvo', 'console.launch_script_deleted': 'Roteiro de abertura excluído', 'console.launch_script_saved': 'Roteiro de abertura salvo',
  'console.published': 'Console publicado', 'console.recognition_failed': 'Reconhecimento de jogo falhou', 'console.recognition_released': 'Reconhecimento de jogo liberado',
  'console.released': 'Console liberado', 'console.secondscreen_pair': 'PlayStation App pareado', 'console.status_changed': 'Situação do console alterada', 'console.tests_cleared': 'Testes do console apagados',
  'control_adapter.deleted': 'Adaptador de controle excluído', 'coupon.console_checked': 'Cupom testado em console', 'coupon.deleted': 'Cupom excluído', 'coupon.updated_by_admin': 'Cupom alterado pela equipe',
  'db.connections_released': 'Conexões do banco liberadas', 'feedback.hidden': 'Avaliação ocultada', 'feedback.unhidden': 'Avaliação reexibida',
  'game.deleted': 'Jogo excluído', 'game.license_changed': 'Licença do jogo alterada', 'game.title_catalog_sync': 'Lista de títulos atualizada', 'game.title_catalog_sync_requested': 'Atualização da lista de títulos pedida',
  'incident.opened': 'Incidente aberto', 'incident.resolved': 'Incidente resolvido', 'incident_solution.approved': 'Solução de incidente aprovada',
  'incident_solution.created': 'Solução de incidente criada', 'incident_solution.retired': 'Solução de incidente aposentada',
  'lgpd.deletion_accepted': 'Pedido de exclusão aceito', 'lgpd.deletion_blocked': 'Pedido de exclusão bloqueado', 'lgpd.deletion_completed': 'Exclusão de dados concluída', 'lgpd.export': 'Dados exportados (LGPD)',
  'maintenance.changed': 'Manutenção alterada', 'mfa.disabled': 'Dois fatores desativado', 'mfa.enabled': 'Dois fatores ativado', 'mfa.verification_failed': 'Código de dois fatores recusado',
  'notifications.cleared_by_user': 'Notificações apagadas pelo usuário',
  'owner.agent_assigned': 'Agente definido para proprietário', 'owner.agent_auto_assigned': 'Agente definido automaticamente', 'owner.cloud_binding_approved': 'Vínculo cloud do proprietário aprovado',
  'owner.connection_proposed': 'Conexão proposta', 'owner.console_approved': 'Console de proprietário aprovado', 'owner.console_availability_deleted': 'Disponibilidade removida',
  'owner.console_availability_paused': 'Disponibilidade pausada', 'owner.console_awaiting_capacity': 'Console aguardando vaga', 'owner.console_deleted': 'Console de proprietário excluído',
  'owner.console_edited': 'Console de proprietário editado', 'owner.console_hours_changed': 'Horários do console alterados', 'owner.console_psn_requested': 'Conta PSN pedida',
  'owner.console_rate_change_requested': 'Mudança de preço pedida', 'owner.console_rate_changed': 'Preço do console alterado', 'owner.console_rejected': 'Console de proprietário recusado',
  'owner.console_submitted': 'Console enviado para aprovação', 'owner.console_unpublished': 'Console retirado da venda', 'owner.detection_submitted': 'Detecção de jogo enviada',
  'owner.diagnostics_queued': 'Diagnóstico pedido pelo proprietário', 'owner.game_deleted': 'Jogo do proprietário excluído', 'owner.game_draft_created': 'Rascunho de jogo criado',
  'owner.game_edit_approved': 'Edição de jogo aprovada', 'owner.game_edit_rejected': 'Edição de jogo recusada', 'owner.game_edited': 'Jogo do proprietário editado', 'owner.game_window_deleted': 'Janela de jogo excluída', 'owner.interest': 'Interesse em alugar console', 'owner.network_tested': 'Rede do proprietário testada',
  'payment.approval_date_verified': 'Data de aprovação do pagamento comprovada',
  'owner.payout_delay_changed': 'Prazo de repasse alterado',
  'owner.payout_adjusted': 'Repasse ajustado', 'owner.payout_cancelled': 'Repasse cancelado', 'owner.payout_destination_changed': 'Dados de recebimento alterados',
  'owner.payout_destinations_viewed': 'Dados de recebimento consultados', 'owner.payout_paid': 'Repasse pago', 'owner.psn_account_deleted': 'Conta PSN do proprietário excluída',
  'payment.payout_discount_created': 'Desconto no repasse criado', 'payment.payout_discount_contested': 'Desconto no repasse contestado', 'payment.payout_discount_decided': 'Desconto no repasse decidido', 'payment.payout_discount_applied': 'Desconto aplicado ao repasse', 'payment.payout_discount_settled': 'Devolução manual de valor retido', 'payment.payout_discounts_published': 'Regras de desconto publicadas',
  'owner.settlement_changed': 'Apuração alterada', 'owner.settlement_paid_refund_after': 'Reembolso após repasse pago', 'owner.settlement_rejected': 'Apuração rejeitada',
  'owner.settlement_released': 'Apuração liberada', 'owner.terms_reaccepted': 'Termos do proprietário aceitos de novo', 'package.deleted': 'Pacote de preço excluído',
  'payment.amount_mismatch': 'Valor do pagamento divergente', 'payment.credentials_updated': 'Credenciais de pagamento trocadas', 'payment.duplicate_approved': 'Pagamento aprovado em duplicidade', 'payment.stripe_divergence': 'Divergência na conciliação do Stripe', 'payment.stripe_account_created': 'Conta de recebimento criada no Stripe', 'payment.stripe_link_issued': 'Link de cadastro do Stripe gerado', 'payment.stripe_status_changed': 'Situação do cadastro no Stripe alterada', 'payment.stripe_account_unlinked': 'Cadastro do Stripe desvinculado', 'payment.stripe_transfer_created': 'Transferência Stripe criada', 'payment.stripe_transfer_failed': 'Transferência Stripe recusada', 'payment.stripe_transfer_held': 'Transferência Stripe retida', 'payment.stripe_batch_finished': 'Repasse semanal do Stripe concluído', 'payment.stripe_divergence_resolved': 'Baixa de divergência no Stripe', 'payment.stripe_divergence_reduced': 'Divergência do Stripe reduzida', 'payment.stripe_reversal_created': 'Transferência Stripe revertida', 'payment.stripe_reconciliation_checked': 'Conferência do Stripe consultada', 'payment.stripe_report_viewed': 'Relatório do repasse consultado', 'payment.stripe_debt_created': 'Dívida de repasse no Stripe registrada', 'payment.stripe_debt_offset': 'Dívida de repasse abatida', 'payment.stripe_debt_returned': 'Dívida baixada por reversão no Stripe', 'payment.stripe_reversal_unknown': 'Reversão no Stripe sem resposta', 'payment.stripe_reversal_cancelled': 'Reversão no Stripe cancelada para revisão', 'payment.stripe_refund_after_transfer': 'Estorno após transferência no Stripe', 'payment.stripe_transfer_adopted': 'Transferência Stripe conferida e registrada', 'payment.stripe_transfer_mismatch': 'Transferência Stripe divergente', 'payment.stripe_transfer_unknown': 'Transferência Stripe sem resposta',
  'payment.multiple_provider_approvals': 'Várias aprovações no provedor', 'payment.profile_resolution_required': 'Pagamento aguardando ajuste de perfil',
  'payment.reconciliation_review': 'Pagamento em conferência', 'payment.reversed_active_session': 'Pagamento estornado com sessão ativa', 'payment.test_approval_blocked': 'Aprovação de teste bloqueada',
  'payment_lab.created': 'Simulação de pagamento criada', 'permission_profile.changed': 'Perfil de permissão alterado', 'permission_profile.deleted': 'Perfil de permissão excluído',
  'profile.deadline_activated': 'Prazo de adequação iniciado', 'profile.deadline_expired': 'Prazo de adequação vencido', 'profile.deadline_failed': 'Prazo de adequação falhou',
  'profile.proposed': 'Perfil do console proposto', 'profile.requirement_disabled': 'Exigência de perfil desligada', 'profile.session_interrupted': 'Sessão interrompida pelo perfil',
  'psn.account_changed': 'Conta PSN alterada', 'psn.account_created': 'Conta PSN criada', 'psn.account_operation_recovered': 'Operação da conta PSN retomada',
  'psn.account_disable_requested': 'Desativação de conta PSN solicitada', 'psn.account_owner_moderated': 'Conta PSN de proprietário moderada', 'psn.account_owner_reactivated': 'Conta PSN reativada pelo proprietário', 'psn.app_link.active': 'PlayStation App vinculado', 'psn.app_link.incomplete': 'Vínculo do PlayStation App incompleto',
  'psn.app_link.revoked': 'PlayStation App desvinculado', 'psn.app_link.cleanup_scheduled': 'Apagamento do acesso do PlayStation App agendado', 'psn.app_link.token_removed': 'Acesso do PlayStation App apagado', 'psn.chiaki_credentials_imported': 'Credenciais do Chiaki importadas', 'psn.credentials_pushed': 'Credenciais PSN enviadas ao agente',
  'psn.inventory.game_registered': 'Jogo cadastrado pelo inventário', 'psn.login_linked': 'Login PSN vinculado', 'psn.login_started': 'Login PSN iniciado',
  'psn.owner_agent_assigned': 'Agente da conta PSN definido', 'psn.owner_agent_inherited': 'Agente da conta PSN herdado', 'psn.token_expired': 'Acesso PSN expirado', 'psn.token_validated': 'Acesso PSN conferido',
  'payment.mp_mediation': 'Pagamento em mediação',
  'refund.external_uncertainty_resolved': 'Divergência de reembolso esclarecida',
  'refund.legacy_resolved': 'Reembolso legado conferido', 'reservation.replacement_entry_blocked': 'Entrada na reposição bloqueada',
  'refund.completed': 'Reembolso concluído', 'refund.payment_reversed': 'Pagamento estornado', 'refund.reconciliation_required': 'Reembolso precisa de conferência', 'report.exported': 'Relatório exportado', 'admin.diagnostics_downloaded': 'Diagnóstico baixado',
  'reservation.admin_cancel': 'Reserva cancelada pela equipe', 'reservation.cancellation_requested': 'Cancelamento pedido', 'reservation.cancelled_by_admin': 'Reserva cancelada pela equipe',
  'reservation.hold_created': 'Reserva iniciada', 'reservation.late_payment_reconfirmed': 'Pagamento atrasado reconfirmado', 'reservation.needs_resolution': 'Reserva precisa de resolução', 'reservation.rescheduled': 'Reserva remarcada',
  'admin.preparation_legacy_cleanup_resolved': 'Limpeza legada resolvida pela equipe', 'admin.preparation_unleased_cleanup_resolved': 'Limpeza sem concessão resolvida pela equipe',
  'session.admin_terminated': 'Sessão encerrada pela equipe', 'session.refund_end_scheduled': 'Fim de sessão agendado por reembolso', 'settings.changed': 'Parâmetro alterado', 'spectator.preference': 'Preferência de espectador',
  'streamer.account_released': 'Streamer desvinculado por exclusão de conta',
  'streamer.archived': 'Streamer arquivado', 'streamer.art_downloaded': 'Arte de streamer baixada', 'streamer.commission_changed': 'Comissão alterada', 'streamer.commission_paid_refund_after': 'Reembolso após comissão paga',
  'streamer.commission_released': 'Comissão liberada', 'streamer.commission_auto_released': 'Comissão liberada após análise', 'streamer.commission_calendar_corrected': 'Calendário da retenção corrigido', 'streamer.commission_platform_delay': 'Atraso da plataforma registrado', 'streamer.commission_platform_delay_revoked': 'Registro de atraso revogado', 'streamer.commission_review_notice': 'Aviso de análise de comissão enfileirado', 'streamer.console_checked': 'Streamer testado em console', 'streamer.created': 'Streamer cadastrado', 'streamer.deleted': 'Streamer excluído', 'streamer.email_sent': 'E-mail enviado ao streamer',
  'streamer.fraud_hold_opened': 'Venda retida por suspeita de fraude', 'streamer.fraud_hold_released': 'Retenção por fraude liberada', 'streamer.fraud_hold_confirmed': 'Fraude confirmada na venda', 'streamer.partnership_paused': 'Parceria pausada', 'streamer.partnership_resumed': 'Parceria retomada', 'streamer.partnership_pause_expired': 'Pausa da parceria encerrada pelo prazo', 'streamer.partnership_exit_requested': 'Streamer pediu saída', 'streamer.partnership_termination_requested': 'Encerramento da parceria solicitado', 'streamer.partnership_exit_cancelled': 'Pedido de saída cancelado', 'streamer.partnership_termination_cancelled': 'Encerramento da parceria cancelado', 'streamer.partnership_return_held': 'Retorno da pausa aguardando conferência', 'streamer.partnership_notice_scheduled': 'Data de encerramento definida', 'streamer.partnership_ended': 'Parceria encerrada', 'streamer.partnership_reactivated': 'Parceria reativada',
  'streamer.payout_paid': 'Comissão paga', 'streamer.paused': 'Streamer pausado', 'streamer.pix_changed': 'Pix do streamer alterado', 'streamer.pix_viewed': 'Pix do streamer consultado', 'streamer.resumed': 'Streamer reativado', 'streamer.invite_locked': 'Convite do streamer bloqueado por tentativas', 'streamer.invited': 'Convite do streamer enviado', 'streamer.linked': 'Conta vinculada ao streamer', 'streamer.terms_accepted': 'Termos do streamer aceitos', 'streamer.terms_scheduled': 'Nova versão dos termos do streamer agendada', 'streamer.terms_published_now': 'Termos do streamer com vigência imediata', 'streamer.terms_effective': 'Termos do streamer entraram em vigor', 'streamer.terms_discarded': 'Termos do streamer agendados descartados (outra versão publicada)', 'streamer.unlinked': 'Conta desvinculada do streamer', 'streamer.commission_expired': 'Comissão de streamer expirada', 'streamer.commission_restored': 'Comissão de streamer devolvida', 'streamer.updated': 'Streamer alterado',
  'streamer.application_approved': 'Candidatura de streamer aprovada', 'streamer.application_blocked': 'Nova tentativa de candidatura recusada há pouco', 'streamer.application_quota_full': 'Cota de confirmações de candidatura esgotada', 'streamer.application_rejected': 'Candidatura de streamer recusada', 'streamer.application_duplicate': 'Candidatura marcada como duplicada', 'streamer.application_deleted': 'Candidatura de streamer apagada', 'streamer.applications_purged': 'Candidaturas antigas apagadas', 'streamer.application_restored': 'Candidatura duplicada voltou para Novas', 'streamer.application_reopened': 'Candidatura duplicada reaberta', 'streamer.rejection_reason_created': 'Motivo de recusa cadastrado', 'streamer.rejection_reason_updated': 'Motivo de recusa alterado',
  'support.owner_terms_read': 'Termos consultados pelo suporte', 'support.ticket_hidden_by_user': 'Chamado ocultado pelo usuário',
  'user.adult_confirmed': 'Maioridade confirmada', 'user.terms_accepted': 'Termos aceitos', 'user.booking_blocked': 'Reservas pausadas', 'user.deleted': 'Usuário excluído', 'user.permissions_changed': 'Permissões alteradas',
  'user.suspended': 'Usuário suspenso', 'user.viewed_by_admin': 'Usuário consultado pela equipe',
};

export const AUDIT_TABLES: Record<string, string> = {
  access_records: 'Acessos', account_deletion_outbox: 'Fila de exclusão de contas', ai_conversations: 'Conversas com a IA', ai_messages: 'Mensagens da IA',
  ai_provider_config: 'Configuração da IA', ai_suggestions: 'Sugestões da IA', auth_sessions: 'Sessões de login', blackout_windows: 'Bloqueios de agenda',
  cancellation_requests: 'Pedidos de cancelamento', capture_devices: 'Capturadoras', console_agents: 'Agentes', console_connection_configs: 'Conexão dos consoles',
  console_connection_tests: 'Testes de conexão', console_diagnostic_runs: 'Diagnósticos', console_game_assignments: 'Jogos nos consoles', console_health_samples: 'Saúde dos consoles',
  console_method_changes: 'Mudanças de método', console_operating_hours: 'Horários dos consoles', console_preparations: 'Preparos', console_profiles: 'Perfis de console',
  consoles: 'Consoles', control_adapters: 'Adaptadores de controle', coupon_redemptions: 'Usos de cupom', coupons: 'Cupons', data_subject_requests: 'Solicitações LGPD',
  email_verification_codes: 'Códigos de e-mail', favorites: 'Favoritos', game_genres: 'Gêneros do jogo', game_launch_scripts: 'Roteiros de abertura', game_platforms: 'Plataformas do jogo',
  game_sessions: 'Sessões de jogo', games: 'Jogos', genres: 'Gêneros', global_settings: 'Parâmetros', incident_solutions: 'Soluções de incidente', linked_accounts: 'Contas vinculadas',
  mfa_factors: 'Dois fatores', mfa_recovery_codes: 'Códigos de recuperação', notification_deliveries: 'Entregas de notificação', notification_preferences: 'Preferências de notificação',
  notification_templates: 'Modelos de notificação', notifications: 'Notificações', oauth_states: 'Login social', owner_console_rates: 'Preços do proprietário',
  owner_game_revisions: 'Revisões de jogo', owner_payout_destinations: 'Dados de recebimento', owner_payouts: 'Repasses', owner_settlement_decisions: 'Decisões de repasse',
  owner_settlements: 'Apurações', password_reset_tokens: 'Redefinição de senha', payment_events: 'Eventos de pagamento', payment_provider_config: 'Conta de pagamentos',
  payment_simulations: 'Simulações de pagamento', payments: 'Pagamentos', permission_profiles: 'Perfis de permissão', platforms: 'Plataformas', policy_acceptances: 'Aceites de políticas',
  policy_documents: 'Políticas', price_packages: 'Pacotes de preço', psn_accounts: 'Contas PSN', queue_entries: 'Filas', refunds: 'Reembolsos', remote_play_pairings: 'Pareamentos',
  reservation_holds: 'Reservas provisórias', reservations: 'Reservas', role_assignments: 'Papéis dos usuários', roles: 'Papéis', service_incidents: 'Incidentes',
  session_connections: 'Conexões de sessão', session_events: 'Eventos de sessão', session_feedback: 'Avaliações', streamer_commissions: 'Comissões', streamer_payouts: 'Pagamentos a streamers',
  streamers: 'Streamers', streamer_rejection_reasons: 'Motivos de recusa de streamer', streaming_channels: 'Canais de transmissão', support_attachments: 'Anexos de chamados', support_messages: 'Mensagens de suporte', support_tickets: 'Chamados',
  user_permissions: 'Permissões do usuário', users: 'Usuários', webhook_events: 'Avisos do provedor',
};

/** Eventos de notificação (código do modelo e da entrega). */
const EVENTS: Record<string, string> = {
  cancellation_decided: 'Cancelamento analisado', console_failure: 'Falha no console', console_not_ready: 'Console não ficou pronto', console_reconnected: 'Console reconectado',
  console_reconnecting: 'Reconectando ao console', console_recovery: 'Console recuperado', hold_expired: 'Prazo de pagamento vencido', needs_resolution: 'Reserva em resolução',
  new_login: 'Novo acesso à conta', owner_payout_paid: 'Repasse pago', owner_profile_interrupted: 'Sessão interrompida pelo perfil', owner_review: 'Análise do console',
  owner_sale_completed: 'Venda concluída', password_changed: 'Senha alterada', password_reset: 'Redefinição de senha', payment_approved: 'Pagamento aprovado',
  payment_rejected: 'Pagamento recusado', payout_destination_confirmation: 'Confirmação dos dados de recebimento', profile_adequacy_expired: 'Prazo de adequação vencido',
  profile_rejected: 'Perfil recusado', queue_changed: 'Fila mudou', refund_completed: 'Reembolso concluído', reservation_cancelled: 'Reserva cancelada', schedule_changed: 'Horário mudou',
  session_ended: 'Sessão encerrada', session_ending: 'Sessão perto do fim', streamer_application: 'Nova candidatura de streamer',
  streamer_applications_digest: 'Resumo diário de candidaturas de streamer', support_reply: 'Resposta do suporte', turn_budget_alert: 'Consumo de retransmissão', turn_ready: 'Sua vez chegou',
  verify_email: 'Confirmação de e-mail', wrong_game_ended: 'Encerrada por jogo errado',
};

export const CHANNEL_LABEL: Record<string, string> = { email: 'E-mail', in_app: 'Aviso no site' };
export const DELIVERY_STATUS: Record<string, string> = { pending: 'Pendente', sending: 'Enviando', sent: 'Enviada', failed: 'Falhou', skipped: 'Não enviada' };
export const ADAPTER_METHOD: Record<string, string> = {
  remote_play_native: 'Remote Play nativo',
  remote_play_direct: 'Remote Play direto',
  remote_play_chiaki: 'Remote Play (Chiaki)',
  hdmi_capture: 'Placa de captura HDMI',
  native_remote_play: 'GameBridge Native',
  simulated: 'Simulador',
  unconfigured: 'Não configurado',
  chiaki: 'Remote Play (Chiaki)',
};
export const adapterMethodLabel = (code: string | null | undefined) => (code ? ADAPTER_METHOD[code] ?? code : '—');
export const eventLabel = (code: string) => EVENTS[code] ?? code;
export const auditAction = (code: string) => AUDIT_ACTIONS[code] ?? code;
export const auditTable = (name: string) => AUDIT_TABLES[name] ?? name;

type AuditRow = { action?: unknown; changed_fields?: unknown; old_data?: unknown; new_data?: unknown; details?: unknown };

/** Campos cujo valor não interessa no resumo (o registro completo continua em "Ver detalhes"). */
const NOISE = new Set(['updated_at', 'created_at', 'id']);
const short = (value: unknown) => {
  if (value === null || value === undefined || value === '') return 'vazio';
  if (typeof value === 'boolean') return value ? 'sim' : 'não';
  if (typeof value === 'object') return '…';
  const text = String(value);
  return text.length > 30 ? `${text.slice(0, 29)}…` : text;
};
const object = (value: unknown) => (value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {});

/** A18: uma linha dizendo o que mudou, mesmo quando o evento não traz a lista de campos. */
export function auditChanges(row: AuditRow, fieldLabels: Record<string, string> = {}): string {
  const label = (key: string) => fieldLabels[key] ?? key.replace(/_/g, ' ');
  const before = object(row.old_data), after = object(row.new_data);
  const listed = Array.isArray(row.changed_fields) ? row.changed_fields.map(String).filter((f) => !NOISE.has(f)) : [];
  const fields = listed.length ? listed : Object.keys(after).filter((key) => key in before && !NOISE.has(key) && JSON.stringify(before[key]) !== JSON.stringify(after[key]));
  const join = (parts: string[], total: number) => parts.join('; ') + (total > parts.length ? `; e mais ${total - parts.length}` : '');
  if (fields.length) return join(fields.slice(0, 3).map((key) => (key in before || key in after ? `${label(key)}: ${short(before[key])} → ${short(after[key])}` : label(key))), fields.length);
  if (row.action === 'INSERT') return 'Registro criado';
  if (row.action === 'DELETE') return 'Registro excluído';
  const details = Object.entries(object(row.details)).filter(([, value]) => value !== null && value !== '' && typeof value !== 'object');
  if (details.length) return join(details.slice(0, 3).map(([key, value]) => `${label(key)}: ${short(value)}`), details.length);
  return 'Sem mudança de dados';
}
