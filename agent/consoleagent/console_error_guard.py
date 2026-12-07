"""Diagnóstico local do console; nunca recebe declarações do navegador."""
from . import vision
from .screen_guard import classify_screen

ERROR_PHRASES = (
    'ocorreu um erro no uso remoto', 'a conexao com o ps4 foi perdida',
    'a conexao com o ps5 foi perdida', 'nao foi possivel conectar ao ps4',
    'nao foi possivel conectar ao ps5', 'remote play connection lost',
)

# Avisos truncados pelo OCR justificam suporte, mas nunca pausa. Evita
# enviar capturas de gameplay/loading apenas porque o titulo nao apareceu.
SUSPECT_PHRASES = (
    'conecte um controle', 'nao e possivel usar esse recurso',
    'ocorreu um erro no uso', 'a conexao com o ps4', 'a conexao com o ps5',
    'nao foi possivel conectar ao ps4', 'nao foi possivel conectar ao ps5',
    'remote play connection',
)


def inspect_console(frame, title):
    # Captura local indisponivel e preto/loading nao provam falha do console.
    if not frame.ok or frame.image is None:
        return {'result': 'inconclusivo'}
    try:
        lines = vision.read_text(frame.image)
    except Exception:
        return {'result': 'inconclusivo'}
    text = vision.normalize(' '.join(lines))
    exact = {vision.normalize(line) for line in lines}
    if exact & {'sem sinal', 'no signal'} or any(p in text for p in ERROR_PHRASES):
        return {'result': 'erro_confirmado'}
    kind = classify_screen(lines, title)
    if kind == 'TELA_DE_SISTEMA':
        return {'result': 'erro_confirmado'}
    if any(phrase in text for phrase in SUSPECT_PHRASES):
        image = frame.image.copy()
        image.thumbnail((640, 360))
        return {'result': 'inconclusivo', 'screenshot': vision.png_base64(image)}
    # Aqui "ok" significa imagem valida sem assinatura de erro; nao atesta
    # titulo/perfil. classify_screen continua conservador para proteger midia.
    return {'result': 'ok'}
