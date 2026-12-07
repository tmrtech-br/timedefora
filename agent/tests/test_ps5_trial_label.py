"""Rótulo Avaliação cortado: somente strings e imagens sintéticas."""
import pytest

from consoleagent import vision
from consoleagent.presence import Presence
from consoleagent.standard_flow import PS5FlowError
from test_ps5_launch import PS5, capture, run, synthetic_control_reference


TARGET = "Tom Clancy's Rainbow Six Siege"
FOCUSES = [
    'tom clancy s rainbow six siegezll vati lad',
    'tom clancy s rainbow six siegeill vati lad',
]
LINES = [
    'tom clancy s rainbow six siegez l vati 3a8',
    'tom clancy s rainbow six siegeb l vati 3a8',
]
CORRUPTED_FOCUS = 'tom clancy s rainbow six siegel t vah ad'
CORRUPTED_LINES = [
    'tom clancy s rainbow six siege ta vahe31a8',
    'tom clancy s rainbow six vahe31a8',
]

UNMARKED_FOCUS = 'tom clancy s rainbow six siege9 vali 3ad'


@pytest.mark.parametrize('suffix', ['siegeq vali 3a6', 'siegeq vail 3a6',
                                    'siegeq xyz 3a6', 'siegeq'])
def test_four_word_home_prefix_ignores_label_spelling(monkeypatch, suffix):
    line = 'tom clancy s rainbow six ' + suffix
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    for focus, reading in ((UNMARKED_FOCUS, line), (line, UNMARKED_FOCUS)):
        assert vision.ps5_screen(capture(8), focus, [reading]) == 'home'
        assert not vision.ps5_title_matches(focus, TARGET)


@pytest.mark.parametrize('focus,line', [
    ('synthetic galactic adventure deluxe xyz', 'synthetic galactic adventure deluxe abc'),
    ('one two three four xyz', 'one two three four abc'),
])
def test_exactly_four_initial_words_allow_home_only(monkeypatch, focus, line):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, [line]) == 'home'
    assert not vision.ps5_title_matches(focus, line)


@pytest.mark.parametrize('focus,line', [
    ('tom clancy s division vali 3ad', UNMARKED_FOCUS),
    ('synthetic galactic adventure expedition vali', 'synthetic galactic adventure racing vali'),
    ('one two three four xyz', 'one two three five abc'),
    ('one two', 'one two three four'),
    ('', UNMARKED_FOCUS),
])
def test_fewer_than_four_initial_words_keep_unknown_titles_other(monkeypatch, focus, line):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, [line]) == 'other'


@pytest.mark.parametrize('marker,expected', [('vati', 'home'), ('vah', 'home'),
                                             ('avaliacao', 'home'), ('vali', 'other'),
                                             ('xyz', 'other')])
def test_three_word_prefix_keeps_existing_marker_requirement(monkeypatch, marker, expected):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), 'one two three aaa ' + marker,
                             ['one two three bbb ' + marker]) == expected


def test_unmarked_home_navigates_row_without_sending_cross(monkeypatch):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', UNMARKED_FOCUS])
    original = ps5.ocr
    ps5.ocr = lambda image: ['Jogos', 'Mídia', 'tom clancy s rainbow six siegeq vali 3a6'] if (
        image.size == (1280, 720) and ps5.kind == 'home' and ps5.focus == 2) else original(image)
    with pytest.raises(PS5FlowError, match='não encontrado na fileira da tela inicial'):
        run(monkeypatch, ps5, target=TARGET)
    assert ps5.focus == len(ps5.row) - 1
    assert 'dpad_right' in ps5.calls
    assert not ps5.cross_names


@pytest.mark.parametrize('missing', ['tabs', 'outline', 'tiles', 'image'])
def test_unmarked_prefix_still_requires_home_geometry(monkeypatch, missing):
    from PIL import ImageDraw
    monkeypatch.setattr(vision, 'read_text',
                        lambda image: [] if missing == 'tabs' else ['Jogos', 'Mídia'])
    image = capture(8)
    draw = ImageDraw.Draw(image)
    if missing == 'outline':
        draw.rectangle((100, 70, 235, 210), fill=0)
    if missing == 'tiles':
        draw.rectangle((240, 85, 800, 155), fill=0)
    assert vision.ps5_screen(None if missing == 'image' else image, UNMARKED_FOCUS,
                             ['tom clancy s rainbow six siegeq vali 3a6']) == 'other'


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
@pytest.mark.parametrize('in_focus', [False, True])
def test_unmarked_prefix_never_overrides_home_blocks(monkeypatch, warning, in_focus):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    focus = UNMARKED_FOCUS + (' ' + warning if in_focus else '')
    lines = ['tom clancy s rainbow six siegeq vali 3a6']
    if not in_focus:
        lines.append(warning)
    assert vision.ps5_screen(capture(8), focus, lines) == 'other'

