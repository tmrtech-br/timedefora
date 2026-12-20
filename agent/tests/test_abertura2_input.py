"""Regress?es offline: nenhum socket, banco ou console f?sico."""
import ast
import asyncio
import sys
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import nullcontext
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'agent'))
from consoleagent.runtime import ConsoleRuntime, Deps
from consoleagent.config import AgentConfig
from remoteplay.media.webrtc_control import ControlChannel, parse_command
import importlib.util
spec = importlib.util.spec_from_file_location('input_contract', ROOT / 'backend/app/gamebridge/contract.py')
contract = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = contract
spec.loader.exec_module(contract)
validate_command, AdapterError = contract.validate_command, contract.AdapterError

class InputValidation(unittest.TestCase):
    def test_http_rejects_invalid_types_and_extras_like_webrtc(self):
        invalid = [dict(type='button', name='cross', pressed=v) for v in ('false', 0, 1, None, [])]
        invalid += [dict(type='axis', name='left_x', value=v) for v in ('0.5', True, None, float('nan'), float('inf'), -float('inf'), 2)]
        invalid += [dict(type='axis', name='left_x', value=10**400),
                    dict(type='button', name='cross', input_policy={'share_button_enabled': True}),
                    dict(type='button', name='cross', surprise=True), dict(type='button', name=[]),
                    dict(type='button', name='cross', value=1),
                    dict(type='axis', name='left_x', value=0, pressed=False)]
        for command in invalid:
            with self.subTest(command=command):
                with self.assertRaises(AdapterError): validate_command(command)
                with self.assertRaises(ValueError): parse_command(json.dumps(command))

    def make_runtime(self):
        self.writes = []
        pad = SimpleNamespace(apply=self.writes.append, reset=lambda: self.writes.append('reset'), close=lambda: None)
        link = SimpleNamespace(running=True, new_pad=lambda: pad)
        r = ConsoleRuntime(AgentConfig('fake', 'fake', 'fake'), Deps(link))
        r.session_id = 'session'
        return r

    def test_share_default_blocked_including_full_state(self):
        r = self.make_runtime()
        for c in (dict(type='button', name='share', pressed=True),
                  dict(type='state', seq=1, buttons=['share'], axes=dict.fromkeys(('left_x','left_y','right_x','right_y'), 0))):
            with self.subTest(command=c):
                with self.assertRaises(PermissionError): r.input('session', c)
        self.assertEqual(self.writes, [])

    def test_late_old_connection_neutral_does_not_release_new_input(self):
        r = self.make_runtime()
        old = r.bind_input_channel('session')
        old(dict(type='button', name='cross', pressed=True))
        new = r.bind_input_channel('session')
        new(dict(type='button', name='cross', pressed=True))
        self.writes.clear()
        old(dict(type='button', name='cross', pressed=False))
        self.assertEqual(self.writes, [])

    def test_legacy_defaults_and_all_game_buttons_preserved(self):
        from remoteplay.media.webrtc_control import BUTTONS
        self.assertEqual(BUTTONS, contract.BUTTONS)
        for name in BUTTONS:
            c = dict(type='button', name=name)
            self.assertEqual(validate_command(c), parse_command(json.dumps(c)))
        for name in ('ps', 'home', 'guide', 'touchpad', 'touchpad_settings', 'create'):
            with self.subTest(name=name):
                with self.assertRaises(AdapterError): validate_command(dict(type='button', name=name))
                with self.assertRaises(ValueError): parse_command(json.dumps(dict(type='button', name=name)))

    def test_explicit_policy_and_snapshot_are_validated_before_pad(self):
        r = self.make_runtime()
        c = dict(type='state', seq=1, buttons=['share', 'options'], axes=dict.fromkeys(contract.AXES, 0))
        r.input('session', c, share_button_enabled=True)
        self.assertIn(dict(type='button', name='share', pressed=True), self.writes)
        self.writes.clear()
        for policy in (False, None, 'true', 1, {}):
            with self.subTest(policy=policy):
                with self.assertRaises(PermissionError): r.input('session', c, share_button_enabled=policy)
        for command in (dict(type='button', name='cross', pressed='false'),
                        dict(type='axis', name='left_x', value=float('nan'))):
            with self.assertRaises(ValueError): r.input('session', command)
        self.assertEqual(self.writes, [])

    def test_revoke_invalidates_connection_even_if_session_is_reactivated(self):
        r = self.make_runtime()
        old = r.bind_input_channel('session')
        old(dict(type='button', name='cross', pressed=True))
        r.revoke('session')
        r.session_id = 'session'  # backend antigo pode reativar a mesma sess?o
        self.writes.clear()
        old(dict(type='button', name='cross', pressed=True))
        self.assertEqual(self.writes, [])

    def test_channel_binding_does_not_reset_pad_owned_by_reconnect_script(self):
        r = self.make_runtime()
        r.pad = r.link.new_pad()
        r.job = SimpleNamespace(reconnect_session='session', state='running')
        callback = r.bind_input_channel('session')
        callback(dict(type='button', name='cross', pressed=True))
        self.assertEqual(self.writes, [])

    def test_stale_generation_is_ignored_before_command_validation(self):
        r = self.make_runtime()
        r.cfg.screen_guard_enabled = True
        r.video_generation = 2
        r.input('session', {}, generation=1)
        self.assertEqual(self.writes, [])

    def test_state_expansion_never_sends_touchpad_to_either_pad(self):
        from consoleagent.gamepad import VirtualPad, PLAYER_BLOCKED
        from consoleagent.links import DirectPad
        from remoteplay.media.webrtc_control import BUTTONS
        self.assertTrue(BUTTONS.isdisjoint(PLAYER_BLOCKED))
        virtual = VirtualPad.__new__(VirtualPad)  # sem driver ViGEmBus
        virtual._set, virtual._axis = Mock(), Mock()
        controller = SimpleNamespace(button=Mock(), stick=Mock())
        direct = DirectPad(controller)
        for pad in (virtual, direct):
            with self.subTest(pad=type(pad).__name__):
                r = self.make_runtime()
                r.pad = pad
                for buttons in ([], ['cross', 'options']):
                    r.input('session', dict(type='state', seq=1, buttons=buttons,
                                           axes=dict.fromkeys(contract.AXES, 0)))
                for pressed in (False, True):
                    with self.assertRaises(PermissionError):
                        pad.apply(dict(type='button', name='touchpad', pressed=pressed))
        self.assertEqual({call.args[0] for call in virtual._set.call_args_list}, BUTTONS)
        self.assertFalse(any(call.args[0] == 'TOUCHPAD' for call in controller.button.call_args_list))

    def test_snapshot_http_webrtc_parity(self):
        c = dict(type='state', seq=1, buttons=['cross', 'options'], axes=dict.fromkeys(contract.AXES, .5))
        self.assertEqual(validate_command(c), parse_command(json.dumps(c)))
        for change in (dict(seq=True), dict(buttons=['touchpad']), dict(buttons=['guide']),
                       dict(axes=dict.fromkeys(contract.AXES, float('inf'))), dict(extra=True)):
            invalid = {**c, **change}
            with self.subTest(change=change):
                with self.assertRaises(AdapterError): validate_command(invalid)
                with self.assertRaises(ValueError): parse_command(json.dumps(invalid))

    def test_snapshot_renews_each_control_but_legacy_renews_only_itself(self):
        channel = ControlChannel(lambda c: None)
        with patch('remoteplay.media.webrtc_control.time.monotonic', return_value=10):
            channel._apply_batch([dict(type='state', seq=1, buttons=['cross'], axes=dict.fromkeys(contract.AXES, .5))])
        with patch('remoteplay.media.webrtc_control.time.monotonic', return_value=10.3):
            channel._apply_batch([dict(type='axis', name='left_x', value=.5)])
        with patch('remoteplay.media.webrtc_control.time.monotonic', return_value=10.4):
            channel._expire()
        self.assertFalse(channel.applied[('button', 'cross')])
        self.assertEqual(channel.applied[('axis', 'left_x')], .5)
        self.assertEqual(channel.applied[('axis', 'right_x')], 0)

