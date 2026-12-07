-- BUG-0075: apenas o nome já sanitizado na descoberta; identidades seguem privadas.
-- Registros anteriores permanecem com nome nulo. Não há backfill de identificadores.
alter table public.ps5_console_selections
    add column if not exists display_name varchar(80);
