-- E-mails no celular com tema escuro: os fundos claros escureciam porque o aplicativo troca as cores.
-- 1) Modelos que eram só um trecho de HTML passam a usar o documento padrão (mesmo da 030).
-- ATENÇÃO: o texto dos modelos é preenchido com chaves ({nome}); não pode haver CSS com chaves (<style>).
-- 2) Todos declaram que são claros (color-scheme) e repetem os fundos como imagem (gradiente de uma cor),
--    que os aplicativos que invertem cores não alteram. Não há garantia em todos os aplicativos.
update public.notification_templates
   set body_html = $header$<!doctype html>
<html lang="pt-BR">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background-color:#f1edf9;color:#23163c;font-family:Arial,Helvetica,sans-serif">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#f1edf9">
    <tr><td align="center" style="padding:24px 12px">
      <!--[if mso]><table role="presentation" width="560" cellspacing="0" cellpadding="0"><tr><td><![endif]-->
      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:560px;background-color:#fff;border:1px solid #dfd5f1;border-radius:20px;border-collapse:separate">
        <tr><td bgcolor="#22123d" style="padding:26px;border-radius:19px 19px 0 0;background-color:#22123d;background-image:linear-gradient(120deg,#22123d 15%,#50248b 100%);color:#ffffff">
          <p style="margin:0 0 14px;color:#e7c7ff;font-size:14px;font-weight:bold;letter-spacing:1px">TIME DE FORA</p>
          <h1 style="margin:0;font-size:26px;line-height:1.2">$header$
       || replace(replace(replace(subject, '&', '&amp;'), '<', '&lt;'), '>', '&gt;')
       || $middle$</h1>
        </td></tr>
        <tr><td style="padding:24px 26px;color:#23163c;font-size:16px;line-height:1.6;overflow-wrap:anywhere">$middle$
       || body_html
       || $footer$</td></tr>
        <tr><td style="padding:16px 26px;border-top:1px solid #efe7f9;color:#58436e;font-size:13px;line-height:1.5">Mensagem automática da equipe Time de Fora.</td></tr>
      </table>
      <!--[if mso]></td></tr></table><![endif]-->
    </td></tr>
  </table>
</body>
</html>$footer$
 where channel = 'email'
   and coalesce(body_html, '') <> ''
   and body_html not ilike '<!doctype%'
   and body_html not ilike '<html%';

update public.notification_templates
   set body_html = regexp_replace(
         replace(
           replace(
             replace(body_html, '<meta charset="utf-8">',
               '<meta charset="utf-8"><meta name="color-scheme" content="light only"><meta name="supported-color-schemes" content="light only">'),
             '<html lang="pt-BR">', '<html lang="pt-BR" style="color-scheme:light only">'),
           'bgcolor="#efe4ff" style="', 'bgcolor="#efe4ff" style="background-image:linear-gradient(#efe4ff,#efe4ff);'),
         'background-color:(#ffffff|#fff|#f1edf9|#f5effc|#eef8f1|#6525ad)([;"])',
         'background-color:\1;background-image:linear-gradient(\1,\1)\2', 'g')
 where channel = 'email'
   and body_html ilike '<!doctype%'
   and body_html not like '%name="color-scheme"%';
