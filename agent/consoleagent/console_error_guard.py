"""Diagnóstico local do console; nunca recebe declarações do navegador."""
from . import vision
from .screen_guard import classify_screen

ERROR_PHRASES = (
    'ocorreu um erro no uso remoto', 'a conexao com o ps4 foi perdida',
    'a conexao com o ps5 foi perdida', 'nao foi possivel conectar ao ps4',
    'nao foi possivel conectar ao ps5', 'remote play connection lost',
)


def inspect_console(frame, title):
    # Reutiliza a detecção de ausência de imagem do link (media.Frame.ok).
    # Texto ausente em um quadro válido nunca basta para confirmar erro.
    if not frame.ok or frame.image is None:
        return {'result': 'erro_confirmado'}
    try:
        lines = vision.read_text(frame.image)
    except Exception:
        lines = []
    text = vision.normalize(' '.join(lines))
    exact = {vision.normalize(line) for line in lines}
    if exact & {'sem sinal', 'no signal'} or any(p in text for p in ERROR_PHRASES):
        return {'result': 'erro_confirmado'}
    kind = classify_screen(lines, title)
    if kind == 'TELA_DE_SISTEMA':
        return {'result': 'erro_confirmado'}
    if kind == 'JOGO_ESPERADO':
        return {'result': 'ok'}
    image = frame.image.copy()
    image.thumbnail((640, 360))
    return {'result': 'inconclusivo', 'screenshot': vision.png_base64(image)}
