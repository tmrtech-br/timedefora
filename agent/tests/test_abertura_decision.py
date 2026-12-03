"""Matriz da seção 4: relógio injetado, dados sintéticos e nenhum I/O."""
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from consoleagent.opening_decision import Expected, Observation, Sample, decide


class DecisionTests(unittest.TestCase):
    def setUp(self):
        no_network = patch('socket.socket', side_effect=AssertionError('decisão não pode abrir socket'))
        no_network.start()
        self.addCleanup(no_network.stop)
        self.expected = Expected('192.0.2.10', 'aabbccddeeff', 'PS4', 'CUSA00001', 7, 100.0)
        self.ddp = Observation('ddp', 'ok', 100.1, 100.2, 7, 'PS4', 'CUSA00001',
                               address='192.0.2.10', host_id='AA:BB:CC:DD:EE:FF', status_code='200')
        self.screen = Observation('screen', 'ok', 100.1, 100.3, 7, 'PS4',
                                  address='192.0.2.10', host_id='aabbccddeeff',
                                  context='gameplay', frame_at=100.2)
        self.previous = Sample(self.ddp, self.screen)
        self.current = Sample(replace(self.ddp, requested_at=100.5, received_at=100.6),
                              replace(self.screen, requested_at=100.5, received_at=100.7, frame_at=100.6))
        self.psn = Observation('psn', 'ok', 100.4, 100.6, 7, 'PS4', 'CUSA00001')

    def decide(self, current=None, **kwargs):
        options = dict(now=101.0, authorized=True, profile_valid=True, command_pending=False,
                       allow_ps4_without_psn=True, previous=self.previous)
        options.update(kwargs)
        return decide(self.expected, current or self.current, **options)

    def test_expected_ddp_and_safe_screen_confirm_reuse_without_boot(self):
        result = self.decide(psn=self.psn)
        self.assertEqual(result.state, 'confirmed')
        self.assertTrue(result.reuse_running)

    def test_every_matrix_row(self):
        cases = [
            ('menu PS', self.current.ddp, replace(self.current.screen, context='menu'), None, 'blocked'),
            ('central', self.current.ddp, replace(self.current.screen, context='central'), None, 'blocked'),
            ('store', self.current.ddp, replace(self.current.screen, context='store'), None, 'blocked'),
            ('perfis', self.current.ddp, replace(self.current.screen, context='profiles'), None, 'blocked'),
            ('outro aparelho', replace(self.current.ddp, host_id='112233445566'), self.current.screen, None, 'blocked'),
            ('outro IP', replace(self.current.ddp, address='192.0.2.99'), self.current.screen, None, 'blocked'),
            ('outro título', replace(self.current.ddp, title_id='CUSA00002'), self.current.screen, None, 'blocked'),
            ('ausente', replace(self.current.ddp, result='absent'), self.current.screen, self.psn, 'inconclusive'),
            ('timeout', replace(self.current.ddp, result='timeout'), self.current.screen, self.psn, 'inconclusive'),
            ('campo vazio', replace(self.current.ddp, title_id=''), self.current.screen, None, 'inconclusive'),
            ('sem host-id', replace(self.current.ddp, host_id=''), self.current.screen, None, 'inconclusive'),
            ('PSN divergente', self.current.ddp, self.current.screen, replace(self.psn, title_id='CUSA00002'), 'blocked'),
            ('PSN indisponível', self.current.ddp, self.current.screen, replace(self.psn, result='unavailable'), 'confirmed'),
            ('DDP ausente e vídeo desconhecido', replace(self.current.ddp, result='absent'),
             replace(self.current.screen, context='unknown'), self.psn, 'inconclusive'),
            ('cache', replace(self.current.ddp, requested_at=99.0), self.current.screen, None, 'inconclusive'),
            ('loading seguro', self.current.ddp, replace(self.current.screen, context='loading'), None, 'confirmed'),
            ('cutscene sem nome', self.current.ddp, replace(self.current.screen, context='cutscene'), None, 'confirmed'),
            ('crash', self.current.ddp, replace(self.current.screen, context='crash'), None, 'blocked'),
            ('erro', self.current.ddp, replace(self.current.screen, context='error'), None, 'blocked'),
            ('licença', self.current.ddp, replace(self.current.screen, context='license'), None, 'blocked'),
            ('fechamento confirmado', self.current.ddp, replace(self.current.screen, context='closed'), None, 'blocked'),
            ('vídeo ausente', self.current.ddp, replace(self.current.screen, result='absent'), None, 'inconclusive'),
            ('vídeo congelado', self.current.ddp, replace(self.current.screen, context='frozen'), None, 'inconclusive'),
            ('classificação desconhecida', self.current.ddp, replace(self.current.screen, context='unknown'), None, 'inconclusive'),
        ]
        for name, ddp, screen, psn, state in cases:
            with self.subTest(row=name):
                result = self.decide(Sample(ddp, screen), psn=psn)
                self.assertEqual(result.state, state)
                self.assertEqual(result.reuse_running, state == 'confirmed')

    def test_authority_profile_and_pending_never_release(self):
        for options in ({'authorized': False}, {'profile_valid': False}, {'command_pending': True},
                        {'authorized': 'true'}, {'command_pending': None}):
            with self.subTest(options=options):
                self.assertEqual(self.decide(**options).state, 'blocked')

    def test_two_distinct_samples_required_within_window(self):
        for previous in (None, self.current,
                         Sample(replace(self.ddp, generation=6), self.screen),
                         Sample(self.ddp, replace(self.screen, context='menu'))):
            with self.subTest(previous=previous):
                self.assertNotEqual(self.decide(previous=previous).state, 'confirmed')
        later = Sample(replace(self.current.ddp, requested_at=102.5, received_at=102.6),
                       replace(self.current.screen, requested_at=102.5, received_at=102.7, frame_at=102.6))
        self.assertEqual(self.decide(later, now=102.8).state, 'inconclusive')

    def test_invalid_timestamps_generation_source_and_frame(self):
        for change in ({'requested_at': 99.9}, {'received_at': 102}, {'requested_at': 100.8},
                       {'received_at': float('nan')}, {'requested_at': float('inf')},
                       {'generation': 6}, {'source': 'psn'}, {'requested_at': True}):
            with self.subTest(change=change):
                self.assertEqual(self.decide(Sample(replace(self.current.ddp, **change), self.current.screen)).state,
                                 'inconclusive')
        for frame_at in (None, 99.0, 100.4, 100.8, float('nan')):
            with self.subTest(frame=frame_at):
                self.assertEqual(self.decide(Sample(self.current.ddp, replace(self.current.screen, frame_at=frame_at))).state,
                                 'inconclusive')

    def test_expired_ddp_or_frame_cannot_release(self):
        self.assertEqual(self.decide(now=103.7).state, 'inconclusive')
        self.assertEqual(self.decide(now=102.2).state, 'inconclusive')
        current = Sample(self.current.ddp, replace(self.current.screen, requested_at=104, received_at=104.2, frame_at=104.1))
        self.assertEqual(self.decide(current, now=104.3).reason, 'ddp_stale_or_invalid')

    def test_missing_status_and_unknown_results_never_mean_closed(self):
        for change in ({'status_code': ''}, {'status_code': '620'}, {'result': 'invalid'},
                       {'result': 'closed'}, {'title_id': 'game name'}, {'title_id': None}):
            with self.subTest(change=change):
                decision = self.decide(Sample(replace(self.current.ddp, **change), self.current.screen))
                self.assertEqual(decision.state, 'inconclusive')
                self.assertNotIn('closed', decision.reason)

    def test_fresh_personal_overlay_blocks_even_when_ddp_is_unavailable(self):
        current = Sample(replace(self.current.ddp, result='timeout'),
                         replace(self.current.screen, context='personal_overlay'))
        self.assertEqual(self.decide(current).state, 'blocked')

    def test_video_from_another_session_device_or_platform_blocks(self):
        for change in ({'host_id': '112233445566'}, {'address': '192.0.2.99'}, {'platform': 'PS5'}):
            self.assertEqual(self.decide(Sample(self.current.ddp, replace(self.current.screen, **change))).state,
                             'blocked')

    def test_psn_cannot_replace_identity_and_unavailable_needs_policy(self):
        self.assertEqual(self.decide(allow_ps4_without_psn=False).state, 'inconclusive')
        self.assertEqual(self.decide(psn=replace(self.psn, platform='PS5')).state, 'blocked')
        self.assertEqual(self.decide(psn=replace(self.psn, requested_at=99)).state, 'inconclusive')
        self.assertEqual(self.decide(psn=replace(self.psn, result='ok', title_id='')).state, 'inconclusive')

    def test_title_normalization_and_family_independent_of_title_prefix(self):
        ddp = replace(self.current.ddp, title_id='cusa00001_00')
        self.assertEqual(self.decide(Sample(ddp, self.current.screen)).state, 'confirmed')
        self.expected = replace(self.expected, platform='PS5')
        previous = Sample(replace(self.ddp, platform='PS5'), replace(self.screen, platform='PS5'))
        current = Sample(replace(ddp, platform='PS5'), replace(self.current.screen, platform='PS5'))
        self.assertEqual(self.decide(current, previous=previous, psn=replace(self.psn, platform='PS5')).state, 'confirmed')
        self.assertEqual(self.decide(current, previous=previous).state, 'inconclusive')

    def test_bad_expected_identity_and_time_fail_closed(self):
        for change in ({'host_id': ''}, {'address': ''}, {'platform': 'other'}, {'title_id': 'name'},
                       {'generation': -1}, {'started_at': float('nan')}):
            with self.subTest(change=change):
                old = self.expected
                self.expected = replace(old, **change)
                self.assertNotEqual(self.decide().state, 'confirmed')
                self.expected = old
        self.assertEqual(self.decide(now=float('nan')).state, 'inconclusive')


if __name__ == '__main__':
    unittest.main()
