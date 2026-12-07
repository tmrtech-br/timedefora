import pytest
import socket
import struct

from consoleagent import secondscreen

from consoleagent import ps4_direct


def credential_file(tmp_path, data=b'encrypted'):
    path = tmp_path / 'Timedefora' / 'ps4-second-screen' / 'credencial.dpapi'
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    return str(tmp_path)


def test_le_credencial(tmp_path, monkeypatch):
    base = credential_file(tmp_path)
    monkeypatch.setattr(ps4_direct, '_unprotect', lambda data: b'a' * 64)
    monkeypatch.setenv('LOCALAPPDATA', base)
    assert ps4_direct.load_credential() == 'a' * 64


def test_ausente_devolve_none(tmp_path):
    assert ps4_direct.load_credential(str(tmp_path)) is None


@pytest.mark.parametrize('value', [b'', b'a' * 65, b'a b', b'\xff', b'a\n', OSError('secret')])
def test_invalida_devolve_none(tmp_path, monkeypatch, value):
    def unprotect(data):
        if isinstance(value, Exception):
            raise value
        return value
    monkeypatch.setattr(ps4_direct, '_unprotect', unprotect)
    assert ps4_direct.load_credential(credential_file(tmp_path)) is None


@pytest.mark.parametrize('size', [0, 65537])
def test_arquivo_grande_ou_vazio_devolve_none(tmp_path, monkeypatch, size):
    def forbidden(data):
        pytest.fail('DPAPI não deve ser chamado')
    monkeypatch.setattr(ps4_direct, '_unprotect', forbidden)
    assert ps4_direct.load_credential(credential_file(tmp_path, b'x' * size)) is None


@pytest.fixture(autouse=True)
def no_real_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('Rede ou DPAPI reais proibidos')
    monkeypatch.setattr(socket, 'create_connection', forbidden)
    monkeypatch.setattr(socket.socket, 'sendto', forbidden)
    monkeypatch.setattr(ps4_direct, '_unprotect', forbidden)


class IdentityCipher:
    def update(self, data):
        return data


class FakeSocket:
    def __init__(self, incoming=b''):
        self.incoming, self.sent, self.closed = incoming, [], False
        self.fail_boot = False

    def recv(self, n):
        if not self.incoming:
            raise TimeoutError('conteúdo privado fictício')
        chunk, self.incoming = self.incoming[:n], self.incoming[n:]
        return chunk

    def sendall(self, data):
        self.sent.append(data)
        if self.fail_boot and struct.unpack_from('<i', data, 4)[0] == secondscreen.BOOT:
            raise OSError('envio parcial fictício')

    def settimeout(self, timeout):
        pass

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def sendto(self, data, address):
        self.sent.append(data)


def response(kind, code):
    return struct.pack('<iiii', 16, kind, code, 0)


@pytest.fixture
def wire(monkeypatch):
    from cryptography.hazmat.primitives import ciphers
    hello = struct.pack('<iiiii', 36, secondscreen.HELLO, 0, 0, 0) + bytes(16)
    tcp = FakeSocket(hello + response(7, 0) + response(11, 0))
    udp = FakeSocket()
    monkeypatch.setattr(socket, 'socket', lambda *args: udp)
    monkeypatch.setattr(socket, 'create_connection', lambda *args, **kwargs: tcp)
    monkeypatch.setattr(secondscreen.time, 'sleep', lambda seconds: None)
    class Cipher:
        def __init__(self, *args):
            pass
        def encryptor(self):
            return IdentityCipher()
        decryptor = encryptor
    monkeypatch.setattr(ciphers, 'Cipher', Cipher)
    return tcp, udp, hello


def launch():
    return ps4_direct.launch('console.invalid', 'a' * 64, 'CUSA02902', lambda: None)


def boots(tcp):
    return [p for p in tcp.sent if struct.unpack_from('<i', p, 4)[0] == 10]


def test_aceito(wire):
    tcp, udp, _ = wire
    assert launch() == 'accepted'
    assert boots(tcp) == [(struct.pack('<ii', 24, 10) + b'CUSA02902'.ljust(16, b'\0')).ljust(32, b'\0')]
    assert len(next(p for p in tcp.sent if struct.unpack_from('<i', p, 4)[0] == 30)) == 384
    assert struct.unpack_from('<i', tcp.sent[-1], 4)[0] == 4
    assert tcp.closed


def test_so_launch_sem_wakeup(wire):
    assert launch() == 'accepted'
    assert len(wire[1].sent) == 1
    assert wire[1].sent[0].startswith(b'LAUNCH ')


