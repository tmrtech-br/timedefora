-- MEL-0049: rollback lógico de novas liberações. NÃO remove dados nem altera reservas.
-- Exige execução pelo coordenador autorizado após decisão operacional e verificação de sessões.
begin;
set local lock_timeout = '2s';
insert into public.global_settings(key,value) values
 ('multiplayer_enabled','false'::jsonb), ('multiplayer_test_users','[]'::jsonb)
on conflict (key) do update set value=excluded.value, updated_at=now();
commit;
