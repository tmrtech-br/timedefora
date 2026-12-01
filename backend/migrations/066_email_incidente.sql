-- Melhora o layout do e-mail de incidente para a equipe sem alterar modelos editados no painel.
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
          <h1 style="margin:0;font-size:26px;line-height:1.2">Incidente no console</h1>
        </td></tr>
        <tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">
          <p style="margin:0 0 14px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>Incidente</strong><br>{incidente}</p>
          <p style="margin:0 0 18px;padding:12px 14px;border-left:3px solid #ad76e7;background-color:#f5effc;background-image:linear-gradient(#f5effc,#f5effc)"><strong>Detalhes</strong><br>{detalhe}</p>
          <p style="margin:0 0 18px">Veja e defina a compensação no painel.</p>
          <a href="{link}" style="display:inline-block;padding:12px 16px;border:1px solid #6525ad;border-radius:8px;background-color:#6525ad;background-image:linear-gradient(#6525ad,#6525ad);color:#ffffff;font-weight:bold;text-decoration:none">Abrir no Time de Fora</a>
        </td></tr>
        <tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;font-size:13px;line-height:1.5">Mensagem automática da equipe Time de Fora.</td></tr>
      </table>
      <!--[if mso]></td></tr></table><![endif]-->
    </td></tr>
  </table>
</body>
</html>$html$,
       body_text = E'Incidente: {incidente}\nDetalhes: {detalhe}\n\nVeja e defina a compensação no painel: {link}'
 where code = 'staff_incident'
   and channel = 'email'
   and updated_by is null;
