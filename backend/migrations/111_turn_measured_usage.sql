-- Card 422: uso do relé medido pela Cloudflare e texto do aviso ao admin.
-- Aplicar (com autorização do owner) antes de configurar a chave de leitura.
set local lock_timeout = '3s';
alter table public.turn_usage add column if not exists measured_bytes bigint check (measured_bytes >= 0);
alter table public.turn_usage add column if not exists measured_at timestamptz;

insert into public.notification_templates (code, channel, subject, body_text) values
  ('turn_budget_alert', 'in_app', '[timedefora] Relé de vídeo: {situacao}', '{detalhe} Veja no painel: {link}'),
  ('turn_budget_alert', 'email', '[timedefora] Relé de vídeo: {situacao}', '{detalhe} Veja no painel: {link}')
on conflict (code, channel) do nothing;

update public.notification_templates
   set body_html = '<div style="font-family:Arial,sans-serif;background:#f1edf9;color:#23163c;padding:24px">'
     || '<h1 style="color:#6525ad;font-size:22px;margin:0 0 16px">Time de Fora</h1>'
     || '<p style="font-size:16px;line-height:1.5">{detalhe}</p>'
     || '<p><a href="{link}" style="color:#6525ad;font-weight:bold">Abrir o painel</a></p></div>'
 where code = 'turn_budget_alert' and channel = 'email' and body_html is null;
