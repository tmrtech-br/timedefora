"""Leitura da tela do console para os roteiros de abertura (no estilo das bibliotecas de teste de interface).

- Texto: OCR nativo do Windows (Windows.Media.Ocr, pacotes "winrt-*"). Sem os pacotes, os passos de texto
  falham com uma mensagem clara (os passos por imagem continuam funcionando).
- Imagem: procura uma imagem de referência (recorte salvo da própria tela do console) por correlação
  normalizada (numpy). Funciona em tons de cinza e tolera pequenas mudanças de brilho.
"""
from __future__ import annotations

import base64
import io
import re
import unicodedata
from dataclasses import dataclass

MATCH_THRESHOLD = 0.82          # correlação mínima para considerar a imagem de referência "na tela"
WORK_WIDTH = 640                # a busca por imagem roda numa cópia reduzida da tela (rápido)
PS4_HOME_BLOCKED = ('fechar', 'close', 'excluir', 'delete', 'sair', 'log out', 'selecionar usuario',
                    'selecao de usuario', 'selecione um usuario', 'quem esta usando este controle',
                    'switch user', 'seja bem vindo', 'welcome', 'sera fechado', 'will be closed',
                    'conecte um controle', 'controle sem fio', 'connect a wireless controller',
                    'nao e possivel usar esse recurso', 'uso remoto')


class VisionUnavailable(Exception):
    pass


def normalize(text: str) -> str:
    """Minúsculas, sem acentos e só letras/números separados por um espaço (para comparar textos do OCR)."""
    t = unicodedata.normalize('NFKD', text or '')
    t = ''.join(c for c in t if not unicodedata.combining(c)).casefold()
    return ' '.join(re.sub(r'[^0-9a-z]+', ' ', t).split())


def ps4_home_screen(focus: str, lines: list[str], *, anchor=False) -> bool:
    """Assinatura conservadora do menu PS4; ausência/ambiguidade nunca autoriza toque.

    O nome vem do recorte do ícone em foco. Novidades usa a assinatura do
    feed (não tem texto de ação); ícones de jogo ainda exigem a ação visível.
    Não usa presença PSN
    sozinha: ela também informa o jogo enquanto o jogador está no menu.
    """
    name = normalize(focus)
    text = {normalize(line) for line in lines}
    if not name or name not in text:
        return False
    if anchor and name not in {'novidades', 'what s new', 'playstation store'}:
        return False
    if any(word in line for line in text for word in PS4_HOME_BLOCKED):
        return False
    if name == 'novidades':
        # OCR real pt-BR: a âncora tem seta para baixo, sem "Iniciar". O feed
        # pode estar parcialmente carregado: na captura real só o convite de
        # postagem e Store (ícone vizinho) eram legíveis, além de Novidades.
        feed = {'o que voce anda fazendo', 'tendencias', 'jogadores que voce talvez conheca'} & text
        if len(feed) >= 2 or ('o que voce anda fazendo' in feed and text & {'store', 'playstation store'}):
            return True
    return bool(text & {'iniciar', 'start', 'visao geral', 'overview'})


PS5_FOCUS_REGION = (230 / 1280, 160 / 720, 830 / 1280, 200 / 720)
# Ícones também animam em repouso. A prova mede só contornos do título;
# a fileira inteira participa do reconhecimento, nunca da prova de movimento.
PS5_CONTROL_REGION = PS5_FOCUS_REGION
PS5_HOME_BLOCKED = PS4_HOME_BLOCKED + (
    'configuracoes', 'settings', 'aviso', 'warning', 'centro de controle',
    'central de controle',
    'control center', 'erro', 'error', 'atencao', 'attention', 'confirmar',
    'confirm', 'cancelar', 'cancel', 'desligar', 'turn off', 'modo de repouso',
)
# Apps conhecidos no fim da fileira de Jogos; reconhecer permite só navegar.
PS5_ROW_END_APPS = frozenset({
    'galeria de midia', 'media gallery', 'share factory studio', 'sharefactory studio',
    'remote play', 'biblioteca de jogos', 'game library',
})


