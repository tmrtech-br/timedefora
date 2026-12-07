"""Fluxo padrão de abertura do jogo (sem hardware): um PS4 simulado reage aos botões e informa o estado."""
import pytest

from consoleagent.presence import Presence, StateReader, normalize_title, parse_profile2
from consoleagent.standard_flow import FlowError, open_game


class FakePS4:
    """Telas: welcome → perfis → home → jogo. Fila do menu: 0 = Store, 1 = Novidades, 2.. = jogos (mais recente primeiro)."""

    def __init__(self, screen='welcome', recent=('CUSA05904', 'CUSA00411'), running='', appear_offline=False):
        self.screen, self.recent, self.running = screen, list(recent), running
        self.appear_offline, self.focus, self.presses, self.dialog, self.drop = appear_offline, 0, [], None, []
        self.names = {'APP-PSPLUS': 'PlayStation Plus Games', 'CUSA05904': 'Far cry@ 5'}
        if running:
            self.recent.remove(running) if running in self.recent else None
            self.recent.insert(0, running)

    # controle
    def press(self, name, hold=0.12):
        self.presses.append(name)
        if self.drop and name in self.drop:              # toque perdido pela rede
            self.drop.remove(name)
            return
        if self.screen == 'options':                     # menu de opções do jogo aberto
            self.screen = 'closing' if name == 'cross' else 'home'
            return
        if self.screen == 'closing':                     # "O aplicativo será fechado" → OK
            if name == 'cross':
                self.running = ''
            self.screen = 'home'
            return
        if self.dialog:
            if name == 'cross':
                self._launch(self.dialog)
            self.dialog = None
            return
        if self.screen == 'welcome':
            if name == 'ps':                              # "pressione PS" → perfis
                self.screen = 'profiles'
        elif self.screen == 'profiles':
            if name == 'cross':
                self.screen, self.focus = 'home', 1      # após o perfil: foco em Novidades
        elif self.screen in ('game', 'app') and name == 'ps':
            self.screen, self.focus = 'home', 2          # volta ao menu com foco no jogo aberto
        elif self.screen == 'home':
            if name == 'options' and self.running and self.focus >= 2 and self.recent[self.focus - 2] == self.running:
                self.screen = 'options'
            elif name == 'dpad_left':
                self.focus = max(0, self.focus - 1)
            elif name == 'dpad_right':
                self.focus = min(len(self.recent) + 1, self.focus + 1)
            elif name == 'cross' and self.focus >= 2:
                chosen = self.recent[self.focus - 2]
                if chosen.startswith('APP'):                 # ícone de aplicativo (ex.: PlayStation Plus): não informa jogo
                    self.screen = 'app'
                    self.recent.remove(chosen)
                    self.recent.insert(0, chosen)               # app usado também vai para o início da fila
                    return
                if chosen == self.running:
                    self.screen = 'game'
                elif self.running:
                    self.dialog = chosen                  # "Fechar o aplicativo atual?"
                else:
                    self._launch(chosen)

    def _launch(self, title):
        self.running, self.screen = title, 'game'
        self.recent.remove(title)
        self.recent.insert(0, title)

    def focused_name(self):
        """Nome grande do ícone em foco (o que o OCR lê no menu)."""
        if self.screen != 'home':
            return ''
        row = ['PlayStation Store', 'Novidades'] + [self.names.get(t, 'Jogo ' + t) for t in self.recent]
        return row[min(self.focus, len(row) - 1)]

    def screen_text(self):
        if self.screen == 'closing':
            return ['O aplicativo será fechado.', 'OK']
        return ['Fechar aplicativo', 'Informações'] if self.screen == 'options' else []

    def image(self):
        """Imagem da tela: muda quando sai do menu (jogo ou aplicativo aberto)."""
        from PIL import Image
        return Image.new('L', (64, 36), 200 if self.screen in ('game', 'app') else 30)

    # estado (presença)
    def read(self):
        online = self.screen not in ('welcome', 'profiles') and not self.appear_offline
        name = self.names.get(self.running, 'Jogo ' + self.running) if self.running else ''
        return Presence(online, self.running if online else '', name, 'psn')


def run(ps4, expected='CUSA05904', **kw):
    kw.setdefault('screen', ps4.image)
    clock = [0.0]

    def sleep(s):
        clock[0] += s

    return open_game(ps4, StateReader(ps4), lambda: True, expected, sleep=sleep, clock=lambda: clock[0], settle=0, **kw)


def test_caminhos_1_e_2_seleciona_o_perfil_e_abre_o_ultimo_jogo():
    ps4 = FakePS4('welcome')
    r = run(ps4)
    assert r.title_id == 'CUSA05904' and r.path == 'perfil+menu' and r.tile == 1
    assert ps4.presses[:2] == ['ps', 'cross'] and ps4.presses.count('ps') == 1
    assert 'dpad_left' not in ps4.presses                 # depois do perfil o foco já está em "Novidades"


