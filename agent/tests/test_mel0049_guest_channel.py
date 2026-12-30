import asyncio
import json

from remoteplay.media.webrtc_control import ControlChannel


def test_seats_use_independent_sequence_and_neutralization():
    async def run():
        applied = []
        channel = ControlChannel(lambda value: applied.append(dict(value)), allow_guest=True).start()
        try:
            assert channel.submit(json.dumps({'type': 'button', 'name': 'cross', 'pressed': True, 'seq': 1}))
            assert channel.submit(json.dumps({'type': 'button', 'name': 'cross', 'pressed': True, 'seq': 1, 'seat': 1}))
            for _ in range(100):
                if any(x.get('seat') == 1 and x.get('pressed') for x in applied) and any(
                        'seat' not in x and x.get('pressed') for x in applied):
                    break
                await asyncio.sleep(.01)
            assert any(x.get('seat') == 1 and x.get('pressed') for x in applied)
            assert any('seat' not in x and x.get('pressed') for x in applied)
        finally:
            await channel.stop()
        assert any(x.get('seat') == 1 and x.get('type') == 'state' and not x['buttons'] for x in applied)
        assert any('seat' not in x and x.get('pressed') is False for x in applied)
    asyncio.run(run())


def test_solo_channel_does_not_accept_guest_field():
    async def run():
        channel = ControlChannel(lambda _: None).start()
        try:
            assert not channel.submit(json.dumps({'type': 'button', 'name': 'cross', 'pressed': True, 'seat': 1}))
        finally:
            await channel.stop()
    asyncio.run(run())