def ps5_remote_connection_notice(focus: str, lines: list[str]) -> bool:
    """Reconhece somente o toast de conexão, sem autorizar qualquer entrada."""
    for start in range(len(lines)):
        for end in (start + 1, start + 2):
            notice = ' '.join(lines[start:end]).strip()
            if not re.fullmatch(r'[\w-]{1,32}\s+se conectou pelo uso\s+remoto\.?', notice, re.IGNORECASE):
                continue
            remaining = normalize(' '.join([focus, *lines[:start], *lines[end:]]))
            return not any(word in remaining for word in PS5_HOME_BLOCKED)
    return False


# Palavras de alerta que também aparecem em falas e tutoriais de jogos ("Tá vendo o aviso?").
# Num diálogo de sistema elas ficam em linha curta (título); em frase longa são texto do jogo.
PS5_NARRATIVE_WORDS = ('aviso', 'warning', 'erro', 'error', 'atencao', 'attention')
PS5_NARRATIVE_MAX_WORDS = 4


def ps5_mask_narrative_words(lines: list[str]) -> list[str]:
    """Tira as palavras de alerta ambíguas das linhas longas; linhas curtas (títulos de diálogo) ficam intactas."""
    pattern = re.compile(r'(?<!\w)(?:' + '|'.join(PS5_NARRATIVE_WORDS) + r')(?!\w)')
    out = []
    for line in lines:
        norm = normalize(line)
        if len(norm.split()) > PS5_NARRATIVE_MAX_WORDS and pattern.search(norm):
            line = pattern.sub(' ', norm)
        out.append(line)
    return out


def asks_ps_button_text(text: str) -> bool:
    """Só a frase do aviso: pedir o botão PS E dizer que é para o controle. Palavras soltas não valem."""
    if not text:
        return False
    asks = re.search(r'\b(pressione|aperte|press)( o| no| the)? (botao ps|ps button)\b', text)
    return bool(asks and re.search(r'\b(controle|controller|assumir)\b', text))


def asks_ps_button_lines(lines: list[str]) -> bool:
    """Mesma detecção de `asks_ps_button` sobre linhas já lidas por OCR."""
    if not lines:
        return False
    return asks_ps_button_text(normalize(' '.join(lines)))


def asks_ps_button(image) -> bool:
    """Detecta em imagem o aviso pedindo o botão PS para assumir o controle."""
    if image is None:
        return False
    try:
        return asks_ps_button_lines(read_text(image))
    except Exception:
        return False


def ps5_cloud_without_connection_notice(lines: list[str]) -> list[str]:
    """Remove só frases completas do aviso, para observação passiva pós-abertura.

    Não usar na navegação: o toast nunca constitui autorização de entrada.
    Aceita uma quebra de linha do OCR e não apaga contexto na mesma linha.
    """
    remaining = []
    index = 0
    while index < len(lines):
        for count in (1, 2):
            notice = ' '.join(lines[index:index + count]).strip()
            if re.fullmatch(
                    r'(?:Uso remoto conectado|[\w-]{1,32}\s+se conectou pelo uso\s+remoto)\.?',
                    notice, re.IGNORECASE):
                index += count
                break
        else:
            remaining.append(lines[index])
            index += 1
    return remaining


def crop_region(image, region):
    w, h = image.size
    return image.crop(tuple(int(v * size) for v, size in zip(region, (w, h, w, h))))


