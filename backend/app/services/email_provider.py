"""Provedores de e-mail transacional (adaptador). dev grava em dev_mailbox (nunca usar em produção)."""
import base64
import smtplib
from email.message import EmailMessage

import httpx

from ..config import settings
from ..core.db import get_pool


class EmailSendError(Exception):
    def __init__(self, message: str, smtp_code: int | None = None, recipient_refused: bool = False):
        super().__init__(message)
        self.smtp_code = smtp_code
        self.recipient_refused = recipient_refused   # recusa no RCPT: o problema é o endereço, não a conta


def send_email(to: str, subject: str, text: str, html: str, *, idempotency_key: str | None = None,
               attachments: list[tuple[str, bytes, str]] | None = None) -> str | None:
    """`attachments`: (nome do arquivo, conteúdo, tipo MIME)."""
    provider = settings.email_provider
    if provider == 'dev':
        if attachments:
            text += '\n\n[anexos: ' + ', '.join(name for name, _, _ in attachments) + ']'
        with get_pool().connection() as c:
            row = c.execute('insert into dev_mailbox(to_address, subject, body_text, body_html) values (%s,%s,%s,%s) returning id',
                            (to, subject, text, html)).fetchone()
        return f"dev-{row['id']}"
    if provider == 'smtp':
        if not settings.smtp_host:
            raise EmailSendError('SMTP_HOST não configurado')
        msg = EmailMessage()
        msg['From'], msg['To'], msg['Subject'] = settings.email_from, to, subject
        msg.set_content(text)
        msg.add_alternative(html, subtype='html')
        for name, content, mime in attachments or ():
            maintype, subtype = mime.split('/', 1)
            msg.add_attachment(content, maintype=maintype, subtype=subtype, filename=name)
        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as s:
                s.starttls()
                if settings.smtp_user:
                    s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            # Só o código numérico: a resposta do servidor pode repetir o endereço do destinatário.
            refused = isinstance(e, smtplib.SMTPRecipientsRefused)
            # SMTPRecipientsRefused não tem smtp_code: {endereço: (código, resposta)}; enviamos a um só destinatário.
            code = next((c for c, _ in e.recipients.values()), None) if refused else getattr(e, 'smtp_code', None)
            raise EmailSendError(f'SMTP: {e.__class__.__name__}' + (f' {code}' if code else ''),
                                 smtp_code=code, recipient_refused=refused)
        return None
    if provider == 'resend':
        if not settings.resend_api_key:
            raise EmailSendError('RESEND_API_KEY não configurada')
        headers = {'Authorization': f'Bearer {settings.resend_api_key}'}
        if idempotency_key:
            headers['Idempotency-Key'] = idempotency_key
        try:
            r = httpx.post('https://api.resend.com/emails', timeout=15,
                           headers=headers,
                           json={'from': settings.email_from, 'to': [to], 'subject': subject, 'text': text, 'html': html,
                                 **({'attachments': [{'filename': name, 'content': base64.b64encode(content).decode()}
                                                     for name, content, _ in attachments]} if attachments else {})})
        except httpx.HTTPError as e:
            raise EmailSendError(f'Resend: {e.__class__.__name__}')
        if r.status_code >= 300:
            raise EmailSendError(f'Resend HTTP {r.status_code}')
        return r.json().get('id')
    raise EmailSendError(f'Provedor de e-mail desconhecido: {provider}')
