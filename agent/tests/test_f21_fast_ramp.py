"""F2.1: controlador real com codec substituto, sem GPU ou console físico."""
import asyncio
from dataclasses import fields
from fractions import Fraction
from types import SimpleNamespace as NS

import pytest

from consoleagent import video_encoder as ve
from aiortc import rtp
from consoleagent.video_quality import DirectFloor, QualityExperiment, for_console, attach_direct_floor
from test_h264_main import main_codec


def build(monkeypatch, *, enabled=True, floor=10_000_000, fast_start=True):
    clock, health, damage = [0.], [floor], [False]
    monkeypatch.setattr(ve.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(ve.PresetH264, '_encode_frame', lambda *a: iter([]))
    q = QualityExperiment.from_local(dict(enabled=True, fast_ramp=enabled,
                                         fast_start=fast_start, max_kbps=10000))
    e = ve.QualityNVENC(10000, q, main_codec(), floor_source=lambda: health[0],
                        congestion_source=lambda: damage[0])
    e.codec = NS(width=1920, height=1080, framerate=Fraction(30), bit_rate=2_500_000)
    e._rate_changed_at = 0.
    def tick(second):
        clock[0] = second
        list(e._encode_frame(NS(width=1920), False))
    return e, tick, health, damage


def test_fast_ramp_reaches_ceiling_once_in_ten_seconds(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, floor=0)
    tick(0)
    health[0] = 10_000_000
    tick(2)
    assert e.codec.bit_rate == 10_000_000
    for second in range(3, 61):
        tick(second)
    assert e.rate_reconfigurations == e.ramp_reconfigurations == 1
    assert 'tempo_90_ms=2000' in caplog.text


def test_flag_off_reproduces_legacy_steps(monkeypatch):
    e, tick, _, _ = build(monkeypatch, enabled=False)
    tick(0)
    tick(9)
    assert e.codec.bit_rate == 2_500_000
    tick(10)
    assert e.codec.bit_rate == 3_125_000
    tick(20)
    assert e.codec.bit_rate == 3_906_250


def test_low_remb_before_first_floor_does_not_cancel_ramp(monkeypatch):
    e, tick, health, _ = build(monkeypatch, floor=0)
    e.target_bitrate = 2_000_000
    tick(0)
    tick(1)
    assert e.codec.bit_rate == 2_500_000
    health[0] = 10_000_000
    tick(2)
    assert e.codec.bit_rate == 10_000_000 and e.ramp_reconfigurations == 1


def test_transient_damage_recovers_inside_window(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, _, _ = build(monkeypatch, floor=0)
    clock = [0.]
    floor = DirectFloor(10_000_000, now=lambda: clock[0], fast=True)
    e.floor_source = lambda: floor.value('direto', .003)
    e.congestion_source = floor.congested
    for second in [0, 3, 4, 5, 6, 7, 10, 11, 11.01]:
        clock[0] = second
        if second >= 3:
            floor.report(0)
        if second == 3:
            floor.damage()
        tick(second)
    assert e.codec.bit_rate == 10_000_000
    assert e.ramp_reconfigurations == 1
    assert 'motivo_fim=piso_valido' in caplog.text
    assert 'congestoes_na_rampa=2' in caplog.text
    assert 'tempo_ate_piso_ms=11010' in caplog.text
    tick(20)
    assert e.ramp_reconfigurations == 1


def test_fast_ramp_without_fast_start_uses_existing_floor(monkeypatch):
    e, tick, _, _ = build(monkeypatch, floor=6_000_000, fast_start=False)
    e.session_ceiling = 6_000_000
    tick(0)
    assert e.codec.bit_rate == 6_000_000 and e.ramp_reconfigurations == 1


def test_fast_ramp_preserves_previous_positional_field_order():
    names = [f.name for f in fields(QualityExperiment)]
    assert names[-3:] == ['mobile_capacity_fallback', 'fast_ramp', 'fast_ramp_window_seconds']


@pytest.mark.parametrize('fmt', [rtp.RTCP_PSFB_PLI, rtp.RTCP_PSFB_FIR])
def test_isolated_pli_fir_does_not_cancel_healthy_fast_ramp(monkeypatch, fmt):
    e, tick, _, _ = build(monkeypatch)
    floor = DirectFloor(10_000_000, fast=True)
    floor.report(0)
    async def noop(packet):
        pass
    sender = NS(_ssrc=42, _handle_rtcp_packet=noop)
    attach_direct_floor(sender, floor)
    asyncio.run(sender._handle_rtcp_packet(rtp.RtcpPsfbPacket(fmt=fmt, ssrc=7, media_ssrc=42)))
    e.floor_source = lambda: floor.value('direto', .003)
    e.congestion_source = floor.congested
    tick(0)
    assert e.codec.bit_rate == 10_000_000 and e.ramp_reconfigurations == 1


@pytest.mark.parametrize('floor,damaged', [(0, False), (4_000_000, False), (10_000_000, True)])
def test_no_acceleration_without_healthy_ceiling(monkeypatch, floor, damaged):
    e, tick, _, damage = build(monkeypatch, floor=floor)
    damage[0] = damaged
    for second in range(10):
        tick(second)
    assert e.codec.bit_rate == 2_500_000


def test_urgent_down_preserved_and_no_second_boost(monkeypatch):
    e, tick, health, damage = build(monkeypatch)
    tick(0)
    assert e.codec.bit_rate == 10_000_000
    health[0], damage[0], e.target_bitrate = 0, True, 1_000_000
    tick(1)
    tick(2)
    assert e.codec.bit_rate == 1_000_000
    health[0], damage[0] = 10_000_000, False
    tick(3)
    assert e.codec.bit_rate == 1_000_000
    assert e.ramp_reconfigurations == 1


def test_late_health_does_not_restart_ramp(monkeypatch):
    e, tick, health, _ = build(monkeypatch, floor=0)
    tick(0)
    tick(31)
    health[0] = 10_000_000
    tick(32)
    assert e.codec.bit_rate < 9_000_000


def test_fast_ramp_strict_boolean_default():
    assert QualityExperiment.from_local(None).fast_ramp is False
    for value in (1, 'true', None):
        with pytest.raises(ValueError):
            QualityExperiment.from_local({'fast_ramp': value})


@pytest.mark.parametrize('route,rtt,loss', [('relay', .003, 0), ('direto', None, 0),
                                         ('direto', .050, 0), ('direto', .003, 2)])
def test_real_floor_blocks_unhealthy_routes(monkeypatch, route, rtt, loss):
    e, tick, _, _ = build(monkeypatch)
    floor = DirectFloor(10_000_000, fast=True)
    floor.report(loss)
    e.floor_source = lambda: floor.value(route, rtt)
    tick(0)
    assert e.codec.bit_rate == 2_500_000 and e.ramp_reconfigurations == 0


@pytest.mark.parametrize('ceiling', [4_000_000, 6_000_000, 8_000_000])
def test_ramp_respects_effective_panel_ceiling(monkeypatch, ceiling):
    e, tick, _, _ = build(monkeypatch)
    e.session_ceiling = ceiling
    tick(0)
    assert e.codec.bit_rate == ceiling and e.ramp_reconfigurations == 1


def test_console_resolution_retains_f0b_precedence():
    cfg = NS(consoles={'uuid': {'video_quality_experiment': {'fast_ramp': False}},
                       'PS5-lab': {'video_quality_experiment': {'fast_ramp': True}}})
    body = {'console_identifier': 'PS5-lab'}
    assert not for_console(cfg, 'uuid', body).fast_ramp
    assert for_console(cfg, 'other', body).fast_ramp


@pytest.mark.parametrize('arrival', [12, 25, 30])
def test_late_floor_inside_window_boosts_once(monkeypatch, caplog, arrival):
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, floor=0)
    tick(0)
    health[0] = 10_000_000
    tick(arrival)
    assert e.codec.bit_rate == 10_000_000
    assert e.ramp_reconfigurations == 1
    assert 'motivo_fim=piso_valido' in caplog.text
    assert f'tempo_ate_piso_ms={arrival * 1000}' in caplog.text
    for second in range(arrival + 1, 65):
        tick(second)
    assert e.ramp_reconfigurations == 1


def test_expired_window_logs_without_waiting_for_90(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, floor=0)
    tick(0)
    tick(31)
    assert 'motivo_fim=janela' in caplog.text
    health[0] = 10_000_000
    tick(32)
    assert e.ramp_reconfigurations == 0
    assert e.codec.bit_rate < 9_000_000


@pytest.mark.parametrize('value', [True, 0, -1, 61, '30', None, float('nan'), float('inf')])
def test_ramp_window_rejects_invalid_config(value):
    with pytest.raises(ValueError):
        QualityExperiment.from_local({'fast_ramp_window_seconds': value})


def test_custom_window_and_congestion_telemetry(monkeypatch, caplog):
    from dataclasses import replace
    caplog.set_level('INFO')
    e, tick, health, damage = build(monkeypatch, floor=0)
    e.experiment = replace(e.experiment, fast_ramp_window_seconds=15)
    tick(0)
    damage[0] = True
    tick(5)
    assert not e._ramp_finished
    tick(8)
    tick(11)
    assert 'motivo_fim=congestao_persistente' in caplog.text
    assert 'congestoes_na_rampa=3' in caplog.text
    damage[0], health[0] = False, 10_000_000
    tick(12)
    assert e.ramp_reconfigurations == 0


def test_custom_window_expires(monkeypatch, caplog):
    from dataclasses import replace
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, floor=0)
    e.experiment = replace(e.experiment, fast_ramp_window_seconds=15)
    tick(0)
    health[0] = 10_000_000
    tick(16)
    assert e.ramp_reconfigurations == 0
    assert 'motivo_fim=janela' in caplog.text