def test_login_recusado_nao_envia_boot(wire):
    tcp, _, hello = wire
    tcp.incoming = hello + response(7, 20)
    assert launch() == 'not_sent'
    assert not boots(tcp)
    assert tcp.closed


def test_codigo_de_abertura_nao_zero(wire):
    tcp, _, hello = wire
    tcp.incoming = hello + response(7, 0) + response(11, 1)
    assert launch() == 'not_sent'
    assert len(boots(tcp)) == 1


@pytest.mark.parametrize('partial', [False, True])
def test_timeout_apos_envio(wire, partial):
    tcp, _, hello = wire
    tcp.incoming = hello + response(7, 0)
    tcp.fail_boot = partial
    assert launch() == 'uncertain'
    assert len(boots(tcp)) == 1


def test_cancelado_antes_do_envio(wire):
    class Stop(Exception):
        pass
    def cancel():
        raise Stop()
    with pytest.raises(Stop):
        ps4_direct.launch('console.invalid', 'a', 'CUSA02902', cancel)
    assert not boots(wire[0])
    assert struct.unpack_from('<i', wire[0].sent[-1], 4)[0] == 4


@pytest.mark.parametrize('title', ['cusa02902', 'PPSA01234', '', 'CUSA02902\n'])
def test_titulo_invalido_nao_abre_socket(title):
    assert ps4_direct.launch('console.invalid', 'a', title, lambda: None) == 'not_sent'


def test_nao_reenvia_boot(wire):
    session = secondscreen.Session('console.invalid', 'a', launch_only=True)
    try:
        session.open()
        session.boot('CUSA02902')
        with pytest.raises(secondscreen.SecondScreenError):
            session.boot('CUSA02902')
        assert len(boots(wire[0])) == 1
    finally:
        session.close()


def test_system_boot_preserva_normalizacao(wire, monkeypatch):
    from consoleagent.runtime import System, Target
    target = Target('console', 'lan', 'console.invalid', 'PS4', 'console', 'console')
    system = System(target)
    monkeypatch.setattr(system, 'host', lambda: ('console.invalid', 'console-ficticio'))
    system.boot(' cusa02902 ')
    assert boots(wire[0]) == [
        (struct.pack('<ii', 24, 10) + b'CUSA02902'.ljust(16, b'\0')).ljust(32, b'\0')]


def test_system_boot_preserva_mensagem_de_recusa(wire, monkeypatch):
    from consoleagent.runtime import System, Target, Fail
    tcp, _, hello = wire
    tcp.incoming = hello + response(7, 0) + response(11, 42)
    target = Target('console', 'lan', 'console.invalid', 'PS4', 'console', 'console')
    system = System(target)
    monkeypatch.setattr(system, 'host', lambda: ('console.invalid', 'console-ficticio'))
    with pytest.raises(Fail) as error:
        system.boot('CUSA02902')
    assert str(error.value) == ('O PS4 não abriu o jogo CUSA02902 (código 42). '
                                'O jogo está instalado neste console?')