STRUCTURAL_PAIRS = [
    (CORRUPTED_FOCUS, line) for line in CORRUPTED_LINES
] + [
    ('tom clancy s rainbow six siegez vah ad', 'tom clancy s rainbow six vah 3a8'),
    ('tom clancy s rainbow six siege i vati ad', 'tom clancy s rainbow six siege lu vati ad'),
    ('tom clancy s rainbow six siegebv vati 3a8', CORRUPTED_FOCUS),
    ('tom clancy s rainbow six siege avaliacao', CORRUPTED_FOCUS),
    ('tom clancy s rainbow six siege q vahb7 xy', 'tom clancy s rainbow six vati9'),
    ('synthetic galactic adventure part 7z vah ad',
     'synthetic galactic adventure part 7 ta vati 3a8'),
]


@pytest.mark.parametrize('focus,line', STRUCTURAL_PAIRS)
def test_structural_trial_family_agrees_only_on_home(monkeypatch, focus, line):
    assert vision._ps5_home_title_agrees(focus, line)
    assert vision._ps5_home_title_agrees(line, focus)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, [line]) == 'home'
    for reading in (focus, line):
        assert not vision.ps5_title_matches(reading, TARGET)


@pytest.mark.parametrize('focus,line', [
    (CORRUPTED_FOCUS, 'tom clancy s rainbow six extraction'),
    ('tom clancy s rainbow six siege vah ad', 'tom clancy s rainbow six extraction vati ad'),
    ('tom clancy s rainbow six siege deluxe vah ad',
     'tom clancy s rainbow six siege ultimate vah 3a8'),
    ('tom clancy s rainbow six siege 2 vah ad', 'tom clancy s rainbow six vah ad'),
    ('tom clancy s rainbow six siege 2 vah ad', 'tom clancy s rainbow six siege 3 vah ad'),
    ('one two three four vah ad', 'one two three four vati ad'),
    ('extraordinary galactic adventure vah ad', 'extraordinary galactic adventure vati ad'),
    ('tom clancy s rainbow six siege vah outra', 'tom clancy s rainbow six vati ad'),
    ('tom clancy s rainbow six siege vah ad 2', 'tom clancy s rainbow six vati ad'),
    ('tom clancy s rainbow six siege vahhhhhhhh', 'tom clancy s rainbow six vati ad'),
])
def test_structural_trial_family_rejects_ambiguous_bases_and_markers(focus, line):
    assert not vision._ps5_home_title_agrees(focus, line)
    assert not vision._ps5_home_title_agrees(line, focus)


@pytest.mark.parametrize('suffix', ['avaliacao', 'avalia', 'aval 0 1', 'vah ad'])
def test_single_trial_marker_requires_exact_home_base_without_authorizing_x(suffix):
    base = 'synthetic galactic adventure deluxe'
    labeled = base + ' ' + suffix
    assert vision._ps5_home_title_agrees(base, labeled)
    assert vision._ps5_home_title_agrees(labeled, base)
    for other in (base + ' plus', 'synthetic galactic adventure ultimate'):
        assert not vision._ps5_home_title_agrees(other, labeled)
        assert not vision._ps5_home_title_agrees(labeled, other)
    assert not vision.ps5_title_matches(labeled, base)
    assert not vision.ps5_title_matches(base, labeled)


@pytest.mark.parametrize('line', CORRUPTED_LINES)
def test_corrupted_trial_label_recognizes_home_without_authorizing_x(monkeypatch, line):
    assert vision._ps5_home_title_agrees(CORRUPTED_FOCUS, line)
    assert vision._ps5_home_title_agrees(line, CORRUPTED_FOCUS)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), CORRUPTED_FOCUS, [line]) == 'home'
    for focus in (CORRUPTED_FOCUS, line):
        assert not vision.ps5_title_matches(focus, TARGET)
        assert not vision.ps5_title_matches(focus, "Tom Clancy's Rainbow Six")


@pytest.mark.parametrize('name,line', [
    ('fifa 23l t vah ad', 'fifa 24 ta vahe31a8'),
    ('jogol t vah ad', 'jogo vahe31a8'),
    # Comprimento e quantidade de palavras são limites independentes.
    ('one two three four fivel t vah ad', 'one two three four vahe31a8'),
    ('extraordinary galactic adventurel t vah ad', 'extraordinary galactic adventure vahe31a8'),
    ('tom clancy s rainbow six siege 2l t vah ad', 'tom clancy s rainbow six siege 3 ta vahe31a8'),
    ('tom clancy s rainbow six siege 2l t vah ad', 'tom clancy s rainbow six vahe31a8'),
    ('tom clancy s rainbow six siege deluxel t vah ad',
     'tom clancy s rainbow six siege ultimate ta vahe31a8'),
    (CORRUPTED_FOCUS, 'tom clancy s rainbow six extraction ta vahe31a8'),
])
def test_corrupted_trial_label_keeps_short_titles_numbers_and_subtitles_distinct(name, line):
    assert not vision._ps5_home_title_agrees(name, line)
    assert not vision._ps5_home_title_agrees(line, name)