def test_current_at_90_ends_opportunity(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, floor=0)
    e.codec.bit_rate = 9_000_000
    tick(0)
    assert e._ramp_finished
    assert 'motivo_fim=alvo_90' in caplog.text
    assert e.ramp_reconfigurations == 0


def test_flag_off_late_floor_keeps_legacy_and_no_telemetry(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, _ = build(monkeypatch, enabled=False, floor=0)
    tick(0)
    health[0] = 10_000_000
    tick(12)
    tick(25)
    tick(31)
    assert e.codec.bit_rate == 3_906_250
    assert e.ramp_reconfigurations == 0
    assert 'quality_experiment_ramp' not in caplog.text


def test_ramp_window_default_and_bounds():
    assert QualityExperiment.from_local(None).fast_ramp_window_seconds == 30
    for value in (1, 30, 60):
        assert QualityExperiment.from_local({'fast_ramp_window_seconds': value}).fast_ramp_window_seconds == value


@pytest.mark.parametrize('damage_at', [0., 2.9, 3., 5.9])
def test_single_damage_never_counts_three_windows(monkeypatch, damage_at):
    e, tick, health, damage = build(monkeypatch, floor=0)
    tick(0)
    for i in range(901):
        second = i / 100
        damage[0] = damage_at <= second <= damage_at + 3
        tick(second)
    damage[0], health[0] = False, 10_000_000
    tick(15)
    assert e._ramp_end_reason == 'piso_valido'
    assert e.ramp_reconfigurations == 1


def test_repeated_damage_in_distinct_windows_ends_once(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, damage = build(monkeypatch, floor=0)
    tick(0)
    for second in [1, 7, 13]:
        damage[0] = True
        tick(second)
        damage[0] = False
        tick(second + 1)
    assert e._ramp_end_reason == 'congestao_persistente'
    health[0] = 10_000_000
    for second in range(15, 61):
        tick(second)
    assert e.ramp_reconfigurations == 0
    assert caplog.text.count('quality_experiment_ramp_fim') == 1


def test_flag_off_damage_keeps_legacy_without_ramp_state(monkeypatch, caplog):
    caplog.set_level('INFO')
    e, tick, health, damage = build(monkeypatch, enabled=False, floor=0)
    tick(0)
    damage[0] = True
    for second in [3, 6, 9]:
        tick(second)
    damage[0], health[0] = False, 10_000_000
    tick(11)
    assert e.codec.bit_rate == 3_125_000
    assert not e._ramp_congestion_windows
    assert e._ramp_started_at is None
    assert 'quality_experiment_ramp' not in caplog.text


def test_congested_floor_cannot_jump_even_before_persistent_threshold(monkeypatch):
    e, tick, _, damage = build(monkeypatch)
    damage[0] = True
    tick(0)
    tick(1)
    assert not e._ramp_finished
    assert e.ramp_reconfigurations == 0
    damage[0] = False
    tick(2)
    assert e.ramp_reconfigurations == 1