class LegacyLease(unittest.IsolatedAsyncioTestCase):
    async def test_other_commands_do_not_renew_held_button(self):
        received = {}
        def apply(c): received[c['name']] = c.get('value', c.get('pressed'))
        channel = ControlChannel(apply).start()
        try:
            channel.submit(json.dumps(dict(type='button', name='cross', pressed=True)))
            for seq in range(1, 13):
                channel.submit(json.dumps(dict(type='axis', name='left_x', value=.5, seq=seq)))
                await asyncio.sleep(.04)
            self.assertFalse(received['cross'])
            self.assertEqual(received['left_x'], .5)
        finally: await channel.stop()

    async def test_raw_share_policy_including_state_and_late_stop(self):
        for enabled in (False, True):
            r = InputValidation().make_runtime()
            writes = []
            r.d.link.new_pad = lambda: SimpleNamespace(apply=writes.append, reset=lambda: None)
            old = ControlChannel(r.bind_input_channel('session', share_button_enabled=enabled)).start()
            try:
                old.submit(json.dumps(dict(type='button', name='share', pressed=True)))
                await asyncio.wait_for(old.queue.join(), 1)
                old.submit(json.dumps(dict(type='state', seq=1, buttons=['share'], axes=dict.fromkeys(contract.AXES, 0))))
                await asyncio.wait_for(old.queue.join(), 1)
                self.assertEqual(any(c.get('name') == 'share' and c.get('pressed') for c in writes), enabled)
                new = ControlChannel(r.bind_input_channel('session')).start()
                try:
                    new.submit(json.dumps(dict(type='button', name='cross', pressed=True)))
                    await asyncio.wait_for(new.queue.join(), 1)
                    writes.clear()
                    await old.stop()
                    self.assertEqual(writes, [])
                finally: await new.stop()
            finally: await old.stop()