def focused_name(image, platform: str) -> str:
    """Somente título do ícone; regiões conhecidas, nunca nome de perfil."""
    region = {'PS4': (0.33, 0.47, 0.98, 0.60), 'PS5': PS5_FOCUS_REGION}.get(platform)
    if region is None or image is None:
        return ''
    crop = crop_region(image, region)
    one = ' '.join(read_text(crop)).strip()
    if platform != 'PS5':
        return one
    # A faixa é quase toda vazia: título curto se perde (card 520). A leitura ampliada
    # só vale se a original veio vazia ou sem o começo; o rótulo de avaliação foi medido em 1x.
    two = ' '.join(read_text(crop.resize((crop.width * 2, crop.height * 2)))).strip()
    return two if not one or two.endswith(one) else one


def _ps5_trial_base(value: str) -> str:
    """Remove somente assinaturas conhecidas do rótulo final, já normalizado.

    O separador | pode se fundir ao nome como zll/ill/z l/b l. Não aplica
    fuzzy ao título: um sufixo desconhecido permanece e impede a igualdade.
    Exige uma base longa para não interpretar títulos curtos como rótulos.
    """
    suffix = r'(?:(?:zll|ill) vati lad|(?:z|b) l vati 3a8)$'
    base = re.sub(suffix, '', value).rstrip()
    if len(base) >= 24 and len(base.split()) >= 4:
        return base
    return value


def _ps5_home_trial_base(value: str) -> str | None:
    """Família do rótulo final, exclusivamente para concordância da home.

    O marcador vah/vati pode carregar até cinco caracteres e uma cauda
    curta. Até duas palavras de 1–2 letras antes dele representam ruído
    do separador; até três traços z/l/i/b/v podem se fundir ao título.
    Dígitos da base nunca são removidos como ruído do separador.
    """
    marker = re.search(
        r'(?: [a-z]{1,2}){0,2} (?:avaliacao|avalia|aval 0 1|(?:vah|vati)[a-z0-9]{0,5}'
        r'(?: [a-z0-9]{1,3})?)$', value)
    if marker is None:
        return None
    return re.sub(r'[zlibv]{1,3}$', '', value[:marker.start()]).rstrip()


def _ps5_home_title_agrees(name: str, line: str) -> bool:
    """Concordância entre OCRs da home; nunca autoriza abrir um título.

    O degradê pode cortar/corromper o final. Exige prefixo longo idêntico,
    comprimentos próximos; números lidos nas duas versões devem coincidir.
    Títulos curtos exigem igualdade. Ruído só no final não identifica um jogo.
    """
    if name == line:
        return bool(name)
    # Concordância adicional do rótulo; sem ela, manter a calibração anterior.
    name_base = _ps5_home_trial_base(name)
    line_base = _ps5_home_trial_base(line)
    if name_base is not None or line_base is not None:
        if name_base is None or line_base is None:
            # Um marcador isolado exige a mesma base exata no outro OCR.
            return (name_base == line if name_base is not None else line_base == name)
        # Só truncamento entre palavras de até cinco letras (+ espaço),
        # mantendo a tolerância curta do final sem absorver outro subtítulo.
        short_base, long_base = sorted((name_base, line_base), key=len)
        return (len(short_base) >= 24 and len(short_base.split()) >= 4
                and len(long_base) - len(short_base) <= 6
                and (short_base == long_base or long_base.startswith(short_base + ' '))
                and re.findall(r'\d+', name_base) == re.findall(r'\d+', line_base))
    from difflib import SequenceMatcher
    short, long = sorted((name, line), key=len)
    # Duas leituras do mesmo título curto podem divergir numa letra interna
    # (captura #355: Fortnite / Foftnite). Só classifica a home; abas e toda
    # a geometria continuam obrigatórias. ps5_title_matches não usa isto.
    if (8 <= len(name) == len(line) <= 15 and name[:2] == line[:2]
            and name[-2:] == line[-2:]
            and sum(a != b for a, b in zip(name, line)) == 1
            and all(a == b or a.isalpha() and b.isalpha() for a, b in zip(name, line))):
        return True
    if len(short) < 16 or len(short) < .70 * len(long):
        return False
    name_numbers, line_numbers = re.findall(r'\d+', name), re.findall(r'\d+', line)
    if name_numbers and line_numbers and name_numbers != line_numbers:
        return False
    prefix = 0
    for a, b in zip(short, long):
        if a != b:
            break
        prefix += 1
    if prefix < max(12, .75 * len(short)):
        return False
    return long.startswith(short) or SequenceMatcher(None, name, line).ratio() >= .90


