-- Melhora o layout do e-mail de análise de alteração de jogo do proprietário e preenche entregas já enfileiradas.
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
          <h1 style="margin:0;font-size:26px;line-height:1.2">Alteração do jogo {resultado}</h1>
        </td></tr>
        <tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">
          <p style="margin:0 0 14px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>Jogo</strong><br>{jogo}</p>
          <p style="margin:0 0 14px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>Console</strong><br>{console}</p>
          <p style="margin:0 0 14px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>Resultado</strong><br>{resultado} — {quando} (horário de Brasília)</p>
          <p style="margin:0 0 18px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>{rotulo_motivo}</strong><br>{motivo}</p>
          <p style="margin:0 0 18px">{proximos_passos}</p>
          <a href="{link}" style="display:inline-block;padding:12px 16px;border:1px solid #6525ad;border-radius:8px;background-color:#6525ad;background-image:linear-gradient(#6525ad,#6525ad);color:#ffffff;font-weight:bold;text-decoration:none">Abrir no Time de Fora</a>
        </td></tr>
        <tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;font-size:13px;line-height:1.5">Mensagem automática da equipe Time de Fora.</td></tr>
      </table>
      <!--[if mso]></td></tr></table><![endif]-->
    </td></tr>
  </table>
</body>
</html>$html$,
       body_text = E'Alteração do jogo {jogo}: {resultado}\nConsole: {console}\nAnálise: {quando} (horário de Brasília)\n{rotulo_motivo}: {motivo}\n\n{proximos_passos}\n\nAbrir no Time de Fora: {link}'
 where code = 'owner_game_review'
   and channel = 'email'
   and updated_by is null;

update public.notification_deliveries
   set payload = jsonb_build_object(
         'console', 'Console cadastrado',
         'quando', to_char(created_at at time zone 'America/Fortaleza', 'DD/MM/YYYY "às" HH24:MI'),
         'rotulo_motivo', case when payload->>'resultado' = 'aprovada' then 'Situação' else 'Motivo da recusa' end,
         'motivo', case
           when payload->>'resultado' = 'aprovada' then 'Alteração aplicada ao cadastro do jogo.'
           else coalesce(nullif(payload->>'mensagem', ''), 'Consulte os detalhes no portal do proprietário.')
         end,
         'proximos_passos', case
           when payload->>'resultado' = 'aprovada'
             then 'A alteração foi aplicada e já está valendo no catálogo. Acompanhe seus jogos no portal do proprietário.'
           else 'O cadastro aprovado continua valendo. Você pode ajustar a proposta e reenviar para análise no portal do proprietário.'
         end
       ) || payload
 where template_code = 'owner_game_review'
   and channel = 'email'
   and status in ('pending', 'failed', 'sending');