def test_caminho_3_no_menu_abre_o_jogo():
    ps4 = FakePS4('home')
    ps4.focus = 3                                         # foco em qualquer lugar do menu
    r = run(ps4)
    assert r.title_id == 'CUSA05904' and r.path == 'menu'


def test_jogo_certo_ja_aberto_nao_aperta_nada():
    ps4 = FakePS4('game', running='CUSA05904')
    r = run(ps4)
    assert r.path == 'já aberto' and ps4.presses == []


def test_novidades_avanca_mesmo_se_o_primeiro_toque_se_perder():
    ps4 = FakePS4('home')
    ps4.focus = 1
    ps4.drop = ['dpad_right']
    result = run(ps4, read_name=ps4.focused_name, title_name='Far Cry 5')
    assert result.title_id == 'CUSA05904' and ps4.screen == 'game'
    assert ps4.presses == ['dpad_right', 'dpad_right', 'cross']


def test_jogo_em_execucao_e_retomado_quando_o_console_exibe_novidades():
    ps4 = FakePS4('home', running='CUSA05904')
    ps4.focus = 1
    result = run(ps4, read_name=ps4.focused_name, title_name='Far Cry 5')
    assert result.path == 'já aberto' and ps4.screen == 'game'
    assert ps4.presses == ['dpad_right', 'cross']


def test_outro_jogo_aberto_fecha_e_abre_o_certo():
    ps4 = FakePS4('game', recent=('CUSA05904', 'CUSA00411'), running='CUSA00411')
    r = run(ps4)
    assert r.title_id == 'CUSA05904' and r.tile == 2 and r.path == 'outro jogo fechado'


def test_jogo_esperado_nao_e_o_ultimo_tenta_os_proximos_icones():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    r = run(ps4)
    assert r.title_id == 'CUSA05904' and r.tile == 2


def test_perfil_aparecendo_offline_falha_com_orientacao():
    with pytest.raises(FlowError, match='status "Online"'):
        run(FakePS4('welcome', appear_offline=True))


def test_jogo_fora_dos_ultimos_icones_falha():
    with pytest.raises(FlowError, match='não estava entre'):
        run(FakePS4('home', recent=('CUSA00411', 'CUSA00001', 'CUSA00002', 'CUSA00003', 'CUSA00004')), max_tiles=3)


def test_reconhecer_abre_o_ultimo_jogo_e_informa():
    ps4 = FakePS4('welcome', recent=('CUSA00411',))
    r = run(ps4, expected='', detect=True)
    assert r.title_id == 'CUSA00411' and r.title_name == 'Jogo CUSA00411'


def test_le_a_presenca_da_psn_e_normaliza_o_codigo():
    p = parse_profile2({'profile': {'onlineId': 'x', 'primaryOnlineStatus': 'online', 'presences': [
        {'onlineStatus': 'online', 'platform': 'PS4', 'npTitleId': 'CUSA05904_00', 'titleName': 'Far Cry® 5'}]}})
    assert (p.online, p.title_id, p.title_name) == (True, 'CUSA05904', 'Far Cry® 5')
    p = parse_profile2({'profile': {'presences': [{'onlineStatus': 'offline'}]}})
    assert p.online is False and p.title_id == ''
    assert normalize_title('ppsa01234_00') == 'PPSA01234' and normalize_title('lixo') == ''


def test_falha_da_psn_nao_vira_offline():
    from consoleagent.presence import PsnPresence

    async def fetch(url):
        return 403, None
    assert PsnPresence('conta', fetch=fetch).read() is None


def test_toque_perdido_pela_rede_refaz_a_navegacao():
    ps4 = FakePS4('home')
    ps4.drop = ['cross']                                  # o primeiro ✕ no ícone se perde
    r = run(ps4)
    assert r.title_id == 'CUSA05904' and r.tile == 1


def test_reconhecer_pelo_nome_fecha_o_errado_e_tenta_o_proximo():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    r = run(ps4, expected='', detect=True, expected_name='Far Cry 5')
    assert r.title_id == 'CUSA05904' and r.tile == 2
    assert [s['title_id'] for s in r.seen] == ['CUSA00411', 'CUSA05904']


def test_reconhecer_sem_achar_o_nome_lista_os_jogos_abertos():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA00001'))
    try:
        run(ps4, expected='', detect=True, expected_name='Far Cry 5', max_tiles=2)
        raise AssertionError('deveria falhar')
    except FlowError as e:
        assert [s['title_id'] for s in e.seen] == ['CUSA00411', 'CUSA00001'] and 'Jogos abertos' in str(e)


