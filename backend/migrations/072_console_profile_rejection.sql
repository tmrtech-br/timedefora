-- MEL-0045: recusa da proposta; não altera prazos, versões ou materiais.
-- Depende somente da 070_console_profiles.sql e de suas antecessoras.
-- Pode ser reaplicada sem apagar os metadados de recusas existentes.
alter table public.console_profiles
    drop constraint if exists console_profiles_state_check,
    drop constraint if exists console_profile_rejection_ck,
    add constraint console_profiles_state_check check
        (state in ('proposto','recusado','aprovado_para_teste','verificado','habilitado','suspenso','retirado')),
    add column if not exists rejection_reason text,
    add column if not exists rejected_by uuid references public.users(id),
    add column if not exists rejected_at timestamptz,
    add constraint console_profile_rejection_ck check (
        (rejection_reason is null and rejected_by is null and rejected_at is null and state<>'recusado') or
        (rejection_reason is not null and length(btrim(rejection_reason)) between 10 and 1000
         and rejected_by is not null and rejected_at is not null));

insert into public.notification_templates(code,channel,subject,body_text)
values ('profile_rejected','in_app','Proposta de perfil recusada (versão {versao})',
        'Motivo da recusa: {motivo}. Ajuste o perfil e envie uma nova proposta no portal do proprietário.'),
       ('profile_rejected','email','Proposta de perfil recusada (versão {versao})',
        'Motivo da recusa: {motivo}. Ajuste o perfil e envie uma nova proposta: {link}')
on conflict(code,channel) do nothing;

-- Template visual (também usado pelo seed).
update public.notification_templates
   set body_html = $html$<!doctype html>
<html lang="pt-BR" style="color-scheme:light only">
<head><meta charset="utf-8"><meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background-color:#f1edf9;background-image:linear-gradient(#f1edf9,#f1edf9);color:#23163c;font-family:Arial,Helvetica,sans-serif">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f1edf9;background-image:linear-gradient(#f1edf9,#f1edf9)">
    <tr><td align="center" style="padding:24px 12px">
      <!--[if mso]><table role="presentation" width="560" cellspacing="0" cellpadding="0"><tr><td><![endif]-->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background-color:#fff;background-image:linear-gradient(#fff,#fff);border:1px solid #dfd5f1;border-radius:20px;border-collapse:separate">
        <tr><td bgcolor="#22123d" style="padding:26px;border-radius:19px 19px 0 0;background-color:#22123d;background-image:linear-gradient(120deg,#22123d 15%,#50248b 100%);color:#ffffff">
          <p style="margin:0 0 14px;color:#e7c7ff;font-size:14px;font-weight:bold;letter-spacing:1px">TIME DE FORA</p>
          <h1 style="margin:0;font-size:26px;line-height:1.2">Proposta de perfil recusada</h1>
        </td></tr>
        <tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">
          <p style="margin:0 0 14px">A equipe recusou sua proposta de perfil, versão {versao}.</p>
          <p style="margin:0 0 18px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;white-space:pre-wrap;overflow-wrap:anywhere"><strong>Motivo da recusa</strong><br>{motivo}</p>
          <p style="margin:0 0 18px">Ajuste o perfil e envie uma nova proposta no portal do proprietário.</p>
          <a href="{link}" style="display:inline-block;padding:12px 16px;border:1px solid #6525ad;border-radius:8px;background-color:#6525ad;background-image:linear-gradient(#6525ad,#6525ad);color:#ffffff;font-weight:bold;text-decoration:none">Abrir no Time de Fora</a>
        </td></tr>
        <tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;font-size:13px;line-height:1.5">Mensagem automática da equipe Time de Fora.</td></tr>
      </table>
      <!--[if mso]></td></tr></table><![endif]-->
    </td></tr>
  </table>
</body>
</html>$html$,
       body_text = E'Proposta de perfil recusada (versão {versao})\nMotivo da recusa: {motivo}\n\nAjuste o perfil e envie uma nova proposta: {link}'
 where code = 'profile_rejected'
   and channel = 'email'
   and updated_by is null;

