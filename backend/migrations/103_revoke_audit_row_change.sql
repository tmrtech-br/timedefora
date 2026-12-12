-- SEC-297: triggers existentes continuam executando como o dono da funcao.
-- Nao altera owner, corpo, triggers nem grants privados do role da aplicacao.
revoke execute on function public.audit_row_change() from public;

do $$
declare v_role text;
begin
  foreach v_role in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = v_role) then
      execute format('revoke execute on function public.audit_row_change() from %I', v_role);
    end if;
  end loop;
end $$;

-- Rollback (manual, restaura o acesso publico anterior):
-- GRANT EXECUTE ON FUNCTION public.audit_row_change() TO PUBLIC;
-- Nao e necessario recriar triggers ou alterar o owner.