def test_nomes_do_console_e_do_cadastro():
    from consoleagent.standard_flow import names_match
    assert names_match('Far Cry® 5', 'Far Cry 5') and names_match('FIFA 16', 'Fifa 16')
    assert not names_match('Far Cry® 4', 'Far Cry 5') and not names_match('', 'x')


def test_conta_vinculada_diferente_do_perfil_em_uso_orienta():
    ps4 = FakePS4('home', appear_offline=True)            # conta vinculada nunca aparece online
    try:
        run(ps4, start='menu')
        raise AssertionError('deveria falhar')
    except FlowError as e:
        assert 'perfil em uso no console precisa ser essa conta' in str(e)
    assert ps4.presses == []                               # avisa antes de abrir qualquer jogo


def test_usuario_informa_que_esta_no_menu_pula_o_perfil():
    ps4 = FakePS4('home')
    r = run(ps4, start='menu')
    assert r.path == 'menu' and r.title_id == 'CUSA05904'


def test_para_no_primeiro_icone_que_nao_e_jogo():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA00001', 'APP-PSPLUS', 'CUSA05904'))
    try:
        run(ps4, expected='', detect=True, expected_name='TESTEPROPRIETARIO', max_tiles=5)
        raise AssertionError('deveria falhar')
    except FlowError as e:
        assert [s['title_id'] for s in e.seen] == ['CUSA00411', 'CUSA00001'] and 'Jogos abertos' in str(e)
    assert ps4.screen == 'home'                           # voltou ao menu depois do aplicativo


def _name_run(ps4, **kw):
    return run(ps4, read_name=ps4.focused_name, read_screen=ps4.screen_text, **kw)


@pytest.mark.parametrize('wanted_name', ['Nome digitado errado', 'Jogo CUSA00411'])
def test_reconhecer_codigo_prevalece_sobre_nome_e_fecha_errado(wanted_name):
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    result = _name_run(ps4, detect=True, expected_name=wanted_name, max_tiles=2)
    assert (result.title_id, result.title_name) == ('CUSA05904', 'Far cry@ 5')
    assert [s['title_id'] for s in result.seen] == ['CUSA00411', 'CUSA05904']
    assert ps4.presses.count('options') == 1 and ps4.dialog is None
    assert ps4.running == 'CUSA05904'


def test_reconhecer_codigo_ausente_nao_aceita_nome_igual_e_respeita_limite():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    with pytest.raises(FlowError, match='CUSA05904') as error:
        _name_run(ps4, detect=True, expected_name='Jogo CUSA00411', max_tiles=1)
    assert error.value.seen == [{'title_id': 'CUSA00411', 'title_name': 'Jogo CUSA00411'}]
    assert ps4.running == '' and ps4.presses.count('options') == 1


def test_reconhecer_codigo_ja_aberto_ignora_nome_errado():
    ps4 = FakePS4('game', running='CUSA05904')
    result = _name_run(ps4, detect=True, expected_name='Nome errado')
    assert result.title_id == 'CUSA05904' and result.title_name == 'Far cry@ 5'
    assert result.path == 'já aberto' and ps4.presses == []


def test_reconhecer_codigo_tenta_nome_parecido_primeiro():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904', 'CUSA00002'))
    result = _name_run(ps4, detect=True, expected_name='Far Cry 5', max_tiles=2)
    assert [s['title_id'] for s in result.seen] == ['CUSA05904']


def test_reconhecer_codigo_mesmo_nome_em_edicoes_diferentes():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    ps4.names['CUSA00411'] = 'Far cry@ 5'
    result = _name_run(ps4, detect=True, expected_name='Far Cry 5', max_tiles=2)
    assert result.title_id == 'CUSA05904'
    assert [s['title_id'] for s in result.seen] == ['CUSA00411', 'CUSA05904']


def test_reconhecer_codigo_retorna_ao_jogo_ja_aberto_pelo_nome_real():
    ps4 = FakePS4('home', running='CUSA05904')
    ps4.focus = 1
    result = _name_run(ps4, detect=True, expected_name='Nome errado')
    assert result.title_id == 'CUSA05904' and ps4.screen == 'game'


def test_reconhecer_codigo_interrompe_se_nao_confirmar_fechamento(monkeypatch):
    from consoleagent import standard_flow
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    monkeypatch.setattr(standard_flow, '_close_running', lambda *a: False)
    with pytest.raises(FlowError, match='encerramento') as error:
        _name_run(ps4, detect=True, expected_name='Jogo CUSA00411', max_tiles=2)
    assert [s['title_id'] for s in error.value.seen] == ['CUSA00411']
    assert ps4.running == 'CUSA00411'


def test_reconhecer_sem_codigo_preserva_confirmacao_pelo_nome():
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    result = _name_run(ps4, expected='', detect=True, expected_name='Jogo CUSA00411')
    assert result.title_id == 'CUSA00411' and ps4.presses.count('options') == 0