def ps5_home_screen(image, focus: str, lines: list[str]) -> bool:
    """Assinatura conservadora do PS5 em Jogos: abas, seleção ampliada e fileira.

    Exige OCR espacial das abas e título abaixo da fileira. A geometria foi
    calibrada em 720p; layouts diferentes ficam inconclusivos. Avisos têm
    precedência mesmo se o menu continuar visível atrás deles.
    """
    import numpy as np
    name = normalize(focus)
    text = {normalize(line) for line in lines}
    # O rótulo de avaliação corrompe o restante do título de formas abertas.
    # Quatro palavras iniciais iguais permitem navegar sem ler o rótulo.
    # Com três, preserva a exigência anterior de marcador reconhecido.
    # Abas, contorno, fileira e ausência de avisos continuam obrigatórios;
    # somente ps5_title_matches autoriza abrir/fechar o título.
    title_prefix = name.split()[:4]
    title_agrees = len(title_prefix) == 4 and any(
        line.split()[:4] == title_prefix for line in text)
    prefix = name.split()[:3]
    trial_prefix = len(prefix) == 3 and any(
        line.split()[:3] == prefix
        and re.search(r'\b(?:vati|vah|avalia|aval 0 1)', name + ' ' + line)
        for line in text)
    if image is None or not name or not (
            title_agrees or trial_prefix
            or any(_ps5_home_title_agrees(name, line) for line in text)):
        return False
    if any(word in ' '.join((*text, name)) for word in PS5_HOME_BLOCKED):
        return False
    tabs = {normalize(line) for line in read_text(crop_region(
        image, (45 / 1280, 25 / 720, 265 / 1280, 65 / 720)))}
    if not ({'jogos', 'midia'} <= tabs or {'games', 'media'} <= tabs):
        return False
    pixels = np.asarray(image.convert('L').resize((1280, 720)), dtype=float)
    # Contorno vertical dos dois lados da seleção ampliada (~120 px).
    # No meio da fileira há pelo menos quatro ícones menores à direita.
    for left, right in ((109, 116), (226, 233)):
        edge = abs(pixels[105:175, left:right] - pixels[105:175, left - 2:right - 2])
        if float(edge.mean(axis=0).max()) < 8:
            return False
    for top, bottom in ((79, 85), (196, 203)):
        edge = abs(pixels[top:bottom, 135:205] - pixels[top - 2:bottom - 2, 135:205])
        if float(edge.mean(axis=1).max()) < 8:
            return False
    tiles = [pixels[90:150, x:x + 60] for x in (240, 316, 392, 468, 544, 620, 696)]
    if sum(float(tile.std()) >= 10 for tile in tiles) >= 4:
        return True
    # Galeria → Share Factory → Remote Play → Biblioteca deixam de três a
    # zero itens à direita. Só esses apps admitem a assinatura do fim:
    # ambos os ícones anteriores visíveis (um parcial na borda esquerda).
    # Abas, título, seleção e bloqueios acima continuam obrigatórios.
    return name in PS5_ROW_END_APPS and all(
        float(pixels[90:150, left:right].std()) >= 10
        for left, right in ((0, 25), (33, 93)))


