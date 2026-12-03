"""BUG-0064: prefixo com rótulo libera navegação, nunca a tecla X."""
import pytest

from consoleagent import vision
from consoleagent.standard_flow import PS5FlowError
from test_ps5_launch import PS5, capture, run, synthetic_control_reference


FOCUS = 'tom clancy s rainbow vati 3ad'
LINE = 'tom clancy s rainbow six siegez vatia3a8'
TARGET = "Tom Clancy's Rainbow Six Siege"


@pytest.mark.parametrize('focus,line', [
    (FOCUS, LINE), (LINE, FOCUS),
    ('one two three vati 3ad', 'one two three completely different'),
    ('one two three completely different', 'one two three vah999'),
    ('one two three avaliação', 'one two three different'),
    ('one two three avaliaXYZ', 'one two three different'),
])
def test_trial_prefix_recognizes_home(monkeypatch, focus, line):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, [line]) == 'home'
    assert not vision.ps5_title_matches(focus, TARGET)


@pytest.mark.parametrize('focus,line', [
    ('one two vati 3ad', 'one two three vati 3ad'),
    ('one two third vati 3ad', 'one two three vati 3ad'),
    ('one two three', 'one two three completely different'),
    ('one two three innovation', 'one two three completely different'),
    ('zero one two three vati', 'one two three vati'),
])
def test_insufficient_prefix_or_missing_marker_stays_other(monkeypatch, focus, line):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), focus, [line]) == 'other'


@pytest.mark.parametrize('warning', vision.PS5_HOME_BLOCKED)
def test_trial_prefix_keeps_blocking_notices(monkeypatch, warning):
    monkeypatch.setattr(vision, 'read_text', lambda image: ['Jogos', 'Mídia'])
    assert vision.ps5_screen(capture(8), FOCUS, [LINE, warning]) == 'other'


@pytest.mark.parametrize('kind', ['no_tabs', 'no_selection', 'no_row'])
def test_trial_prefix_still_requires_home_geometry(monkeypatch, kind):
    monkeypatch.setattr(vision, 'read_text', lambda image:
                        [] if kind == 'no_tabs' else ['Jogos', 'Mídia'])
    image = capture(8)
    if kind == 'no_selection':
        image.paste(0, (100, 75, 235, 205))
    elif kind == 'no_row':
        image.paste(0, (240, 75, 850, 160))
    assert vision.ps5_screen(image, FOCUS, [LINE]) == 'other'


@pytest.mark.parametrize('focus,line', [(FOCUS, LINE), (LINE, FOCUS)])
def test_trial_prefix_navigates_without_authorizing_cross(monkeypatch, focus, line):
    ps5 = PS5(row=['PlayStation Plus', 'PlayStation Store', focus])
    original = ps5.ocr
    ps5.ocr = lambda image: ['Jogos', 'Mídia', line] if (
        image.size == (1280, 720) and ps5.kind == 'home' and ps5.focus == 2) else original(image)
    with pytest.raises(PS5FlowError, match='não encontrado na fileira da tela inicial'):
        run(monkeypatch, ps5, target=TARGET)
    assert 'dpad_right' in ps5.calls
    assert not ps5.cross_names
