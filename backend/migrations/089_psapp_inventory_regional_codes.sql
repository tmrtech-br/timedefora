-- MEL-0074 P4. SOMENTE PREPARADA: não aplicar nesta entrega.
-- Aceita os mesmos prefixos regionais já normalizados pelo ConsoleAgent.
-- Nenhum código é associado a um jogo sem mapeamento exato aprovado.
-- Reversão: retornar o código; preservar snapshots e a restrição ampliada.
do $$
declare code_constraint record;
begin
    -- A 084 deixou este CHECK com nome gerado pelo PostgreSQL. Localizar pela
    -- expressão evita depender da numeração dos outros CHECKs da tabela.
    for code_constraint in
        select conname from pg_constraint
        where conrelid='public.psapp_inventory_snapshots'::regclass
          and contype='c' and pg_get_constraintdef(oid) like '%array_to_string(codes%'
    loop
        execute format('alter table public.psapp_inventory_snapshots drop constraint %I', code_constraint.conname);
    end loop;
end $$;
alter table public.psapp_inventory_snapshots add constraint psapp_inventory_codes_ck
    check (cardinality(codes)=0 or array_to_string(codes,',') ~
        '^(PPSA|CUSA|PCJS|PLJS|PLAS|PCAS|ELJM|ELAS)[0-9]{5}(,(PPSA|CUSA|PCJS|PLJS|PLAS|PCAS|ELJM|ELAS)[0-9]{5})*$');