@pytest.mark.parametrize('line', CORRUPTED_LINES)
def test_corrupted_trial_label_exhausts_row_with_game_not_found(monkeypatch, line):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', CORRUPTED_FOCUS])
    original = ps5.ocr
    ps5.ocr = lambda image: ['Jogos', 'Mídia', line] if (
        image.size == (1280, 720) and ps5.kind == 'home' and ps5.focus == 2) else original(image)
    with pytest.raises(PS5FlowError, match='não encontrado na fileira da tela inicial'):
        run(monkeypatch, ps5, target=TARGET)
    assert ps5.focus == len(ps5.row) - 1
    assert 'dpad_right' in ps5.calls
    assert not ps5.cross_names


@pytest.mark.parametrize('focus', FOCUSES)
@pytest.mark.parametrize('line', LINES)
def test_trial_label_ocr_agrees_and_recognizes_home(monkeypatch, focus, line):
    assert vision._ps5_home_title_agrees(focus, line)
    assert vision._ps5_home_title_agrees(line, focus)
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, ['Jogos', 'Mídia', line]) == 'home'


@pytest.mark.parametrize('focus', FOCUSES + LINES)
def test_trial_focus_matches_only_exact_registered_title(focus):
    assert vision.ps5_title_matches(focus, TARGET)
    for other in ['Gran Turismo 7', TARGET + ' 2', TARGET + ' X', TARGET + ' Deluxe',
                  "Tom Clancy's Rainbow Six Extraction", "Tom Clancy's Rainbow Six"]:
        assert not vision.ps5_title_matches(focus, other)


@pytest.mark.parametrize('name,line', [
    (FOCUSES[0], LINES[0].replace('siege', 'siege 2')),
    (FOCUSES[0].replace('siege', 'siege 2'), LINES[0].replace('siege', 'siege 3')),
    (FOCUSES[0], LINES[0].replace('siege', 'siege extraction')),
    (FOCUSES[0].replace('siege', 'siege deluxe'), LINES[0].replace('siege', 'siege ultimate')),
    ('synthetic galactic adventure part 7', 'synthetic galactic adventure part 8'),
    ('jogozll vati lad', 'jogob l vati 3a8'),
])
def test_shared_prefix_does_not_hide_other_title(name, line):
    assert not vision._ps5_home_title_agrees(name, line)
    assert not vision._ps5_home_title_agrees(line, name)
    assert not vision.ps5_title_matches(name, line)


@pytest.mark.parametrize('name,line', [
    ('synthetic galactic adventure deluxe', 'synthetic galactic adventure deluxe plus'),
    ('synthetic galactic adventure part ii', 'synthetic galactic adventure part iii'),
    ('synthetic galactic adventure deluxe', 'synthetic galactic adventure delux'),
    ('synthetic galactic adventure expedition', 'synthetic galactic adventure expeditio'),
    ('synthetic galactic adventure expedition', 'synthetic galactic adventure expeditiom'),
])
def test_legacy_home_tail_tolerance_never_authorizes_title(name, line):
    # A home já aceitava estes pares; identificação para X segue estrita.
    assert vision._ps5_home_title_agrees(name, line)
    assert vision._ps5_home_title_agrees(line, name)
    assert not vision.ps5_title_matches(name, line)
    assert not vision.ps5_title_matches(line, name)


@pytest.mark.parametrize('suffix', ['zll vati outra', 'zll vati lad 2', ' deluxe', ' 2'])
def test_unrecognized_or_extended_suffix_never_authorizes_input(suffix):
    assert not vision.ps5_title_matches(vision.normalize(TARGET) + suffix, TARGET)


@pytest.mark.parametrize('target', [TARGET, 'Gran Turismo 7', TARGET + ' 2', TARGET + ' Deluxe'])
def test_open_sends_cross_only_for_exact_base_title(monkeypatch, target):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', FOCUSES[0]])
    original = ps5.ocr
    ps5.ocr = lambda image: ['Jogos', 'Mídia', LINES[0]] if (
        image.size == (1280, 720) and ps5.kind == 'home' and ps5.focus == 2) else original(image)
    ps5.read = lambda: Presence(True, ps5.running, TARGET if ps5.running else '')
    if target == TARGET:
        assert run(monkeypatch, ps5, target=target).title_name == TARGET
        assert ps5.cross_names == [FOCUSES[0]]
    else:
        with pytest.raises(PS5FlowError, match='não encontrado'):
            run(monkeypatch, ps5, target=target)
        assert not ps5.cross_names
