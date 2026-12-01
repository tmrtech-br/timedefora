-- Resultado do último teste de conexão informado pelo cliente na reserva (referência para o suporte; não é prova e não altera reembolso).
alter table reservations
    add column if not exists client_network_test jsonb;