def production_function(path, name, namespace):
    """Executa a fun??o real com fronteiras dubladas, sem carregar drivers/DB/FastAPI.

    A AST s? seleciona a fun??o (inclusive closures); seu corpo n?o ? modificado.
    """
    tree = ast.parse((ROOT / path).read_text(encoding='utf-8'))
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, 'exec'), namespace)
    return namespace[name]


class TrustedPolicy(unittest.IsolatedAsyncioTestCase):
    async def test_agent_uses_authenticated_body_not_browser_offer(self):
        for policy, allowed in ((None, False), ({}, False), ({'share_button_enabled': 'true'}, False),
                                ({'share_button_enabled': True}, True)):
            r = InputValidation().make_runtime()
            callbacks = []
            async def answer(*args, **kwargs):
                callbacks.append(kwargs['on_input'])
                return {'type': 'answer', 'sdp': 'fake'}, ''
            fn = production_function('agent/consoleagent/server.py', '_webrtc', dict(
                rt=lambda *args: r, hub=SimpleNamespace(answer=answer),
                _result=lambda *args: args, WebRtcUnavailable=RuntimeError))
            await fn('console', 'session', {'type': 'offer', 'sdp': 'fake',
                                          'input_policy': {'share_button_enabled': True}},
                     {'input_policy': policy})
            command = dict(type='button', name='share', pressed=True)
            if allowed:
                callbacks[0](command)
            else:
                with self.assertRaises(PermissionError): callbacks[0](command)

    def test_agent_preserves_refusal_status_and_code(self):
        r = InputValidation().make_runtime()
        handle = production_function('agent/consoleagent/server.py', 'handle', dict(
            cfg=r.cfg, rt=lambda *a, **k: r, target_from=lambda *a: None,
            _error=lambda status, code, message: (status, code),
            _result=lambda *a: (200, 'ok')))
        for name in ('ps', 'home', 'guide', 'touchpad', 'touchpad_settings'):
            with self.subTest(name=name):
                self.assertEqual(handle('console', 'input', dict(session_id='session',
                    command=dict(type='button', name=name))), (403, 'blocked_command'))
        for command in (dict(type='button', name='unknown'),
                        dict(type='button', name='cross', pressed='false'),
                        dict(type='axis', name='left_x', value=float('inf'))):
            with self.subTest(command=command):
                self.assertEqual(handle('console', 'input', dict(session_id='session', command=command)),
                                 (400, 'invalid_command'))
        self.assertEqual(handle('console', 'input', dict(session_id='other',
            command=dict(type='button', name='cross'))), (403, 'input_revoked'))

    def test_backend_preserves_blocked_and_invalid_error_codes(self):
        for name in ('ps', 'home', 'guide', 'touchpad_settings'):
            with self.subTest(name=name):
                with self.assertRaises(AdapterError) as error:
                    validate_command(dict(type='button', name=name))
                self.assertEqual(error.exception.code, 'blocked_command')
        for name in ('unknown', 'touchpad'):
            with self.subTest(name=name):
                with self.assertRaises(AdapterError) as error:
                    validate_command(dict(type='button', name=name))
                self.assertEqual(error.exception.code, 'invalid_command')

    def test_backend_keeps_status_for_each_refusal(self):
        class AppError(Exception):
            def __init__(self, status, code, message): self.status, self.code = status, code
        def token_session(conn, sid, token):
            if token == 'revoked':
                raise AppError(403, 'input_revoked', 'revoked')
            return {'console_id': 'console'}
        ns = dict(tx=lambda: nullcontext(SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'console_down_since': None}))),
                  _token_session=token_session,
                  get_settings=lambda conn: {'share_button_enabled': False},
                  security=SimpleNamespace(rate_limit=Mock()), AdapterError=AdapterError,
                  AppError=AppError, validate_command=validate_command)
        send = production_function('backend/app/services/sessions.py', 'send_input', ns)
        cases = [('token', dict(type='button', name=name), 400, 'blocked_command')
                 for name in ('ps', 'home', 'guide', 'touchpad_settings', 'share')]
        cases += [('token', dict(type='button', name='unknown'), 400, 'invalid_command'),
                  ('token', dict(type='button', name='cross', pressed='false'), 400, 'invalid_command'),
                  ('revoked', dict(type='button', name='cross'), 403, 'input_revoked')]
        for token, command, status, code in cases:
            with self.subTest(token=token, command=command):
                with self.assertRaises(AppError) as error:
                    send('session', token, command)
                self.assertEqual((error.exception.status, error.exception.code), (status, code))

    def test_backend_overwrites_browser_policy_and_forwards_http_policy(self):
        class AppError(Exception):
            def __init__(self, status, code, message): self.status, self.code = status, code
        for enabled in (False, True):
            ref = SimpleNamespace(method='fake', settings={})
            sent = []
            result = SimpleNamespace(ok=True, data={'answer': {'type': 'answer', 'sdp': 'fake'}},
                                     message='', to_dict=lambda: {'ok': True})
            def forward(ref, sid, payload, *args):
                sent.append((dict(ref.settings['input_policy']), payload))
                return result
            conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: {'console_down_since': None}))
            ns = dict(tx=lambda: nullcontext(conn), _token_session=lambda *args, **kwargs: {'console_id': 'console'},
                      time=__import__('time'), log=Mock(),
                      profile_guard=SimpleNamespace(bind_session=lambda ref, s: ref), console_ref=lambda *args: ref,
                      get_settings=lambda conn: {'share_button_enabled': enabled},
                      security=SimpleNamespace(rate_limit=Mock()), AdapterError=AdapterError,
                      AppError=AppError, validate_command=validate_command,
                      get_adapter=lambda method: SimpleNamespace(webrtc_offer=forward, send_input=forward),
                      turn=SimpleNamespace(offer_servers=lambda sid, ticket: None))
            offer = production_function('backend/app/services/sessions.py', 'webrtc_offer', ns)
            offer('session', 'token', {'type': 'offer', 'sdp': 'fake',
                                     'input_policy': {'share_button_enabled': not enabled}})
            self.assertEqual(sent[-1], ({'share_button_enabled': enabled}, {'type': 'offer', 'sdp': 'fake'}))
            send = production_function('backend/app/services/sessions.py', 'send_input', ns)
            ns['security'].rate_limit.reset_mock()
            send('session', 'token', dict(type='button', name='share' if enabled else 'cross'))
            ns['security'].rate_limit.assert_called_once_with('input:session', 3600, 60)
            self.assertEqual(sent[-1][0], {'share_button_enabled': enabled})
            if not enabled:
                with self.assertRaises(AppError) as error:
                    send('session', 'token', dict(type='state', seq=1, buttons=['share'], axes=dict.fromkeys(contract.AXES, 0)))
                self.assertEqual(error.exception.code, 'blocked_command')
            before = len(sent)
            with self.assertRaises(AppError):
                send('session', 'token', dict(type='button', name='cross', pressed='false'))
            self.assertEqual(len(sent), before)

if __name__ == '__main__': unittest.main()
