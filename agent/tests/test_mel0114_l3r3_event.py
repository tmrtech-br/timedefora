"""MEL-0114: L3/R3 (e Options/Share/PS/Touchpad) usam evento de 2 bytes, como no chiaki-ng."""
from pyremoteplay.controller import Controller
from pyremoteplay.stream_packets import FeedbackEvent

T = FeedbackEvent.Type


def _bytes(button, active):
    c = Controller()
    c._add_event_buffer(FeedbackEvent(button, is_active=active))
    return bytes(c._event_buf[0])


def test_l3_r3_apertado_e_solto_em_2_bytes():
    assert _bytes(T.L3, True) == bytes([0x80, 0xAF])
    assert _bytes(T.L3, False) == bytes([0x80, 0x8F])
    assert _bytes(T.R3, True) == bytes([0x80, 0xB0])
    assert _bytes(T.R3, False) == bytes([0x80, 0x90])


def test_demais_botoes_de_sistema_em_2_bytes():
    assert _bytes(T.OPTIONS, True) == bytes([0x80, 0xAC])
    assert _bytes(T.SHARE, True) == bytes([0x80, 0xAD])
    assert _bytes(T.PS, True) == bytes([0x80, 0xAE])
    assert _bytes(T.TOUCHPAD, True) == bytes([0x80, 0xB1])


def test_botoes_comuns_seguem_com_3_bytes():
    assert _bytes(T.CROSS, True) == bytes([0x80, 0x88, 0xFF])
    assert _bytes(T.L1, False) == bytes([0x80, 0x84, 0x00])
    assert _bytes(T.UP, True) == bytes([0x80, 0x80, 0xFF])


def test_fluxo_misto_nao_desalinha():
    c = Controller()
    for b, a in [(T.CROSS, True), (T.L3, True), (T.R1, True)]:
        c._add_event_buffer(FeedbackEvent(b, is_active=a))
    # mais recente primeiro
    assert b"".join(c._event_buf) == bytes([0x80, 0x85, 0xFF, 0x80, 0xAF, 0x80, 0x88, 0xFF])