def ps5_screen(image, focus: str, lines: list[str]) -> str:
    """Central tem precedência sobre a fileira visível atrás dela; outra tela não autoriza entrada.

    A barra não tem rótulo textual permanente. Compara oito ícones em posições
    conhecidas com o asset aprovado de ícones de sistema, sem conteúdo de usuário.
    Seis precisam coincidir; seleção/dots podem alterar até dois ícones.
    """
    if image is None:
        return 'other'
    import numpy as np
    from PIL import Image
    from pathlib import Path
    text = normalize(' '.join(lines))
    warnings = PS4_HOME_BLOCKED + ('aviso', 'warning', 'erro', 'error', 'confirmar', 'confirm', 'cancelar', 'cancel')
    if any(word in text for word in warnings):
        return 'other'
    bar = np.asarray(image.convert('L').resize((1280, 720)).crop((250, 655, 820, 705)), dtype=float)
    with Image.open(Path(__file__).with_name('assets') / 'ps5_control_icons.png') as reference:
        template = np.asarray(reference, dtype=float)
    matches = 0
    for x in range(0, 570, 75):
        a, b = bar[:, x:x + 40].ravel(), template[:, x:x + 40].ravel()
        a, b = a - a.mean(), b - b.mean()
        norm = float(np.linalg.norm(a) * np.linalg.norm(b))
        matches += norm > 0 and float(np.dot(a, b) / norm) >= .85
    if matches >= 6:
        return 'control'
    return 'home' if ps5_home_screen(image, focus, lines) else 'other'


def ps5_close_focused(image) -> bool:
    """OCR dentro do único destaque de borda fina e preenchimento em degradê.

    As bordas são procuradas na imagem inteira, sem presumir qual item está
    selecionado. Exige contraste com o painel, menu conhecido e seleção única.
    """
    import numpy as np
    if image is None:
        return False
    actions = {normalize(line) for line in read_text(image)}
    if len(actions & {'excluir', 'procurar atualizacao', 'gerenciar conteudo de jogo'}) < 2:
        return False
    img = image.convert('L').resize((1280, 720))
    pixels = np.asarray(img, dtype=float)
    # Bordas reais ~120–135, fundo ~23–29 e preenchimento ~37–62.
    # A janela tolera pequenos buracos de recompressão; texto branco não
    # constitui uma borda horizontal contínua de pelo menos 160 pixels.
    bands = []
    for y in range(8, 704):
        # A recompressão pode escurecer parte da borda até ~40. Exigir
        # contraste vertical local preserva a linha fina sem confundi-la
        # com o preenchimento em degradê ou com o painel inteiro.
        adjacent = np.minimum(pixels[y - 2], pixels[y + 2])
        border = (pixels[y] >= 40) & (pixels[y] <= 185) & (pixels[y] - adjacent >= 12)
        solid = np.convolve(border.astype(float), np.ones(7) / 7, mode='same') >= .8
        edges = np.diff(np.r_[False, solid, False].astype(int))
        for left, right in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
            if not 160 <= right - left <= 750:
                continue
            for band in reversed(bands):
                if y - band[3] > 2:
                    continue
                if abs(left - band[0]) <= 8 and abs(right - band[2]) <= 8:
                    band[3] = y + 1
                    break
            else:
                bands.append([int(left), y, int(right), y + 1])
    selections = []
    for i, upper in enumerate(bands):
        if upper[3] - upper[1] > 6:
            continue
        for lower in bands[i + 1:]:
            if lower[3] - lower[1] > 6 or not 24 <= lower[3] - upper[1] <= 85:
                continue
            if abs(upper[0] - lower[0]) > 12 or abs(upper[2] - lower[2]) > 12:
                continue
            left, right = max(upper[0], lower[0]), min(upper[2], lower[2])
            fill = pixels[upper[3] + 2:lower[1] - 2, left + 6:right - 6]
            panel = pixels[lower[3] + 3:lower[3] + 15, left + 6:right - 6]
            if not fill.size or not panel.size:
                continue
            background, shade = float(np.median(panel)), float(np.median(fill))
            if not (15 <= background <= 45 and 32 <= shade <= 100 and shade >= background + 7):
                continue
            if np.mean(fill >= background + 5) < .70:
                continue
            box = (left, upper[1], right, lower[3])
            # Ecos a poucos pixels da mesma borda são uma só seleção.
            # Retângulos de itens distintos continuam separados.
            for index, previous in enumerate(selections):
                if all(abs(a - b) <= tolerance for a, b, tolerance in zip(box, previous, (12, 8, 12, 8))):
                    selections[index] = (min(left, previous[0]), min(upper[1], previous[1]),
                                         max(right, previous[2]), max(lower[3], previous[3]))
                    break
            else:
                selections.append(box)
    if len(selections) != 1:
        return False
    return [normalize(line) for line in read_text(img.crop(selections[0]))] == ['fechar jogo']


