import asyncio
import json
import sys
import time
import threading
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from remoteplay.media.webrtc_control import ControlChannel, ControlProtocolError, parse_command

AXES = ('left_x', 'left_y', 'right_x', 'right_y')

def state(seq, value=0.7, buttons=('cross', 'r2')):
    return json.dumps(dict(type='state', seq=seq, axes=dict.fromkeys(AXES, value), buttons=list(buttons)))

class Controls(unittest.IsolatedAsyncioTestCase):
    async def test_real_rate_four_inputs_no_drop_or_backlog(self):
        received = {}
        axis_samples = []
        def apply(c):
            if c['type'] == 'axis': axis_samples.append(c)
            received[c['name']] = c.get('value', c.get('pressed'))
        channel = ControlChannel(apply).start()
        try:
            for i in range(1, 65):  # dois sticks + gatilho + botão, 31,25 Hz
                self.assertTrue(channel.submit(state(i, .7 if i % 2 == 0 else -.7)))
                await asyncio.sleep(.032)
                self.assertLessEqual(channel.queue.qsize(), 1)
            self.assertEqual(channel.rejected, 0)
            self.assertEqual(len(axis_samples), 64 * 4)
            self.assertEqual(received, dict(dict.fromkeys(AXES, .7), cross=True, r2=True))
        finally:
            await channel.stop()

    async def test_burst_keeps_final_axis_and_release(self):
        received = {}
        def apply(c): received[c['name']] = c.get('value', c.get('pressed'))
        channel = ControlChannel(apply, max_rate=10).start()
        try:
            channel.submit(state(1))
            await asyncio.sleep(.03)
            for seq in range(2, 301): channel.submit(state(seq))
            self.assertTrue(channel.submit(state(301, .25, ())))
            await asyncio.sleep(.15)
            self.assertEqual([received[a] for a in AXES], [.25] * 4)
            self.assertFalse(received.get('cross', False))
            self.assertLessEqual(channel.queue.qsize(), 1)
        finally: await channel.stop()

    async def test_slow_callback_has_no_history_backlog(self):
        received = []
        def apply(c):
            time.sleep(.004)
            received.append(c)
        channel = ControlChannel(apply).start()
        try:
            for seq in range(1, 201):
                channel.submit(json.dumps(dict(type='axis', name='right_x', value=seq/200, seq=seq)))
            await asyncio.sleep(.08)
            self.assertEqual(received[-1]['value'], 1)
            self.assertLessEqual(len(received), 2)
        finally: await channel.stop()

    async def test_loss_reorder_timeout_and_stop_release(self):
        received = {}
        def apply(c): received[c['name']] = c.get('value', c.get('pressed'))
        channel = ControlChannel(apply).start()
        channel.submit(state(2))
        await asyncio.sleep(.03)
        self.assertFalse(channel.submit(state(1)))
        # última soltura perdida: ausência de heartbeat deve neutralizar
        await asyncio.sleep(.5)
        self.assertTrue(all(v == 0 for v in received.values()), received)
        channel.submit(state(3))
        await asyncio.sleep(.03)
        await channel.stop()
        self.assertTrue(all(v == 0 for v in received.values()), received)

    async def test_legacy_buttons_keep_edges_and_sequence(self):
        received = []
        channel = ControlChannel(received.append).start()
        try:
            press = json.dumps(dict(type='button', name='cross', pressed=True, seq=8))
            release = json.dumps(dict(type='button', name='cross', pressed=False, seq=9))
            self.assertTrue(channel.submit(press))
            self.assertFalse(channel.submit(press))
            self.assertTrue(channel.submit(release))
            self.assertFalse(channel.submit(press))
            await asyncio.wait_for(channel.queue.join(), 1)
            self.assertEqual([c['pressed'] for c in received], [True, False])
        finally: await channel.stop()

    async def test_abuse_closes_and_releases_instead_of_ignoring_release(self):
        received = {}
        def apply(c): received[c['name']] = c.get('value', c.get('pressed'))
        channel = ControlChannel(apply).start()
        channel.submit(state(1))
        await asyncio.sleep(.03)
        for seq in range(2, 2010): channel.submit(state(seq))
        await asyncio.sleep(.08)
        self.assertTrue(channel.closed)
        self.assertGreater(channel.rejected, 0)
        self.assertTrue(all(v == 0 for v in received.values()), received)
        await channel.stop()

    async def test_stop_waits_for_inflight_before_releasing(self):
        entered, finish = threading.Event(), threading.Event()
        received = []
        def apply(c):
            if c.get('pressed'):
                entered.set()
                finish.wait(1)
            received.append(c)
        channel = ControlChannel(apply).start()
        channel.submit(json.dumps(dict(type='button', name='cross', pressed=True)))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            stopping = asyncio.create_task(channel.stop())
            await asyncio.sleep(.01)
            self.assertFalse(stopping.done())
            finish.set()
            await asyncio.wait_for(stopping, 1)
            self.assertEqual([c['pressed'] for c in received], [True, False])
        finally:
            finish.set()
            await channel.stop()

    async def test_cancelled_close_does_not_cancel_driver_worker(self):
        entered, finish = threading.Event(), threading.Event()
        received = []
        def apply(c):
            if c.get('pressed'):
                entered.set()
                finish.wait(1)
            received.append(c)
        channel = ControlChannel(apply).start()
        channel.submit(json.dumps(dict(type='button', name='cross', pressed=True)))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            stopping = asyncio.create_task(channel.stop())
            await asyncio.sleep(.01)
            stopping.cancel()
            with self.assertRaises(asyncio.CancelledError): await stopping
            self.assertFalse(channel.worker.cancelled())
            finish.set()
            await asyncio.wait_for(channel.stop(), 1)
            self.assertEqual([c['pressed'] for c in received], [True, False])
        finally:
            finish.set()
            await channel.stop()

    def test_state_validation_blocks_special_and_nonfinite(self):
        for payload in (state(1, float('nan')), state(1, buttons=('ps',)), state(1, buttons=('touchpad',)),
                        state(True), '{\"type\":\"button\",\"name\":[]}', 'x' * 2049):
            with self.assertRaises(ControlProtocolError): parse_command(payload)

if __name__ == '__main__': unittest.main()


class Mel0132RateTest(unittest.IsolatedAsyncioTestCase):
    async def test_limiter_by_deadline_reaches_near_max_rate_and_keeps_last_value(self):
        # MEL-0132: com 1000 estados/s oferecidos, o limite por prazo deve aplicar perto de
        # 120 lotes/s (antes ~64/s no Windows) sem passar muito de 120 e sem perder o ultimo valor.
        applied = []
        last = {}
        def apply(c):
            if c['type'] == 'axis' and c['name'] == 'left_x':
                applied.append(time.perf_counter())
                last['v'] = c['value']
        ch = ControlChannel(apply, max_rate=120).start()
        t0 = time.perf_counter()
        seq = 0
        while time.perf_counter() - t0 < 2:
            seq += 1
            ch.submit(state(seq, value=(seq % 100) / 200 + .01))
            await asyncio.sleep(0.001)
        final = .987
        seq += 1
        ch.submit(state(seq, value=final))
        await asyncio.sleep(.2)
        await ch.stop()
        rate = len(applied) / 2.2
        self.assertGreaterEqual(rate, 80, rate)       # nao fica abaixo do patamar anterior (~64)
        self.assertLessEqual(rate, 135, rate)         # continua limitado
        self.assertEqual(last['v'], 0)                # neutralizado ao encerrar
        self.assertEqual(ch.rejected, 0)