def test_runtime_reconhecer_codigo_entrega_nome_real_e_print(monkeypatch):
    from types import SimpleNamespace as NS
    from consoleagent import presence
    from consoleagent.runtime import ConsoleRuntime, Fail
    ps4 = FakePS4('home', recent=('CUSA00411', 'CUSA05904'))
    monkeypatch.setattr(presence, 'PsnPresence', lambda _: ps4)
    runtime = NS(d=NS(discover=None), cfg=NS(screen_guard_enabled=False, game_settle_seconds=0),
                 ensure_pad=lambda: ps4, woke=False, _sleep=lambda _: None,
                 _focused_name=ps4.focused_name, _screen_text=ps4.screen_text,
                 link=NS(frame=lambda: NS(ok=True, image=ps4.image())), _evidence=lambda: 'synthetic-print')
    target = NS(platform='PS4', local_host='', direct=False, psn_account_id='synthetic')
    job = NS()
    game = {'title': 'Nome errado', 'detect': True, 'title_id': 'CUSA05904', 'max_tiles': 2}
    ConsoleRuntime._standard_open(runtime, target, job, game, game['title'])
    assert job.data['title_id'] == 'CUSA05904' and job.data['title_name'] == 'Far cry@ 5'
    assert job.data['screenshot'] == 'synthetic-print' and not hasattr(runtime, 'ready_game')
    game['title_id'] = 'CUSA99999'
    with pytest.raises(Fail, match='CUSA99999'):
        ConsoleRuntime._standard_open(runtime, target, job, game, game['title'])
    assert 'title_id' not in job.data and 'screenshot' not in job.data and job.data['seen']


def test_pelo_nome_ignora_app_e_abre_so_o_jogo_certo():
    ps4 = FakePS4('home', recent=('APP-PSPLUS', 'CUSA00411', 'CUSA05904'), running='CUSA00411')
    r = _name_run(ps4, expected='CUSA05904', title_name='Far Cry® 5')
    assert r.title_id == 'CUSA05904' and r.tile == 3
    assert [x['title_id'] for x in r.seen] == ['CUSA00411', 'CUSA05904']     # nenhum outro jogo foi aberto


def test_reconhecer_pelo_nome():
    ps4 = FakePS4('home', recent=('APP-PSPLUS', 'CUSA00411', 'CUSA05904'))
    r = _name_run(ps4, expected='', detect=True, expected_name='Far Cry 5')
    assert r.title_id == 'CUSA05904' and ps4.running == 'CUSA05904'


def test_reconhecer_nome_inexistente_abre_so_jogos_e_lista_os_codigos():
    ps4 = FakePS4('home', recent=('APP-PSPLUS', 'CUSA00411', 'CUSA05904'))
    try:
        _name_run(ps4, expected='', detect=True, expected_name='TESTEPROPRIETARIO')
        raise AssertionError('deveria falhar')
    except FlowError as e:
        assert sorted(x['title_id'] for x in e.seen) == ['CUSA00411', 'CUSA05904']
        assert 'PlayStation Plus' in str(e) and 'Escolha o jogo certo' in str(e)
    assert ps4.running == ''                              # não achou: não deixa jogo aberto


def test_app_aberto_volta_ao_menu_antes_de_ler_os_nomes():
    ps4 = FakePS4('app', recent=('APP-PSPLUS', 'CUSA00411', 'CUSA05904'))
    r = _name_run(ps4, expected='CUSA05904', title_name='Far Cry 5', start='menu')
    assert r.title_id == 'CUSA05904' and 'ps' in ps4.presses


def test_aplicativos_do_menu_nao_contam_como_jogo():
    from consoleagent.standard_flow import is_app
    for name in ('PlayStation Plus Games', 'PlayStationTMVideo - Meus vídeos', 'PlayStation Store', 'Novidades', 'TV e Vídeo',
                 'SHARE factory', 'Netflix', 'Spotify'):
        assert is_app(name), name
    for name in ('Far cry@ 5', "Tom Clancy's Ghost Recon@ Wildlanc", 'FIFA 16', 'Max Payne 3'):
        assert not is_app(name), name


def test_limite_conta_so_jogos():
    ps4 = FakePS4('home', recent=('APP-PSPLUS', 'APP-TV', 'CUSA00411', 'APP-VIDEO', 'CUSA05904'))
    ps4.names.update({'APP-TV': 'TV e vídeo', 'APP-VIDEO': 'PlayStation Video'})
    r = _name_run(ps4, expected='CUSA05904', title_name='Far Cry 5', max_tiles=2)
    assert r.title_id == 'CUSA05904'                      # 2 jogos no limite, apesar dos 3 aplicativos no caminho