def ps5_title_matches(focus: str, wanted: str) -> bool:
    """Título inteiro, sem fuzzy: tolera marcas e o rótulo OCR medido.

    O alvo cadastrado nunca é truncado. A tolerância da home a rótulos
    legíveis/cortados não amplia esta autorização de fechar/abrir jogos.
    """
    def title(value):
        return normalize(value.replace('®', '').replace('™', '').replace('@', ''))
    actual, target = title(focus), title(wanted)
    return bool(target) and (actual == target or _ps5_trial_base(actual) == target)


def contains_text(screen_text: str, wanted: str) -> bool:
    """O texto procurado aparece na tela? Tolera erros pequenos do OCR (letra trocada, espaço a mais)."""
    w, s = normalize(wanted), normalize(screen_text)
    if not w:
        return False
    if w in s or w.replace(' ', '') in s.replace(' ', ''):
        return True
    # Tolerância só nas letras: números (Far Cry 4 x Far Cry 5) precisam ser iguais.
    from difflib import SequenceMatcher
    wanted_words, words = w.split(), s.split()
    n = len(wanted_words)
    for i in range(len(words) - n + 1):
        window = words[i:i + n]
        if any(a != b for a, b in zip(window, wanted_words) if any(c.isdigit() for c in a + b)):
            continue
        if SequenceMatcher(None, ' '.join(window), w).ratio() >= 0.85:
            return True
    return False


def ps5_game_title_matches(lines: list[str], wanted: str) -> bool:
    """OCR dentro do jogo: poucas letras ausentes; não serve para autorizar X.

    Menus podem omitir o número da edição. Número presente divergente recusa.
    Não aceita palavras curtas soltas ou extensões de outra edição do título.
    """
    from difflib import SequenceMatcher
    target = normalize(wanted)
    if target and any(normalize(line) == target for line in lines):
        return True
    letters = re.sub(r'\d', '', target).strip()
    if len(letters.replace(' ', '')) < 8:
        return False
    for line in lines:
        value = normalize(line)
        digits = re.findall(r'\d+', value)
        if digits and digits != re.findall(r'\d+', target):
            continue
        value = re.sub(r'\d', '', value).strip()
        # Somente supressões pequenas; evita aceitar sufixos Prologue/Deluxe.
        a, b = value.replace(' ', ''), letters.replace(' ', '')
        if 0 <= len(b) - len(a) <= 2 and SequenceMatcher(None, a, b).ratio() >= 0.88:
            return True
    return False


# ---------------------------------------------------------------- OCR
_engine = None


def _ocr_engine():
    global _engine
    if _engine is not None:
        return _engine
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.media.ocr import OcrEngine
    except ImportError as e:
        raise VisionUnavailable('Leitura de texto indisponível neste agente: instale os pacotes do OCR do Windows '
                                '(pip install -r requirements.txt no agente).') from e
    engine = None
    for tag in ('pt-BR', 'pt', 'en-US'):
        try:
            lang = Language(tag)
            if OcrEngine.is_language_supported(lang):
                engine = OcrEngine.try_create_from_language(lang)
                if engine:
                    break
        except Exception:
            continue
    engine = engine or OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise VisionUnavailable('O Windows deste agente não tem idioma de OCR instalado (Configurações > Idioma > '
                                'Português (Brasil) > Reconhecimento óptico de caracteres).')
    _engine = engine
    return engine


