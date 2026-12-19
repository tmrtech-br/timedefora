-- Card 401: rede de segurança em nível de role para conexões presas em "idle in transaction".
--
-- A aplicação já aplica idle_in_transaction_session_timeout=60s e lock_timeout por transação (SET LOCAL em tx()).
-- Este valor da role cobre o que o SET LOCAL não alcança: a janela entre o BEGIN e o primeiro SELECT de tx(),
-- transações abertas por outros caminhos (scripts, jobs) e qualquer cliente que use esta role. É maior que o
-- limite por transação para não interferir nele. Vale para NOVAS sessões da role que roda as migrations.
-- ATENÇÃO: o ALTER ROLE é do cluster inteiro (todos os bancos onde a role conecta), não só deste banco.
-- lock_timeout NÃO é fixado na role: as próprias migrations esperam locks legitimamente.
do $$
begin
    execute format('alter role %I set idle_in_transaction_session_timeout = %L', current_user, '300000');
exception when others then
    -- Qualquer falha (permissão, role gerenciada pelo provedor, etc.) não pode derrubar o deploy.
    raise notice 'ALTER ROLE não aplicado (%); aplique manualmente: alter role % set idle_in_transaction_session_timeout=300000',
        sqlerrm, current_user;
end
$$;
