"""Card 574: redação do texto de log antes de sair do servidor.

Regra: na dúvida, mascarar. Nome de pessoa escrito solto no meio de uma frase não tem padrão
reconhecível; por isso o pacote continua restrito ao superadmin.
"""
import os
import re

_PEM = re.compile(r'-----BEGIN [A-Z ]+-----.*?(?:-----END [A-Z ]+-----|\Z)', re.S)
MAX_LINE = 2000
# Trecho sem espaço desse tamanho é chave, imagem ou carga bruta. Tirar antes também impede que as
# regras abaixo levem minutos numa linha gigante.
_LONG_RUN = re.compile(r'\S{200,}')
_ENV_SECRET = re.compile(r'SECRET|TOKEN|KEY|PASSWORD|DATABASE_URL|DSN|WEBHOOK', re.I)

_RULES = (
    # Linha de erro do banco que traz o conteúdo do registro.
    (re.compile(r'(?i)(failing row contains)[^\n]*'), r'\1 [dados]'),
    (re.compile(r'(Key \([^)\n]*\)=)\([^\n]*?\)(?= |$)', re.M), r'\1([dados])'),
    # Endereços: levam usuário:senha, token na consulta e domínio de terceiros.
    (re.compile(r'(?i)\b[a-z][a-z0-9+.\-]*://[^\s"\'<>]+'), '[endereço]'),
    # Cabeçalhos: o resto da linha inteiro é segredo.
    (re.compile(r'(?i)((?:set-)?cookie|authorization)(["\']?\s*[:=]\s*)[^\n]+'), r'\1\2[segredo]'),
    (re.compile(r'(?i)\b(bearer|basic)\s+[^\s"\',;]+'), r'\1 [segredo]'),
    (re.compile(r'[^\s@<>"\'=:,;()]+@[^\s@<>"\'=:,;()]+\.[A-Za-z]{2,}'), '[e-mail]'),
)

# rótulo=valor / rótulo: valor. O nome da exceção (KeyError: ...) não é rótulo de segredo.
_LABELED = re.compile(
    r'(?i)(?<![\w\-])([\w\-]*?(?:password|passwd|senha|secret|token|key|chave|npsso|credential|regist|morning|'
    r'pin(?![a-z])|otp|cvv|nickname|online[_\-]?id|username|user(?![a-z])|account|ssid|login|full_?name|nome|pix)'
    r'[\w\-]*)(["\']?\s*(?:[:=]|=>)\s*)'
    r'(b?"[^"\n]*"|b?\'[^\'\n]*\'|[^\s,;&}\]\)]+)')

_UUID = re.compile(r'(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b')

_AFTER_ID = (
    (re.compile(r'\b\d{2}\.?\d{3}\.?\d{3}/\d{4}-?\d{2}\b'), '[documento]'),
    (re.compile(r'\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b'), '[documento]'),
    (re.compile(r'(?<![\w\-])(?:\+?55[\s\-]?)?\(?\d{2}\)?[\s\-]?9\d{4}[\s\-]?\d{4}(?!\d)'), '[telefone]'),
    (re.compile(r'(?i)\b(?:[0-9a-f]{2}[:\-]){5}[0-9a-f]{2}\b'), '[mac]'),
    (re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b'), '[ip]'),
    (re.compile(r'(?i)(?<![\w:])(?:[0-9a-f]{1,4}:){4,7}[0-9a-f]{1,4}(?![\w:])'), '[ip]'),
    (re.compile(r'(?i)(?<![\w:])(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?::(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?(?![\w:])'), '[ip]'),
    (re.compile(r'(?i)([a-z]:[\\/]+Users[\\/]+)[^\\/\s"\']+'), r'\1[usuario]'),
    (re.compile(r'(/home/)[^/\s"\']+'), r'\1[usuario]'),
    # Identificador de conta PSN em base64 (8 bytes).
    (re.compile(r'(?<![\w+/])[A-Za-z0-9+/]{11}=(?![\w=])'), '[segredo]'),
    (re.compile(r'(?i)\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b'), '[segredo]'),
    # Qualquer sequência longa com cara de chave ou token (inclui JWT, NPSSO e chave aleatória).
    (re.compile(r'(?<![\w+/\-])(?=[\w+/\-]*\d)[\w+/\-]{20,}={0,2}'), '[segredo]'),
    (re.compile(r'(?<![\w+/\-])[A-Za-z0-9+/]{32,}={0,2}'), '[segredo]'),
    (re.compile(r'(?<![\d.,])\d{6,}(?!\d)'), '[numero]'),
)


def _labeled(match: re.Match) -> str:
    label, sep, value = match.groups()
    if label.endswith(('Error', 'Exception')) or value.startswith('['):
        return match.group(0)
    return f'{label}{sep}[segredo]'


def known_secrets(extra=()) -> list[str]:
    """Valores que este processo sabe que são segredo: apagados mesmo sem rótulo nem formato."""
    values = {str(v) for k, v in os.environ.items() if _ENV_SECRET.search(k)}
    for url in list(values):
        password = re.match(r'[a-z+]+://[^:/@]*:([^@]+)@', url)
        if password:
            values.add(password.group(1))
    values.update(str(v) for v in extra if v)
    return sorted((v for v in values if len(v) >= 6), key=len, reverse=True)


def _clip(line: str) -> str:
    if len(line) <= MAX_LINE:
        return line
    # Corta num espaço: meio segredo poderia escapar das regras.
    return line[:MAX_LINE].rpartition(' ')[0] + ' [linha cortada]'


class Redactor:
    """Um por pacote: o mesmo identificador vira o mesmo apelido, para dar para seguir o caso."""

    def __init__(self, secrets=()):
        self.secrets = known_secrets(secrets)
        self.ids: dict[str, int] = {}

    def _alias(self, match: re.Match) -> str:
        return f'[id-{self.ids.setdefault(match.group(0).lower(), len(self.ids) + 1)}]'

    def __call__(self, text: str) -> str:
        for value in self.secrets:
            text = text.replace(value, '[segredo]')
        text = _PEM.sub('[chave privada]', text)
        text = _LONG_RUN.sub('[trecho longo]', text)
        text = '\n'.join(_clip(line) for line in text.split('\n'))
        for pattern, mask in _RULES:
            text = pattern.sub(mask, text)
        text = _LABELED.sub(_labeled, text)
        text = _UUID.sub(self._alias, text)
        for pattern, mask in _AFTER_ID:
            text = pattern.sub(mask, text)
        return text