def read_text(image) -> list[str]:
    """Linhas de texto na imagem (PIL). Levanta VisionUnavailable se o OCR não estiver disponível."""
    import asyncio
    engine = _ocr_engine()
    from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.storage.streams import DataWriter
    img = image.convert('RGBA')
    # O OCR do Windows perde palavras em telas de 720p ("Far Cry 5" lido como "Far 5"): ampliada 3× lê certo.
    scale = 3 if img.width <= 1280 else 2 if img.width <= 1920 else 1
    if scale > 1:
        img = img.resize((img.width * scale, img.height * scale))
    writer = DataWriter()
    writer.write_bytes(img.tobytes())
    bitmap = SoftwareBitmap.create_copy_from_buffer(writer.detach_buffer(), BitmapPixelFormat.RGBA8, img.width, img.height,
                                                     BitmapAlphaMode.PREMULTIPLIED)

    async def run():
        return await engine.recognize_async(bitmap)

    result = asyncio.run(run())
    return [line.text for line in result.lines]


# ---------------------------------------------------------------- imagem de referência
@dataclass
class Reference:
    name: str
    pixels: object             # numpy float32 em tons de cinza
    source_width: int          # largura da tela de onde o recorte saiu (para ajustar a escala)


def decode_reference(name: str, data: dict) -> Reference:
    import numpy as np
    from PIL import Image
    raw = base64.b64decode(str(data.get('png') or ''))
    img = Image.open(io.BytesIO(raw)).convert('L')
    return Reference(name, np.asarray(img, dtype='float32'), int(data.get('width') or 1280))


def _shrink(arr, factor: float):
    import numpy as np
    from PIL import Image
    if abs(factor - 1.0) < 0.01:
        return arr
    h, w = arr.shape
    img = Image.fromarray(np.clip(arr, 0, 255).astype('uint8'), 'L')
    return np.asarray(img.resize((max(1, round(w * factor)), max(1, round(h * factor)))), dtype='float32')


def match_score(screen_image, ref: Reference) -> float:
    """Maior correlação (0–1) da referência em qualquer ponto da tela."""
    import numpy as np
    screen = np.asarray(screen_image.convert('L'), dtype='float32')
    # mesma escala da tela em que o recorte foi feito, depois reduz tudo para a largura de trabalho
    tpl = _shrink(ref.pixels, screen.shape[1] / max(1, ref.source_width))
    k = min(1.0, WORK_WIDTH / screen.shape[1])
    s, t = _shrink(screen, k), _shrink(tpl, k)
    H, W = s.shape
    h, w = t.shape
    if h < 4 or w < 4 or h > H or w > W:
        return 0.0
    t0 = t - t.mean()
    tnorm = float(np.sqrt((t0 * t0).sum()))
    if tnorm < 1e-3:
        return 0.0                                          # recorte uniforme não identifica nada
    from numpy.fft import irfft2, rfft2
    corr = irfft2(rfft2(s) * rfft2(t0[::-1, ::-1], s.shape), s.shape)[h - 1:H, w - 1:W]
    ii = np.pad(s, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    ii2 = np.pad(s * s, ((1, 0), (1, 0))).cumsum(0).cumsum(1)

    def window(a):
        return a[h:, w:] - a[:-h, w:] - a[h:, :-w] + a[:-h, :-w]

    total, total2 = window(ii), window(ii2)
    var = np.clip(total2 - total * total / (h * w), 0, None)
    denom = np.sqrt(var) * tnorm
    ncc = np.where(denom > 1e-3, corr / np.maximum(denom, 1e-3), 0.0)
    return float(np.clip(ncc.max(), 0, 1))


def png_base64(image) -> str:
    buf = io.BytesIO()
    image.save(buf, format='PNG', optimize=True)
    return base64.b64encode(buf.getvalue()).decode('ascii')
