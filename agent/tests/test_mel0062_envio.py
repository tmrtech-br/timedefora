"""MEL-0062: defeitos comprovados no envio de controle ao console (sem rede nem console)."""
from struct import unpack_from
from types import SimpleNamespace
from unittest.mock import MagicMock

from pyremoteplay.const import TYPE_PS4, TYPE_PS5
from pyremoteplay.controller import Controller
from pyremoteplay.stream import RPStream
from pyremoteplay.stream_packets import FeedbackHeader, FeedbackPacket, FeedbackState


def packed(host_type):
    return FeedbackPacket(FeedbackHeader.Type.STATE, sequence=1, host_type=host_type).bytes()


def test_estado_ps5_preserva_orientacao_e_grava_sufixo_no_fim():
    ps4, ps5 = packed(TYPE_PS4), packed(TYPE_PS5)
    assert len(ps5) == FeedbackHeader.LENGTH + FeedbackState.LENGTH
    assert ps5[FeedbackHeader.LENGTH:len(ps4)] == ps4[FeedbackHeader.LENGTH:]  # movimento e eixos iguais
    assert ps5[-3:] == b'\x00\x00\x01'


def test_sequencias_voltam_a_zero_em_16_bits():
    sent = []

    def send(kind, sequence, data=b'', state=None):
        FeedbackPacket(kind, sequence=sequence, data=data, state=state).bytes()  # falha se passar de 16 bits
        sent.append(sequence)

    controller = Controller(SimpleNamespace(is_ready=True, is_stopped=False,
                                            stream=SimpleNamespace(send_feedback=send)))
    controller._sequence_state = controller._sequence_event = 0xFFFF
    controller.stick('right', point=(.5, 0.0))
    controller.update_sticks()
    controller.stick('right', point=(-.5, 0.0))
    controller.update_sticks()
    controller._event_buf.append(b'\x80\x00\x00')
    controller._send_event()
    controller._send_event()
    assert sent == [0xFFFF, 0, 0xFFFF, 0]


def test_confirmacao_de_dados_usa_a_cifra_no_loop_do_transporte():
    stream = RPStream.__new__(RPStream)
    stream._protocol = MagicMock(spec=RPStream.Protocol)
    stream._send_data_ack(7)
    stream._protocol.on_loop.assert_called_once_with(stream._write_data_ack, 7)
