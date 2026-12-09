import unittest

from consoleagent.fps_adapter import FpsController


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def make():
    c = Clock()
    return c, FpsController(c)


def feed_good(c, ctl, seconds, bps=9_000_000, step=1.0):
    out = None
    for _ in range(int(seconds / step)):
        c.t += step
        r = ctl.on_remb(bps)
        out = r or out
    return out


class FpsControllerTest(unittest.TestCase):
    def test_starts_30_and_stays_without_remb(self):
        c, ctl = make()
        c.t += 500
        self.assertIsNone(ctl.evaluate())
        self.assertEqual(ctl.fps, 30)

    def test_rises_only_after_sustained_good_band(self):
        c, ctl = make()
        self.assertIsNone(feed_good(c, ctl, 20))
        self.assertEqual(feed_good(c, ctl, 10), 60)

    def test_medium_band_does_not_rise(self):
        c, ctl = make()
        self.assertIsNone(feed_good(c, ctl, 120, bps=6_000_000))

    def test_drops_after_low_remb_two_seconds(self):
        c, ctl = make()
        feed_good(c, ctl, 30)
        c.t += 1
        self.assertIsNone(ctl.on_remb(3_000_000))
        c.t += 2.1
        self.assertEqual(ctl.on_remb(3_000_000), 30)
        self.assertEqual(ctl.reason, 'banda_baixa')

    def test_short_dip_does_not_drop(self):
        c, ctl = make()
        feed_good(c, ctl, 30)
        c.t += 0.5
        ctl.on_remb(3_000_000)
        c.t += 0.5
        self.assertIsNone(ctl.on_remb(9_000_000))
        self.assertEqual(ctl.fps, 60)

    def test_drops_on_two_lossy_reports(self):
        c, ctl = make()
        feed_good(c, ctl, 30)
        self.assertIsNone(ctl.on_loss(20))
        self.assertEqual(ctl.on_loss(20), 30)
        self.assertEqual(ctl.reason, 'perda')

    def test_single_lossy_report_ignored(self):
        c, ctl = make()
        feed_good(c, ctl, 30)
        ctl.on_loss(20)
        ctl.on_loss(0)
        self.assertEqual(ctl.fps, 60)

    def test_loss_blocks_rise(self):
        c, ctl = make()
        feed_good(c, ctl, 10)
        ctl.on_loss(30)
        self.assertIsNone(feed_good(c, ctl, 20))

    def test_flapping_backs_off(self):
        c, ctl = make()
        feed_good(c, ctl, 30)
        self.assertEqual(ctl.fps, 60)
        c.t += 1
        ctl.on_remb(1_000_000)
        c.t += 3
        self.assertEqual(ctl.on_remb(1_000_000), 30)
        self.assertEqual(ctl.up_seconds, 50.0)
        self.assertIsNone(feed_good(c, ctl, 40))
        self.assertEqual(feed_good(c, ctl, 20), 60)

    def test_stale_remb_does_not_rise(self):
        c, ctl = make()
        feed_good(c, ctl, 20)
        c.t += 15
        self.assertIsNone(ctl.evaluate())


if __name__ == '__main__':
    unittest.main()


class AttachTest(unittest.TestCase):
    def test_remb_and_loss_drive_track_rate(self):
        import asyncio
        from types import SimpleNamespace as NS

        from aiortc import rtp

        from consoleagent.webrtc import attach_fps_adapter

        c, ctl = make()
        seen = []

        async def original(packet):
            seen.append(packet)

        sender = NS(_ssrc=7, _handle_rtcp_packet=original)
        track = NS(frame_rate=60)
        attach_fps_adapter(sender, track, ctl)
        self.assertEqual(track.frame_rate, 30)

        def remb(bps):
            return rtp.RtcpPsfbPacket(fmt=rtp.RTCP_PSFB_APP, ssrc=1, media_ssrc=0,
                                      fci=rtp.pack_remb_fci(bps, [7]))

        async def run():
            for _ in range(30):
                c.t += 1
                await sender._handle_rtcp_packet(remb(9_000_000))
            self.assertEqual(track.frame_rate, 60)
            bad = rtp.RtcpRrPacket(ssrc=1, reports=[rtp.RtcpReceiverInfo(
                ssrc=7, fraction_lost=30, packets_lost=5, highest_sequence=1, jitter=0, lsr=0, dlsr=0)])
            await sender._handle_rtcp_packet(bad)
            await sender._handle_rtcp_packet(bad)
            self.assertEqual(track.frame_rate, 30)

        asyncio.run(run())
        self.assertEqual(len(seen), 32)   # o aiortc continua recebendo tudo


class ConfigTest(unittest.TestCase):
    def test_flag_default_off_and_validated(self):
        import json, tempfile, os
        from consoleagent.config import AgentConfig, ConfigError, load
        from consoleagent.webrtc import WebRtcHub
        self.assertIs(AgentConfig('', '', '').video_fps_adaptive_enabled, False)
        self.assertIs(WebRtcHub().video_fps_adaptive_enabled, False)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'c.json')
            with open(path, 'w') as f:
                json.dump({'api_url': 'x', 'agent_token': 't', 'api_to_agent_token': 'u',
                           'video_fps_adaptive_enabled': 'sim'}, f)
            with self.assertRaises(ConfigError):
                load(path)
