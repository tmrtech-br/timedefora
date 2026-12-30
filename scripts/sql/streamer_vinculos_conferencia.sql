-- Card 597 S1: conferência dos vínculos de streamer. SOMENTE LEITURA; rode ANTES da migração 142.
-- Mostra quem seria o recebedor de cada cadastro pela regra de hoje e o que a migração fará com ele.
-- Uso: psql "$DATABASE_URL" -f scripts/sql/streamer_vinculos_conferencia.sql
-- Contém nome e e-mail: não publique a saída.
begin transaction read only;

with wanted as (
  select s.id, s.name, s.status, s.email, s.owner_user_id, coalesce(s.owner_user_id, (select u.id from public.users u
      where lower(u.email) = lower(s.email) and u.email_verified_at is not null and u.status <> 'deleted' limit 1)) user_id
  from public.streamers s
)
select w.name as cadastro, w.status as situacao, w.email as email_do_cadastro,
       u.username as recebedor, u.email as email_do_recebedor,
       u.status as situacao_da_conta, u.email_verified_at is not null as email_confirmado,
       w.owner_user_id is not null and exists (select 1 from public.users x where lower(x.email) = lower(w.email)
           and x.id <> w.owner_user_id) as email_do_cadastro_e_de_outra_conta,
       case when w.owner_user_id is not null then 'conta de proprietario' when w.user_id is not null then 'e-mail'
            else '-' end as origem,
       case
         when w.user_id is null then 'SEM CONTA: fica sem vinculo'
         when u.deleted_at is not null or u.status = 'deleted' then 'CONTA EXCLUIDA: fica sem vinculo'
         when exists (select 1 from public.role_assignments ra join public.roles r on r.id = ra.role_id
                      where ra.user_id = w.user_id and ra.revoked_at is null
                        and r.code in ('operator', 'admin', 'superadmin')) then 'EQUIPE: fica sem vinculo'
         when w.status <> 'archived' and (select count(*) from wanted o
                      where o.user_id = w.user_id and o.status <> 'archived') > 1
              then 'CONFLITO (mesma conta em varios cadastros): fica sem vinculo'
         else 'VINCULA'
       end as o_que_a_migracao_faz,
       coalesce((select sum(c.amount_cents) from public.streamer_commissions c
                 where c.streamer_id = w.id and c.status = 'eligible'), 0) / 100.0 as comissao_liberada_reais,
       coalesce((select sum(c.amount_cents) from public.streamer_commissions c
                 where c.streamer_id = w.id and c.status = 'held'), 0) / 100.0 as comissao_retida_reais
from wanted w left join public.users u on u.id = w.user_id
order by o_que_a_migracao_faz, cadastro;

rollback;