@pytest.fixture
def runtime_rig(monkeypatch):
    from types import SimpleNamespace as NS
    from consoleagent import runtime as rt, presence, standard_flow
    from consoleagent.config import AgentConfig
    rig = NS(now=0., sent=False, outcome='accepted', confirmed=True, nav=[], calls=[],
             initial=presence.Presence(None), credential='a', lan_ok=True, video=True,
             on_login=lambda: None, evidence=[], psn=False, psn_online=False,
             local_title='', external=False, reads=[])
    def sleep(seconds):
        rig.now += seconds
    link = NS(frame=lambda: NS(ok=rig.video, image=None))
    cfg = AgentConfig('fake', 'fake', 'fake', game_settle_seconds=0)
    # A ausência da chave é verificada separadamente.
    cfg.ps4_direct_launch_enabled = True
    runtime = rt.ConsoleRuntime(cfg, rt.Deps(link, sleep=sleep))
    job = rt.Job('prepare', 'jogo', reservation_id='reservation-ficticia')
    runtime.job = job
    runtime._current.job = job
    target = rt.Target('console', 'lan', 'console.invalid', 'PS4', 'console', 'console')
    game = dict(title_id='CUSA02902', title='Jogo fictício', slug='jogo')
    def read():
        if rig.sent:
            return presence.Presence(None, 'CUSA02902' if rig.confirmed else '', 'Jogo fictício', 'lan')
        return rig.initial
    def host():
        if not rig.lan_ok:
            raise rt.Fail('Indisponível')
        from ipaddress import IPv4Address
        # Endereço externo reservado para documentação; nenhum console real.
        return str(IPv4Address(0xC0000201 if rig.external else 0x0A000001)), 'console'
    lan = NS(host=host, running_app=lambda: (rig.local_title or read().title_id, read().title_name))
    monkeypatch.setattr(rt, 'System', lambda *args: lan)
    class Reader:
        def __init__(self, psn=None, lan=None):
            self.lan, self.psn = lan, psn
        def read(self):
            rig.reads.append(True)
            if rig.psn and self.psn:
                return presence.Presence(rig.psn_online, source='psn')
            if rig.local_title:
                return presence.Presence(None, rig.local_title, source='lan')
            return read()
    monkeypatch.setattr(presence, 'StateReader', Reader)
    monkeypatch.setattr(rt.time, 'monotonic', lambda: rig.now)
    monkeypatch.setattr(ps4_direct, 'load_credential', lambda: rig.credential)
    def direct(host, credential, title, before_send):
        rig.calls.append(title)
        rig.on_login()
        before_send()
        rig.sent = True
        return rig.outcome
    monkeypatch.setattr(ps4_direct, 'launch', direct)
    def navigate(*args, **kwargs):
        rig.nav.append(True)
        return standard_flow.FlowResult('CUSA02902', 'Jogo fictício', 'menu', 1, 'Aberto')
    monkeypatch.setattr(standard_flow, 'open_game', navigate)
    monkeypatch.setattr(runtime, 'ensure_pad', lambda: None)
    monkeypatch.setattr(runtime, '_evidence', lambda: rig.evidence.append(True) or 'imagem-ficticia')
    rig.runtime, rig.cfg, rig.job, rig.target, rig.game = runtime, cfg, job, target, game
    rig.run = lambda: runtime._standard_open(target, job, game, 'Jogo fictício')
    return rig


def test_chave_desligada_navega(runtime_rig):
    from consoleagent.config import AgentConfig
    r = runtime_rig
    r.cfg.ps4_direct_launch_enabled = AgentConfig('fake', 'fake', 'fake').ps4_direct_launch_enabled
    r.run()
    assert r.nav and not r.calls


def test_confirmado_nao_navega(runtime_rig):
    r = runtime_rig
    r.run()
    assert not r.nav
    assert r.job.data['path'] == 'direto PS4'
    assert r.job.data['tile'] == 0


def test_not_sent_navega(runtime_rig):
    r = runtime_rig
    r.outcome = 'not_sent'
    r.run()
    assert r.nav


def test_uncertain_confirmado(runtime_rig):
    r = runtime_rig
    r.outcome = 'uncertain'
    r.run()
    assert r.job.data['path'] == 'direto PS4' and not r.nav


@pytest.mark.parametrize('outcome', ['accepted', 'uncertain'])
def test_sem_confirmacao_falha_sem_navegar(runtime_rig, outcome):
    from consoleagent.runtime import Fail
    r = runtime_rig
    r.outcome, r.confirmed = outcome, False
    with pytest.raises(Fail):
        r.run()
    assert not r.nav and len(r.calls) == 1
    assert r.now == 45


@pytest.mark.parametrize('condition', ['woke', 'outro', 'ilegivel', 'aberto', 'guard', 'credencial', 'lan', 'PS5', 'titulo'])
def test_condicoes_que_nao_tentam(runtime_rig, condition):
    from consoleagent.presence import Presence
    r = runtime_rig
    if condition == 'woke':
        r.runtime.woke = True
    elif condition == 'outro':
        r.initial = Presence(True, 'CUSA12345')
    elif condition == 'ilegivel':
        r.initial = None
    elif condition == 'aberto':
        r.initial = Presence(True, 'CUSA02902')
    elif condition == 'guard':
        r.cfg.screen_guard_enabled = True
    elif condition == 'credencial':
        r.credential = None
    elif condition == 'lan':
        r.lan_ok = False
    elif condition == 'PS5':
        r.target.platform = 'PS5'
    elif condition == 'titulo':
        r.game['title_id'] = ''
    r.run()
    assert not r.calls and r.nav


@pytest.mark.parametrize('change', ['cancel', 'session', 'activation', 'replaced'])
def test_cancelado_no_before_send(runtime_rig, change):
    from consoleagent.runtime import Cancelled, Fail
    r = runtime_rig
    def invalidate():
        if change == 'cancel':
            r.job.cancelled.set()
        elif change == 'session':
            r.runtime.session_id = 'sessao-ficticia'
        elif change == 'activation':
            r.job.activation_session = 'sessao-ficticia'
        else:
            r.runtime.job = None
    r.on_login = invalidate
    with pytest.raises((Cancelled, Fail)):
        r.run()
    assert not r.sent and not r.nav


