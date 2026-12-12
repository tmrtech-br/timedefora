"""Small synthetic WebRTC harness. No remote targets, STUN, TURN or media files.

Run explicitly; defaults to 1/0 + 1/1 for one second each. Full matrix is
declared, NOT authorized for automatic execution on this host.
"""
import argparse
import asyncio
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'agent'))
from consoleagent.spectators import SpectatorHub, SyntheticSource

MATRIX = ((1, 0), (1, 1), (1, 3), (1, 5), (2, 0), (2, 6), (2, 10))


async def scenario(players, spectators, seconds):
    import psutil
    from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription, VideoStreamTrack
    from fractions import Fraction
    cpu = psutil.cpu_percent(interval=.2)
    if cpu > 70:
        return {'players': players, 'spectators': spectators, 'status': 'stopped_cpu', 'cpu': cpu}
    stop = asyncio.Event()
    metrics = {'max_cpu': cpu, 'frames': 0, 'player_frames': 0, 'loop_lag_ms': []}
    def cpu_value(): return metrics['max_cpu'] if stop.is_set() else cpu_samples[-1]
    cpu_samples = [cpu]
    hub = SpectatorHub(cap=10, cpu=cpu_value)
    clients, senders, tasks = [], [], []
    async def monitor():
        previous = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(.1)
            now = time.monotonic()
            metrics['loop_lag_ms'].append(max(0, (now - previous - .1) * 1000))
            previous = now
            cpu = psutil.cpu_percent(interval=None)
            cpu_samples.append(cpu)
            metrics['max_cpu'] = max(metrics['max_cpu'], cpu)
            if cpu > 70:
                stop.set()
                await hub.stop()
    def receiver(role):
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        clients.append(pc)
        @pc.on('track')
        def on_track(track):
            async def read():
                try:
                    while not stop.is_set():
                        await track.recv()
                        metrics['player_frames' if role == 'player' else 'frames'] += 1
                except Exception: pass
            tasks.append(asyncio.create_task(read()))
        return pc
    class PlayerTrack(VideoStreamTrack):
        def __init__(self):
            super().__init__()
            self.source, self.index = SyntheticSource(), 0
        async def recv(self):
            await asyncio.sleep(.1)
            frame = self.source.frame(self.index)
            frame.pts, frame.time_base = self.index * 9000, Fraction(1, 90000)
            self.index += 1
            return frame
    watch = asyncio.create_task(monitor())
    started = time.monotonic()
    try:
        # Test-process-only adapter: binds ICE UDP exclusively to 127.0.0.1.
        with patch('aioice.ice.get_host_addresses', return_value=['127.0.0.1']):
            for _ in range(players):
                if stop.is_set(): break
                sender, client = RTCPeerConnection(RTCConfiguration(iceServers=[])), receiver('player')
                senders.append(sender)
                sender.addTrack(PlayerTrack())
                await sender.setLocalDescription(await sender.createOffer())
                await client.setRemoteDescription(sender.localDescription)
                await client.setLocalDescription(await client.createAnswer())
                await sender.setRemoteDescription(client.localDescription)
            for index in range(spectators):
                if stop.is_set(): break
                pc = receiver('spectator')
                pc.addTransceiver('video', direction='recvonly')
                await pc.setLocalDescription(await pc.createOffer())
                answer = await hub.answer((str(index % players), 'synthetic', 1, str(index)),
                    {'type': 'offer', 'sdp': pc.localDescription.sdp}, SyntheticSource(),
                    lambda: not stop.is_set(), lease_seconds=2)
                await pc.setRemoteDescription(RTCSessionDescription(**answer))
                hub.renew((str(index % players),'synthetic',1,str(index)),2)
            try:
                await asyncio.wait_for(stop.wait(), timeout=seconds)
            except asyncio.TimeoutError: pass
    except PermissionError:
        stop.set()
    finally:
        stop.set()
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await hub.stop()
        await asyncio.gather(*(pc.close() for pc in clients + senders))
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return {'players': players, 'spectators': spectators,
            'status': 'stopped_cpu' if metrics['max_cpu'] > 70 else 'completed',
            'duration_s': round(time.monotonic() - started, 3), **metrics,
            'limits': 'Synthetic encode/transport only; no command or optical latency measurement'}


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=float, default=1)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 0 < args.seconds <= 2:
        parser.error('Only short synthetic runs (0 < seconds <= 2) authorized')
    results = []
    for players, spectators in MATRIX[:2]:
        result = await scenario(players, spectators, args.seconds)
        results.append(result)
        if result['status'] == 'stopped_cpu': break
    args.output.write_text(json.dumps({'matrix_planned': MATRIX, 'results': results}, indent=2), encoding='utf-8')
    print(json.dumps({'results': [{k: v for k, v in r.items() if k != 'loop_lag_ms'} for r in results]}))


if __name__ == '__main__': asyncio.run(main())
