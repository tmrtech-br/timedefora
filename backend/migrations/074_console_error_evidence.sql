-- BUG-0042: capturas do agente exclusivas da equipe, com TTL absoluto.
alter table public.support_attachments
    add column if not exists staff_only boolean not null default false,
    add column if not exists expires_at timestamptz;
insert into public.global_settings(key,value)
    values ('console_error_guard_enabled','false') on conflict do nothing;
insert into public.notification_templates(code,channel,subject,body_text)
    values ('staff_console_diagnostic','in_app','Diagnóstico inconclusivo do console',
            'O agente não confirmou falha na tela. O tempo não foi pausado por este diagnóstico. Avalie a captura privada no chamado e investigue a falha local com o jogador. A imagem expira em 24 horas.')
    on conflict (code,channel) do nothing;