@pytest.mark.parametrize('authorization', ['unpaid', 'session', 'force', 'recovery'])
def test_sem_autorizacao_nao_envia(runtime_rig, authorization):
    r = runtime_rig
    if authorization == 'unpaid':
        r.job.reservation_id = ''
    elif authorization == 'session':
        r.runtime.session_id = 'sessao-ficticia'
    elif authorization == 'force':
        r.game['force'] = True
    else:
        r.game['recovery_session_id'] = 'sessao-ficticia'
    r.run()
    assert not r.calls and r.nav


def test_cancelado_antes_do_launch_continua_subindo(runtime_rig):
    from consoleagent.runtime import Cancelled
    r = runtime_rig
    r.job.cancelled.set()
    with pytest.raises(Cancelled):
        r.run()
    assert not r.calls and not r.nav


@pytest.mark.parametrize('online', [False, True])
def test_psn_offline_ou_atrasada_confirma_pela_lan(runtime_rig, online):
    r = runtime_rig
    r.psn, r.target.psn_account_id = True, 'conta-ficticia'
    r.psn_online = online
    r.run()
    assert r.job.data['path'] == 'direto PS4' and not r.nav


def test_host_externo_nao_tenta(runtime_rig):
    r = runtime_rig
    r.external = True
    r.run()
    assert r.nav and not r.calls


def test_host_cadastrado_externo_nao_consulta_estado(runtime_rig):
    r = runtime_rig
    r.target.local_host = 'externo.invalid'
    r.run()
    assert r.nav and not r.calls and not r.reads


def test_psn_atrasada_nao_esconde_outro_jogo(runtime_rig):
    r = runtime_rig
    r.psn, r.psn_online, r.target.psn_account_id = True, True, 'conta-ficticia'
    r.local_title = 'CUSA12345'
    r.run()
    assert r.nav and not r.calls


def test_sem_imagem_nao_libera(runtime_rig):
    from consoleagent.runtime import Fail
    r = runtime_rig
    r.video = False
    with pytest.raises(Fail):
        r.run()
    assert not r.nav


def test_reconhecer_preserva_print(runtime_rig):
    r = runtime_rig
    r.game.update(detect=True, force=True)
    r.job.reservation_id = ''
    r.run()
    assert r.job.data['path'] == 'direto PS4'
    assert r.job.data['screenshot'] == 'imagem-ficticia'
    assert r.evidence and not r.nav


@pytest.mark.parametrize('value', ['false', 0, 1, None])
def test_config_chave_exige_booleano(tmp_path, value):
    import json
    from consoleagent.config import load, ConfigError
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='fake', agent_token='fake', api_to_agent_token='fake',
                                    ps4_direct_launch_enabled=value)), encoding='utf-8')
    with pytest.raises(ConfigError, match='ps4_direct_launch_enabled'):
        load(path)


def test_log_console_sem_ip_local(runtime_rig, caplog):
    r = runtime_rig
    r.target.route = 'internet_psn'
    r.target.local_host = ''
    with caplog.at_level('INFO', logger='consoleagent.runtime'):
        r.run()
    assert not r.calls and r.nav
    assert 'abertura direta PS4: não tentada (console sem IP local)' in caplog.messages


@pytest.mark.parametrize('outcome', ['accepted', 'not_sent'])
def test_log_abertura_tentada_nao_registra_nao_tentada(runtime_rig, caplog, outcome):
    r = runtime_rig
    r.outcome = outcome
    with caplog.at_level('INFO', logger='consoleagent.runtime'):
        r.run()
    assert len(r.calls) == 1
    assert not any('não tentada' in message for message in caplog.messages)


def test_log_ps5_sem_linha(runtime_rig, caplog):
    r = runtime_rig
    r.target.platform = 'PS5'
    with caplog.at_level('INFO', logger='consoleagent.runtime'):
        r.run()
    assert not r.calls and r.nav
    assert not any('abertura direta PS4' in message for message in caplog.messages)


def test_log_chave_desligada(runtime_rig, caplog):
    r = runtime_rig
    r.cfg.ps4_direct_launch_enabled = False
    with caplog.at_level('INFO', logger='consoleagent.runtime'):
        r.run()
    assert not r.calls and r.nav
    assert 'abertura direta PS4: não tentada (chave desligada)' in caplog.messages
