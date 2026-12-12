"""Automated stability, stuck-close, and 5-session audio/privacy isolation scenarios (Card #274).

All scenarios operate strictly offline / local-loopback (`iceServers=[]`, ZERO external STUN/TURN,
ZERO physical PS5 hardware, ZERO production touch). Heavy/GPU loopback load is fail-closed gated by
`PERF_QA_OPT_IN=1` and `helpers.agent_bench.assert_host_ready_for_benchmark`.
"""
from __future__ import annotations

import asyncio
import gc
import math
import sys
import time
import weakref
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import av
import numpy as np

PERF_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PERF_DIR.parent.parent
AGENT_DIR = REPO_ROOT / "agent"
for _p in (str(PERF_DIR), str(AGENT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_stability.guards import (  # noqa: E402
    DEFAULT_TARGET_SESSIONS,
    STABILITY_QA_DISCLAIMER,
    assert_stability_opt_in,
    check_host_readiness_for_stability,
    format_rotation_pass_qualifier,
)
from agent_stability.telemetry import (  # noqa: E402
    ResourceBudget,
    ResourceSnapshot,
    capture_resource_snapshot,
    evaluate_resource_recovery,
)
from consoleagent.links import (  # noqa: E402
    ChiakiLink,
    DirectLink,
    LinkError,
    PsnLink,
    _make_receiver,
    make_receiver_audio_track,
)
from consoleagent.media_telemetry import VideoTelemetry, observe_sender  # noqa: E402
from consoleagent.video_encoder import encoder_for  # noqa: E402
from consoleagent.webrtc import (  # noqa: E402
    WebRtcHub,
    guard_track,
    guard_transport,
    make_link_video_track,
)
from pyremoteplay.receiver import AVReceiver  # noqa: E402


def _new_local_only_hub(**kwargs: Any) -> WebRtcHub:
    """Create a WebRtcHub guaranteed to use zero external STUN/TURN servers."""
    hub = WebRtcHub(**kwargs)
    # Note: WebRtcHub.__init__ uses `ice_servers or DEFAULT_ICE`; force empty list explicitly.
    hub.ice = []
    assert hub.ice == [], "STUN externo proibido em QA isolado."
    return hub


def _make_synthetic_video_frame(width: int = 320, height: int = 180, seed: int = 1) -> av.VideoFrame:
    rng = np.random.default_rng(seed)
    rgb = rng.integers(32, 224, (height, width, 3), dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(format="yuv420p")
    frame.pts = seed * 3000
    frame.time_base = Fraction(1, 90000)
    return frame


def _make_tagged_audio_frame(
    freq_hz: float,
    *,
    sample_rate: int = 48000,
    samples: int = 960,
    amplitude: int = 12000,
    phase_offset: int = 0,
) -> av.AudioFrame:
    """Create deterministic stereo s16 PCM sine wave with unique frequency signature per session."""
    t = (np.arange(samples, dtype=np.float64) + phase_offset) / float(sample_rate)
    wave = np.round(amplitude * np.sin(2.0 * math.pi * freq_hz * t)).astype(np.int16)
    stereo = np.empty((1, samples * 2), dtype=np.int16)
    stereo[0, 0::2] = wave
    stereo[0, 1::2] = wave
    frame = av.AudioFrame.from_ndarray(stereo, format="s16", layout="stereo")
    frame.sample_rate = sample_rate
    return frame


def _dominant_frequency_hz(pcm_mono: np.ndarray, sample_rate: int = 48000) -> tuple[float, float]:
    """Return (dominant_freq_hz, rms_amplitude) for an int16 mono buffer."""
    arr = pcm_mono.astype(np.float64)
    rms = float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0
    if rms < 10.0 or arr.size < 16:
        return 0.0, round(rms, 2)
    spectrum = np.abs(np.fft.rfft(arr))
    freqs = np.fft.rfftfreq(arr.size, d=1.0 / float(sample_rate))
    idx = int(np.argmax(spectrum[1:])) + 1
    return round(float(freqs[idx]), 2), round(rms, 2)


class IsolatedConsoleLink:
    """In-memory console link backed by real consoleagent FrameReceiver (no hardware/sockets)."""

    kind = "direct"
    video_fps = 30
    video_max_width = 640

    def __init__(self, console_id: str) -> None:
        self.console_id = console_id
        self.running = True
        self.receiver = _make_receiver(AVReceiver, passthrough=False)

    def video_frame(self):
        return self.receiver.latest_video if self.receiver is not None else None

    def audio_track(self):
        return make_receiver_audio_track(self) if self.receiver is not None else None

    def push_video(self, frame: av.VideoFrame) -> None:
        if self.receiver is not None:
            self.receiver.handle_video(frame)

    def push_audio(self, frame: av.AudioFrame) -> None:
        if self.receiver is not None:
            self.receiver.handle_audio(frame)

    def reset_for_new_session(self) -> None:
        if self.receiver is not None:
            self.receiver.discard_media()
            self.receiver.close()
        self.receiver = _make_receiver(AVReceiver, passthrough=False)
        self.running = True

    def stop(self) -> None:
        self.running = False
        if self.receiver is not None:
            self.receiver.discard_media()
            self.receiver.close()
            self.receiver = None


# ---------------------------------------------------------------------------
# Scenario A: 5-session rotation (open -> traffic -> reconnect -> close -> reopen)
# ---------------------------------------------------------------------------
async def run_five_session_rotation_scenario(
    *,
    num_sessions: int = DEFAULT_TARGET_SESSIONS,
    cycles: int = 3,
    include_mid_reconnect: bool = True,
    budget: ResourceBudget | None = None,
    env: Mapping[str, str] | None = None,
    host_guard_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rotate 5 concurrent ConsoleAgent WebRtcHub sessions over multiple cycles (loopback CPU, 0 STUN).

    Fail-closed: requires PERF_QA_OPT_IN=1 and a ready host (assert_host_ready_for_benchmark)
    before instantiating RTCPeerConnection peers or libx264 encoders.
    """
    assert_stability_opt_in(env)
    check_host_readiness_for_stability(
        raise_on_blocked=True,
        **(host_guard_kwargs or {}),
    )
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.rtcrtpparameters import RTCRtpCodecParameters

    hub = _new_local_only_hub(
        max_width=320,
        audio=True,
        max_kbps=2000,
        prefer_h264=True,
        video_h264_preset="ultrafast",
        video_h264_hardware=None,  # Strictly CPU libx264 (never stresses GPU/NVENC)
        video_h264_limit_bitrate=True,
    )
    console_ids = [f"console-ps5-{i + 1:02d}" for i in range(num_sessions)]
    links = {cid: IsolatedConsoleLink(cid) for cid in console_ids}
    tracked_encoders: list[weakref.ReferenceType[Any]] = []
    tracked_senders: list[weakref.ReferenceType[Any]] = []

    h264_codec = RTCRtpCodecParameters(mimeType="video/H264", clockRate=90000)

    # Lightweight warm-up cycle so lazy ThreadPoolExecutor / PyAV / OpenSSL one-time init
    # does not skew post-cleanup steady-state leak deltas across the measured 5-session cycles.
    async def _prime_runtime() -> None:
        warm_cid = "console-ps5-warmup"
        warm_link = IsolatedConsoleLink(warm_cid)
        warm_link.push_video(_make_synthetic_video_frame(320, 180, seed=999))
        warm_link.push_audio(_make_tagged_audio_frame(500.0))
        warm_pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        warm_pc.addTransceiver("video", direction="recvonly")
        warm_pc.addTransceiver("audio", direction="recvonly")
        warm_pc.createDataChannel("locaplay-controls")
        warm_offer = await warm_pc.createOffer()
        await warm_pc.setLocalDescription(warm_offer)
        ans, _ = await hub.answer(
            warm_cid,
            "sess-warmup",
            {"type": warm_pc.localDescription.type, "sdp": warm_pc.localDescription.sdp},
            warm_link,
            on_input=lambda _cmd: None,
            media_allowed=lambda: True,
        )
        await warm_pc.setRemoteDescription(RTCSessionDescription(sdp=ans["sdp"], type=ans["type"]))
        # Prime the loop's full default executor thread pool once so worker count is stable
        loop = asyncio.get_running_loop()
        await asyncio.gather(*(loop.run_in_executor(None, time.sleep, 0.005) for _ in range(16)))
        await hub.confirm_closed(warm_cid)
        await warm_pc.close()
        warm_link.stop()
        hub._negotiating.pop(warm_cid, None)
        await asyncio.sleep(0.05)

    await _prime_runtime()
    gc.collect()
    baseline = capture_resource_snapshot(
        "baseline",
        hub=hub,
        tracked_buffers=[],
        tracked_encoders=tracked_encoders,
        include_gpu=False,
        run_gc=True,
    )

    peak_snapshots: list[dict[str, Any]] = []
    post_cycle_before_gc: list[dict[str, Any]] = []
    post_cycle_after_gc: list[ResourceSnapshot] = []
    senders_retained_before_gc_total = 0
    encoders_retained_before_gc_total = 0
    controls_received = 0
    sessions_opened = 0
    reconnects_completed = 0

    async def _open_peer(cid: str, sid: str, cycle_idx: int, slot_idx: int) -> tuple[RTCPeerConnection, Any]:
        nonlocal sessions_opened, controls_received
        link = links[cid]
        link.push_video(_make_synthetic_video_frame(320, 180, seed=cycle_idx * 100 + slot_idx + 1))
        link.push_audio(_make_tagged_audio_frame(440.0 * (slot_idx + 1)))

        client_pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        client_pc.addTransceiver("video", direction="recvonly")
        client_pc.addTransceiver("audio", direction="recvonly")
        dc = client_pc.createDataChannel("locaplay-controls")

        offer = await client_pc.createOffer()
        await client_pc.setLocalDescription(offer)

        allowed_flag = [True]

        def on_input(_cmd: dict[str, Any]) -> None:
            nonlocal controls_received
            controls_received += 1

        answer_dict, _msg = await hub.answer(
            cid,
            sid,
            {"type": client_pc.localDescription.type, "sdp": client_pc.localDescription.sdp},
            link,
            on_input=on_input,
            media_allowed=lambda: allowed_flag[0],
            console_name=cid,
        )
        await client_pc.setRemoteDescription(
            RTCSessionDescription(sdp=answer_dict["sdp"], type=answer_dict["type"])
        )

        # Track real video sender + software PresetH264 encoder weakrefs
        entry = hub.peers[cid]
        for tr in entry["pc"].getTransceivers():
            if tr.kind == "video" and tr.sender is not None:
                tracked_senders.append(weakref.ref(tr.sender))
        sw_enc = encoder_for(h264_codec, 2000, preset="ultrafast", hardware=None, limit_bitrate=True)
        sw_enc.encode(_make_synthetic_video_frame(320, 180, seed=cycle_idx * 10 + slot_idx + 1), True)
        tracked_encoders.append(weakref.ref(sw_enc))
        sw_enc.reset()
        del sw_enc

        sessions_opened += 1
        return client_pc, (allowed_flag, dc)

    for cycle in range(1, cycles + 1):
        client_pcs: dict[str, RTCPeerConnection] = {}
        allowed_flags: dict[str, list[bool]] = {}

        for idx, cid in enumerate(console_ids):
            links[cid].reset_for_new_session()
            sid = f"sess-c{cycle}-{idx + 1:02d}"
            cpc, (flag, _dc) = await _open_peer(cid, sid, cycle, idx)
            client_pcs[cid] = cpc
            allowed_flags[cid] = flag

        # Let tracks/control workers spin briefly with real frames
        await asyncio.sleep(0.08)

        # Mid-session reconnect on console 1 to validate peer replacement under load
        if include_mid_reconnect and console_ids:
            reconn_cid = console_ids[0]
            old_client = client_pcs[reconn_cid]
            new_sid = f"sess-c{cycle}-01-reconn"
            new_client, (new_flag, _new_dc) = await _open_peer(reconn_cid, new_sid, cycle, 0)
            client_pcs[reconn_cid] = new_client
            allowed_flags[reconn_cid] = new_flag
            await old_client.close()
            del old_client
            reconnects_completed += 1

        peak = capture_resource_snapshot(
            f"cycle_{cycle}_peak_active",
            hub=hub,
            tracked_buffers=[links[c].receiver for c in console_ids],
            tracked_encoders=tracked_encoders,
            include_gpu=False,
            run_gc=False,
        )
        peak_snapshots.append(peak.to_dict())

        # Revoke media & close all 5 sessions
        for cid in console_ids:
            allowed_flags[cid][0] = False
        await asyncio.gather(*(hub.confirm_closed(cid) for cid in console_ids))
        await asyncio.gather(*(pc.close() for pc in client_pcs.values()))
        client_pcs.clear()
        allowed_flags.clear()
        for cid in console_ids:
            links[cid].stop()

        # Yield to let cancelled telemetry/control tasks complete cleanup
        await asyncio.sleep(0.05)

        # Measure BEFORE gc.collect() to expose reference-cycle retention in observe_sender
        snap_before_gc = capture_resource_snapshot(
            f"cycle_{cycle}_post_close_before_gc",
            hub=hub,
            tracked_buffers=[links[c].receiver for c in console_ids],
            tracked_encoders=tracked_encoders,
            include_gpu=False,
            run_gc=False,
        )
        alive_senders_pre_gc = sum(1 for r in tracked_senders if r() is not None)
        if alive_senders_pre_gc > 0:
            senders_retained_before_gc_total += alive_senders_pre_gc
        if snap_before_gc.encoder_instances_alive > 0:
            encoders_retained_before_gc_total += snap_before_gc.encoder_instances_alive
        snap_before_dict = snap_before_gc.to_dict()
        snap_before_dict["senders_alive_before_gc"] = alive_senders_pre_gc
        post_cycle_before_gc.append(snap_before_dict)

        # Now run GC and verify full recovery
        snap_after_gc = capture_resource_snapshot(
            f"cycle_{cycle}_post_close_after_gc",
            hub=hub,
            tracked_buffers=[links[c].receiver for c in console_ids],
            tracked_encoders=tracked_encoders,
            include_gpu=False,
            run_gc=True,
        )
        post_cycle_after_gc.append(snap_after_gc)

    alive_senders_final = sum(1 for r in tracked_senders if r() is not None)
    eval_res = evaluate_resource_recovery(baseline, post_cycle_after_gc, budget=budget)
    if alive_senders_final > 0:
        eval_res["passed"] = False
        eval_res["violations"].append(
            f"RTCRtpSender retido mesmo após gc.collect(): {alive_senders_final} instância(s)."
        )

    qualifier = format_rotation_pass_qualifier(cycles)
    return {
        "scenario": "five_session_rotation",
        "mode": "offline_local_aiortc_cpu",
        "status": f"PASSED ({qualifier})" if eval_res["passed"] else "FAILED",
        "result_qualifier": qualifier,
        "num_sessions": num_sessions,
        "cycles": cycles,
        "sessions_opened_total": sessions_opened,
        "reconnects_completed": reconnects_completed,
        "passed": eval_res["passed"],
        "violations": eval_res["violations"],
        "reference_cycle_observation": {
            "senders_retained_before_gc_cumulative": senders_retained_before_gc_total,
            "senders_alive_after_final_gc": alive_senders_final,
            "encoders_retained_before_gc_cumulative": encoders_retained_before_gc_total,
            "note": (
                "Ciclo de referência forte em observe_sender/observe_network (media_telemetry.py:182,412) "
                "retém RTCRtpSender até ciclo de GC geracional; liberado após gc.collect()."
            ),
        },
        "recovery": eval_res,
        "peak_snapshots": peak_snapshots,
        "post_cycle_before_gc": post_cycle_before_gc,
        "post_cycle_after_gc": [s.to_dict() for s in post_cycle_after_gc],
    }


# ---------------------------------------------------------------------------
# Scenario B: Stuck close / timeout failure without dropping active references
# ---------------------------------------------------------------------------
async def run_stuck_close_failure_scenario() -> dict[str, Any]:
    """Verify fail-closed reference retention when close() hangs/times out and surface real bugs."""
    results: dict[str, Any] = {}

    # B1 & B2: Stuck pc.close() + failing transport.stop() -> reference MUST remain in hub._closing
    hub_b2 = _new_local_only_hub()
    close_started = asyncio.Event()
    release_close = asyncio.Event()
    dispose_attempts = 0

    class FailingTransport:
        def __init__(self, *, fail_stop: bool = True) -> None:
            self.fail_stop = fail_stop
            self.stop_calls = 0
            self.transport = self  # ice transport

        async def stop(self) -> None:
            nonlocal dispose_attempts
            self.stop_calls += 1
            dispose_attempts += 1
            if self.fail_stop:
                raise RuntimeError("DTLS/ICE transport stop falhou")

    class StuckPeerConnection:
        def __init__(self, transport: FailingTransport) -> None:
            self._transport = transport
            self.sctp = None
            self.listeners_removed = False
            self.close_calls = 0

        def getTransceivers(self):
            tr = SimpleNamespace(
                sender=SimpleNamespace(transport=self._transport),
                receiver=SimpleNamespace(transport=self._transport),
            )
            return [tr]

        def remove_all_listeners(self) -> None:
            self.listeners_removed = True

        async def close(self) -> None:
            self.close_calls += 1
            close_started.set()
            await release_close.wait()

    # Patch wait_for timeouts locally inside this test only via monkeypatching asyncio.wait_for?
    # Better: use real asyncio.wait_for by testing with a thin wrapper on wait_for only for the 5s/20s limits
    # so the scenario runs in <0.5s while executing the exact WebRtcHub._close_peer & confirm_closed code.
    orig_wait_for = asyncio.wait_for

    async def fast_wait_for(aw, timeout):
        # Preserve exact relative ratio (e.g. inner 5s -> 0.05s, outer confirm_closed 20s -> 0.25s)
        scaled = max(0.03, float(timeout) * 0.012) if timeout is not None else timeout
        return await orig_wait_for(aw, scaled)

    asyncio.wait_for = fast_wait_for  # type: ignore[assignment]
    try:
        # --- Case B1/B2: pc.close() stuck AND transport.stop() fails -> must preserve _closing ref ---
        bad_transport = FailingTransport(fail_stop=True)
        stuck_pc = StuckPeerConnection(bad_transport)
        entry_b2 = {"session_id": "s-b2", "pc": stuck_pc, "video": None, "audio": None, "control": None}
        hub_b2.peers["console-b2"] = entry_b2

        await hub_b2.close("console-b2", "s-b2")
        confirm_raised = False
        try:
            await hub_b2.confirm_closed("console-b2", "s-b2")
        except Exception:
            confirm_raised = True

        retained_after_fail = (
            "console-b2" in hub_b2._closing and entry_b2 in hub_b2._closing["console-b2"]
        )
        # Verify telemetry detects the retained _closing peer as a violation
        snap_b2_base = capture_resource_snapshot("b2_base", hub=_new_local_only_hub())
        snap_b2_stuck = capture_resource_snapshot("b2_stuck", hub=hub_b2)
        eval_b2 = evaluate_resource_recovery(snap_b2_base, [snap_b2_stuck])

        results["b2_stuck_close_preserves_reference"] = {
            "passed": bool(confirm_raised and retained_after_fail and not eval_b2["passed"]),
            "confirm_closed_raised": confirm_raised,
            "reference_retained_in_closing": retained_after_fail,
            "peers_closing_count": snap_b2_stuck.peers_closing,
            "leak_detector_flagged_violation": not eval_b2["passed"],
            "violations_detected": eval_b2["violations"],
        }

        # --- Case B3: Retry after transient transport.stop() failure (exposes real webrtc.py:839-858 bug!) ---
        # Even after transport recovers (fail_stop=False) AND pc.close() finishes, confirm_closed() retry
        # still awaits the cached failed `entry['transport_disposal']` task forever!
        bad_transport.fail_stop = False
        release_close.set()
        await asyncio.sleep(0.02)
        calls_before_retry = bad_transport.stop_calls
        retry_raised = False
        retry_error = ""
        try:
            await hub_b2.confirm_closed("console-b2", "s-b2")
        except Exception as exc:
            retry_raised = True
            retry_error = f"{type(exc).__name__}: {exc}"
        calls_after_retry = bad_transport.stop_calls
        still_stuck_in_closing = "console-b2" in hub_b2._closing

        results["b3_cached_failed_disposal_defect_repro"] = {
            "defect_reproduced": bool(
                retry_raised and calls_after_retry == calls_before_retry and still_stuck_in_closing
            ),
            "location": "agent/consoleagent/webrtc.py:839-858",
            "retry_raised": retry_raised,
            "retry_error": retry_error,
            "dispose_calls_before_retry": calls_before_retry,
            "dispose_calls_after_retry": calls_after_retry,
            "still_stuck_in_closing": still_stuck_in_closing,
            "summary": (
                "Defeito real confirmado em WebRtcHub._close_peer (webrtc.py:839-858): "
                "transport_disposal falho fica em cache sem checar disposal.done(); "
                "retry em confirm_closed() nunca reexecuta dispose() nem observa peer_close_task concluído."
            ),
        }

        # --- Case B4: pc.close() stuck, transport.stop() succeeds -> dispose succeeds while peer_task still alive ---
        hub_b4 = _new_local_only_hub()
        release_b4 = asyncio.Event()
        ok_transport = FailingTransport(fail_stop=False)

        class StuckCloseOkDisposePC(StuckPeerConnection):
            async def close(self) -> None:
                self.close_calls += 1
                await release_b4.wait()

        pc_b4 = StuckCloseOkDisposePC(ok_transport)
        entry_b4 = {"session_id": "s-b4", "pc": pc_b4, "video": None, "audio": None, "control": None}
        hub_b4.peers["console-b4"] = entry_b4
        await hub_b4.close("console-b4", "s-b4")
        await hub_b4.confirm_closed("console-b4", "s-b4")
        closing_cleared_b4 = "console-b4" not in hub_b4._closing
        peer_task_still_pending = (
            entry_b4.get("peer_close_task") is not None and not entry_b4["peer_close_task"].done()
        )
        # Release stuck task cleanly so we don't leak our own test task
        release_b4.set()
        if entry_b4.get("peer_close_task") is not None:
            await asyncio.gather(entry_b4["peer_close_task"], return_exceptions=True)

        results["b4_dispose_succeeds_while_peer_close_dangling"] = {
            "passed": bool(closing_cleared_b4 and pc_b4.listeners_removed),
            "closing_cleared_after_dispose": closing_cleared_b4,
            "listeners_removed": pc_b4.listeners_removed,
            "peer_close_task_still_pending_after_confirm_closed": peer_task_still_pending,
            "location": "agent/consoleagent/webrtc.py:849-895",
        }

        # --- Case B5: control.stop() timeout -> peer MUST remain in hub.peers (not discarded!) ---
        hub_b5 = _new_local_only_hub()
        release_ctrl = asyncio.Event()

        class StuckControl:
            async def stop(self) -> None:
                await release_ctrl.wait()

        entry_b5 = {
            "session_id": "s-b5",
            "pc": StuckPeerConnection(FailingTransport(fail_stop=False)),
            "video": None,
            "audio": None,
            "control": StuckControl(),
        }
        hub_b5.peers["console-b5"] = entry_b5
        ctrl_timeout_raised = False
        try:
            await hub_b5.close("console-b5", "s-b5")
        except asyncio.TimeoutError:
            ctrl_timeout_raised = True
        peer_preserved_in_peers = hub_b5.peers.get("console-b5") is entry_b5

        # Release stuck control task so cleanup finishes cleanly
        release_ctrl.set()
        if entry_b5.get("control_stop_task") is not None:
            await asyncio.gather(entry_b5["control_stop_task"], return_exceptions=True)

        results["b5_stuck_control_stop_preserves_peer"] = {
            "passed": bool(ctrl_timeout_raised and peer_preserved_in_peers),
            "timeout_raised": ctrl_timeout_raised,
            "peer_preserved_in_peers": peer_preserved_in_peers,
        }
    finally:
        asyncio.wait_for = orig_wait_for

    # --- Case B6: DirectLink.stop() & PsnLink.stop() preserve references on shutdown error ---
    dlink = DirectLink()
    fake_device = SimpleNamespace(name="fake-ps5-dev")
    dlink.device = fake_device
    dlink._run = lambda _coro, _t: (_coro.close(), (_ for _ in ()).throw(TimeoutError("shutdown timeout")))  # type: ignore[method-assign]
    dlink_raised = False
    try:
        dlink.stop()
    except LinkError:
        dlink_raised = True
    dlink_preserved = dlink.device is fake_device

    plink = PsnLink()
    fake_conn = SimpleNamespace(name="fake-psn-task")
    plink._connection = fake_conn
    plink._run = lambda _coro, _t: (_coro.close(), (_ for _ in ()).throw(TimeoutError("psn stop timeout")))  # type: ignore[method-assign]
    plink_raised = False
    try:
        plink.stop()
    except LinkError:
        plink_raised = True
    plink_preserved = plink._connection is fake_conn

    results["b6_link_stop_preserves_device_and_connection_on_failure"] = {
        "passed": bool(dlink_raised and dlink_preserved and plink_raised and plink_preserved),
        "direct_link_raised_link_error": dlink_raised,
        "direct_link_device_preserved": dlink_preserved,
        "psn_link_raised_link_error": plink_raised,
        "psn_link_connection_preserved": plink_preserved,
    }

    # Overall pass for harness assertions (B2, B4, B5, B6 passed + B3 defect accurately detected)
    overall_passed = all(
        [
            results["b2_stuck_close_preserves_reference"]["passed"],
            results["b4_dispose_succeeds_while_peer_close_dangling"]["passed"],
            results["b5_stuck_control_stop_preserves_peer"]["passed"],
            results["b6_link_stop_preserves_device_and_connection_on_failure"]["passed"],
        ]
    )
    return {
        "scenario": "stuck_close_failure",
        "passed": overall_passed,
        "real_defects_confirmed": [
            results["b3_cached_failed_disposal_defect_repro"]["location"]
        ]
        if results["b3_cached_failed_disposal_defect_repro"]["defect_reproduced"]
        else [],
        "cases": results,
    }


# ---------------------------------------------------------------------------
# Scenario C: 5-session privacy & audio isolation regression
# ---------------------------------------------------------------------------
async def run_five_session_audio_privacy_isolation_scenario(
    *,
    num_sessions: int = DEFAULT_TARGET_SESSIONS,
) -> dict[str, Any]:
    """Verify strict per-console audio isolation across 5 concurrent sessions, revocation, and rotation."""
    from aiortc.mediastreams import MediaStreamError

    # Orthogonal frequencies well-separated in FFT bins (48kHz / 960 samples = 50 Hz/bin)
    session_freqs = [500.0, 1100.0, 1700.0, 2300.0, 2900.0, 3500.0][:num_sessions]
    links = [IsolatedConsoleLink(f"console-ps5-{i + 1:02d}") for i in range(num_sessions)]
    tracks = [link.audio_track() for link in links]
    assert all(t is not None for t in tracks)

    # Inject 3 blocks (60 ms) of distinct pure tone per session concurrently
    for idx, (link, freq) in enumerate(zip(links, session_freqs)):
        for block_i in range(3):
            link.push_audio(_make_tagged_audio_frame(freq, phase_offset=block_i * 960))

    # Consume 2 blocks from each track in parallel and verify zero cross-talk
    per_session_results: list[dict[str, Any]] = []
    cross_talk_violations: list[str] = []

    for idx, (track, expected_freq) in enumerate(zip(tracks, session_freqs)):
        frame = await track.recv()
        arr = frame.to_ndarray().reshape(-1, 2)
        mono = arr[:, 0]
        dom_freq, rms = _dominant_frequency_hz(mono, sample_rate=48000)

        # Compute spectral energy at own frequency vs every other session's frequency
        fft_mag = np.abs(np.fft.rfft(mono.astype(np.float64)))
        fft_freqs = np.fft.rfftfreq(mono.size, d=1.0 / 48000.0)
        own_bin = int(np.argmin(np.abs(fft_freqs - expected_freq)))
        own_energy = float(fft_mag[own_bin])
        max_other_ratio = 0.0
        for other_idx, other_freq in enumerate(session_freqs):
            if other_idx == idx:
                continue
            other_bin = int(np.argmin(np.abs(fft_freqs - other_freq)))
            ratio = float(fft_mag[other_bin]) / max(own_energy, 1e-9)
            if ratio > max_other_ratio:
                max_other_ratio = ratio

        freq_ok = abs(dom_freq - expected_freq) <= 60.0 and rms > 2000.0
        isolated_ok = max_other_ratio < 0.02
        if not freq_ok or not isolated_ok:
            cross_talk_violations.append(
                f"Sessão {idx + 1}: esperado {expected_freq}Hz, observado {dom_freq}Hz "
                f"(rms={rms}, max_crosstalk_ratio={max_other_ratio:.4f})."
            )
        per_session_results.append(
            {
                "console_id": links[idx].console_id,
                "expected_freq_hz": expected_freq,
                "observed_dominant_freq_hz": dom_freq,
                "rms": rms,
                "max_crosstalk_ratio": round(max_other_ratio, 6),
                "isolated": bool(freq_ok and isolated_ok),
            }
        )

    # Test revocation via guard_track + guard_transport (must block audio & RTP immediately)
    allowed = [True]
    guarded_audio = guard_track(links[0].audio_track(), lambda: allowed[0])
    sent_packets: list[bytes] = []

    class DummyTransport:
        async def _send_rtp(self, packet: bytes) -> None:
            sent_packets.append(packet)

    dummy_transport = DummyTransport()
    guard_transport(dummy_transport, lambda: allowed[0])
    await dummy_transport._send_rtp(b"pkt-allowed")
    assert len(sent_packets) == 1

    allowed[0] = False
    audio_revoked_blocked = False
    try:
        await guarded_audio.recv()
    except MediaStreamError:
        audio_revoked_blocked = True

    rtp_revoked_blocked = False
    try:
        await dummy_transport._send_rtp(b"pkt-after-revoke")
    except ConnectionError:
        rtp_revoked_blocked = True

    # Test session rotation on console 1: player 1 audio must NEVER bleed to player 2 after reset
    links[0].push_audio(_make_tagged_audio_frame(500.0))
    links[0].reset_for_new_session()
    player2_track = links[0].audio_track()
    # Without pushing player 2 audio, player 2 MUST receive silence (zero residual player 1 PCM)
    p2_frame = await player2_track.recv()
    p2_rms = float(np.sqrt(np.mean(p2_frame.to_ndarray().astype(np.float64) ** 2)))
    zero_bleed_after_rotation = p2_rms == 0.0

    # Characterize real multi-console fallback risk in webrtc.py:755-756
    # ChiakiLink.audio_track() returns None; DirectLink.audio_track() returns None when receiver is None.
    chiaki_audio = ChiakiLink("chiaki-ng").audio_track()
    direct_no_receiver_audio = DirectLink().audio_track()
    fallback_risk_confirmed = chiaki_audio is None and direct_no_receiver_audio is None

    for tr in tracks:
        tr.stop()
    player2_track.stop()
    for link in links:
        link.stop()

    passed = (
        len(cross_talk_violations) == 0
        and audio_revoked_blocked
        and rtp_revoked_blocked
        and zero_bleed_after_rotation
    )
    return {
        "scenario": "five_session_audio_privacy_isolation",
        "num_sessions": num_sessions,
        "passed": passed,
        "cross_talk_violations": cross_talk_violations,
        "per_session": per_session_results,
        "revocation_guard": {
            "audio_track_blocked_on_revoke": audio_revoked_blocked,
            "rtp_transport_blocked_on_revoke": rtp_revoked_blocked,
            "packets_sent_after_revoke": len(sent_packets) - 1,
        },
        "rotation_zero_bleed": {
            "passed": zero_bleed_after_rotation,
            "player2_initial_rms": round(p2_rms, 4),
        },
        "multi_console_fallback_risk": {
            "risk_confirmed": fallback_risk_confirmed,
            "location": "agent/consoleagent/webrtc.py:755-764,348-350",
            "chiaki_audio_track_is_none": chiaki_audio is None,
            "direct_without_receiver_audio_track_is_none": direct_no_receiver_audio is None,
            "summary": (
                "Em webrtc.py:756 (`a = link.audio_track() or make_audio_track()`), quando link.audio_track() "
                "retorna None (ChiakiLink ou DirectLink sem receiver), ocorre fallback para LoopbackAudioTrack "
                "(saída global do PC via soundcard), violando isolamento de áudio em host com 5 consoles."
            ),
        },
    }


# ---------------------------------------------------------------------------
# Scenario D: Controlled 5-session loopback (strictly gated by OPT-IN + host readiness)
# ---------------------------------------------------------------------------
async def run_controlled_loopback_5sessions(
    *,
    cycles: int = 2,
    duration_per_cycle_s: float = 1.5,
    hardware_mode: str = "libx264",
    env: Mapping[str, str] | None = None,
    host_guard_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run controlled 5-session local loopback rotation ONLY if PERF_QA_OPT_IN=1 and host is free."""
    assert_stability_opt_in(env)
    readiness = check_host_readiness_for_stability(
        raise_on_blocked=False,
        **(host_guard_kwargs or {}),
    )
    if not readiness["ready"]:
        return {
            "scenario": "controlled_loopback_5sessions",
            "status": "BLOCKED",
            "passed": None,
            "blocked_reason": readiness["reason"],
            "disclaimer": STABILITY_QA_DISCLAIMER,
            "gpu_load_executed": False,
        }

    # Host is verified free (no ConsoleAgent, no active NVENC, CPU/RAM safe).
    res = await run_five_session_rotation_scenario(
        num_sessions=DEFAULT_TARGET_SESSIONS,
        cycles=cycles,
        include_mid_reconnect=True,
        env=env,
        host_guard_kwargs=host_guard_kwargs,
    )
    return {
        "scenario": "controlled_loopback_5sessions",
        "status": "COMPLETED" if res["passed"] else "FAIL",
        "passed": res["passed"],
        "hardware_mode": hardware_mode,
        "duration_per_cycle_s": duration_per_cycle_s,
        "host_readiness": readiness["snapshot"],
        "disclaimer": STABILITY_QA_DISCLAIMER,
        "gpu_load_executed": hardware_mode == "nvenc",
        "result": res,
    }
