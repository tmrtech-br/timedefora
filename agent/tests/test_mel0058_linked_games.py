"""MEL-0058: somente console simulado; sem rede ou hardware."""
import pytest
from consoleagent import linked_games as linked
from consoleagent.presence import Presence
from test_fluxo_padrao import FakePS4

class Console(FakePS4):
    available = True
    def __init__(self):
        super().__init__('home')
        self.now = 0
        self.opened = []
    def sleep(self, seconds):
        self.now += seconds
    def screen_text(self):
        if self.screen == 'home':
            return [self.focused_name(), 'Iniciar']
        if self.screen == 'game':
            return [self.names.get(self.running, 'Jogo ' + self.running)]
        return super().screen_text()
    def _launch(self, title):
        self.opened.append(title)
        super()._launch(title)

def run(c, name='Far Cry 5', code='', detect=True):
    return linked.open_linked_game(c, c, lambda: True, code, name,
        platform='PS4', detect=detect, read_name=c.focused_name,
        read_screen=c.screen_text, sleep=c.sleep, clock=lambda: c.now)

def test_two_linked_games_in_one_run_close_and_preserve_exact_row_name():
    c = Console()
    first = run(c)
    second = run(c, 'Jogo CUSA00411')
    assert (first.title_id, first.title_name) == ('CUSA05904', 'Far cry@ 5')
    assert second.title_id == 'CUSA00411'
    assert c.opened == ['CUSA05904', 'CUSA00411']
    assert not c.running

def test_missing_game_does_not_open_others_and_next_can_succeed():
    c = Console()
    with pytest.raises(linked.LinkedGameMissing):
        run(c, 'Ausente')
    assert c.opened == []
    assert run(c).title_id == 'CUSA05904'

def test_next_open_reads_saved_name_and_confirms_code():
    c = Console()
    result = run(c, 'Far cry@ 5', 'CUSA05904', False)
    assert result.title_id == 'CUSA05904'
    assert c.running == 'CUSA05904'
    assert c.opened == ['CUSA05904']

def test_mismatching_code_never_releases_player():
    c = Console()
    with pytest.raises(linked.LinkedCodeMismatch):
        run(c, 'Far cry@ 5', 'CUSA99999', False)
    assert c.opened == ['CUSA05904']

@pytest.mark.parametrize('lines', [[], ['Atualização disponível', 'Far cry@ 5', 'Iniciar'],
    ['Aceitar termos', 'Far cry@ 5', 'Iniciar']])
def test_unknown_warning_update_never_cross(lines):
    c = Console()
    c.screen_text = lambda: lines
    with pytest.raises(linked.FlowError):
        run(c)
    assert 'cross' not in c.presses

def test_running_application_refused_without_input():
    c = Console()
    c.running = 'CUSA05904'
    with pytest.raises(linked.FlowError):
        run(c)
    assert c.presses == []

@pytest.mark.parametrize('detect,code,running', [(True,'',False), (False,'PPSA11111',False), (False,'PPSA11111',True)])
def test_ps5_reads_row_confirms_code_and_closes_only_recognition(monkeypatch, detect, code, running):
    from consoleagent import vision
    from test_ps5_close_detect import Console as PS5Console
    from test_ps5_launch import synthetic_control_reference
    c = PS5Console()
    if running:
        c.running, c.kind = code, 'game'
    monkeypatch.setattr(vision, 'read_text', c.ocr)
    result = linked.open_linked_game(c, c, lambda: True, code, 'Gran Turismo 7',
        platform='PS5', detect=detect, screen=c.image, read_screen=lambda:c.ocr(c.image()),
        sleep=c.sleep, clock=lambda:c.now)
    assert (result.title_id,result.title_name)==('PPSA11111','Gran Turismo 7')
    assert c.cross_names==['Gran Turismo 7']
    assert bool(c.running) is not detect

@pytest.mark.parametrize('kind', ['dialog','unknown'])
def test_ps5_unknown_or_warning_sends_no_cross(monkeypatch,kind):
    from consoleagent import vision
    from test_ps5_close_detect import Console as PS5Console
    c=PS5Console();c.kind=kind
    monkeypatch.setattr(vision,'read_text',c.ocr)
    with pytest.raises(linked.FlowError, match=r'Tela não reconhecida \(tipo=') as error:
        linked.open_linked_game(c,c,lambda:True,'','Gran Turismo 7',platform='PS5',detect=True,
            screen=c.image,read_screen=lambda:c.ocr(c.image()),sleep=c.sleep,clock=lambda:c.now)
    assert 'cross' not in c.calls

def test_warning_after_launch_never_confirms_or_closes():
    c=Console();original=c.screen_text
    c.screen_text=lambda: ['Atualização disponível','Far cry@ 5','Confirmar'] if c.screen=='game' else original()
    with pytest.raises(linked.FlowError,match='Aviso'):
        run(c)
    assert c.presses.count('cross')==1
    assert 'options' not in c.presses

def test_warning_after_settle_blocks_player():
    c=Console();original=c.screen_text
    c.screen_text=lambda: ['Far cry@ 5','Aceitar termos'] if c.now>100 else original()
    def sleep(seconds):
        c.sleep(seconds)
        if seconds==42:c.now=101
    with pytest.raises(linked.FlowError,match='Aviso'):
        linked.open_linked_game(c,c,lambda:True,'CUSA05904','Far Cry 5',platform='PS4',
            read_name=c.focused_name,read_screen=c.screen_text,sleep=sleep,clock=lambda:c.now,settle=42)
    assert c.presses.count('cross')==1

def test_concurrent_request_cannot_replace_recognition(monkeypatch):
    import threading
    from test_job_isolation import runtime,target
    rt,_=runtime(monkeypatch)
    entered,release=threading.Event(),threading.Event()
    def opened(t,j,game):
        entered.set();assert release.wait(3);return 'fechado'
    monkeypatch.setattr(rt,'_open_game',opened)
    first=rt.start_job(target(),'prepare',{'slug':'detect-one','force':True,'recognition_token':'run-one'},wait=0)
    try:
        assert entered.wait(2)
        second=rt.start_job(target(),'prepare',{'slug':'test-two','force':True},wait=0)
        assert second.state=='failed' and second.step=='ocupado'
        assert rt.job is first and not first.cancelled.is_set()
    finally:
        release.set();first.thread.join(3)

def test_row_name_is_preserved_even_when_presence_uses_other_language():
    c=Console();original=c.read
    def read():
        p=original()
        if p.title_id:p.title_name='Nome de presença em outro idioma'
        return p
    c.read=read
    # A identidade é o código; o nome persistido pertence à fileira, não à PSN.
    result=linked.open_linked_game(c,c,lambda:True,'CUSA05904','Far cry@ 5',platform='PS4',
        read_name=c.focused_name,read_screen=c.screen_text,sleep=c.sleep,clock=lambda:c.now)
    assert result.title_name=='Far cry@ 5' and result.title_id=='CUSA05904'

def test_presence_with_home_visible_does_not_release_player():
    c=Console();original=c._launch
    def launch(title):
        original(title);c.screen='home'
    c._launch=launch
    with pytest.raises(linked.FlowError,match='inconclusiva'):
        run(c,'Far cry@ 5','CUSA05904',False)
    assert c.presses.count('cross')==1

def test_code_change_during_settle_is_marked_for_review():
    c=Console()
    def sleep(seconds):
        c.sleep(seconds)
        if seconds==42:c.running='CUSA00411'
    with pytest.raises(linked.LinkedCodeMismatch):
        linked.open_linked_game(c,c,lambda:True,'CUSA05904','Far cry@ 5',platform='PS4',
            read_name=c.focused_name,read_screen=c.screen_text,sleep=sleep,clock=lambda:c.now,settle=42)

def test_next_preparation_resumes_saved_game_already_running():
    c=Console();c.running='CUSA05904';c.screen='game'
    result=run(c,'Far cry@ 5','CUSA05904',False)
    assert result.title_id=='CUSA05904' and c.running=='CUSA05904'
    assert c.presses.count('cross')==1 and c.opened==[]


def test_refusal_message_tells_what_presence_was_read():
    c = Console()
    c.running = 'CUSA00411'                       # jogo ainda aberto no console
    with pytest.raises(linked.FlowError) as error:
        run(c)
    text = str(error.value)
    assert 'sem aplicativo aberto' in text and 'online com aplicativo aberto' in text and 'CUSA00411' in text

def test_presence_summary_without_state_or_offline():
    assert 'indisponível' in linked.presence_summary(None)
    from types import SimpleNamespace as NS
    assert 'offline' in linked.presence_summary(NS(online=False, title_id=None, title_name=None))
    assert linked.presence_summary(NS(online=True, title_id=None, title_name=None)) == 'Presença: online.'


def test_unrecognized_frame_is_saved_locally_without_breaking(monkeypatch, tmp_path):
    from PIL import Image
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    for _ in range(7):
        linked._save_diagnostic_frame(Image.new('L', (64, 36), 9))
        import time as _t; _t.sleep(1.05)
    saved = sorted((tmp_path / 'Timedefora' / 'diag').glob('tela-nao-reconhecida-*.png'))
    assert len(saved) == 5
    linked._save_diagnostic_frame(None)          # sem imagem: não falha


def test_ps5_unreadable_launch_frames_do_not_abort_the_queue(monkeypatch):
    """Carregamento do jogo pode devolver quadros ilegíveis; segue esperando em vez de abortar."""
    from consoleagent import vision
    from test_ps5_close_detect import Console as PS5Console
    c = PS5Console()
    real_image, bad = c.image, {'left': 3}
    def flaky():
        if c.cross_names and bad['left'] > 0:
            bad['left'] -= 1
            raise RuntimeError('quadro ilegível')
        return real_image()
    c.image = flaky
    monkeypatch.setattr(vision, 'read_text', c.ocr)
    result = linked.open_linked_game(c, c, lambda: True, '', 'Gran Turismo 7', platform='PS5', detect=True,
        screen=c.image, read_screen=lambda: c.ocr(real_image()), sleep=c.sleep, clock=lambda: c.now)
    assert result.title_id == 'PPSA11111' and bad['left'] == 0


def test_ps5_inconclusive_open_reports_which_proof_is_missing(monkeypatch, tmp_path):
    from consoleagent import vision
    from consoleagent.presence import Presence
    from test_ps5_close_detect import Console as PS5Console
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    c = PS5Console()
    real_read = c.read
    c.read = lambda: Presence(True, '', '') if c.cross_names else real_read()   # presença nunca traz o código
    monkeypatch.setattr(vision, 'read_text', c.ocr)
    with pytest.raises(linked.FlowError, match=r'presença com código=não') as error:
        linked.open_linked_game(c, c, lambda: True, '', 'Gran Turismo 7', platform='PS5', detect=True,
            screen=c.image, read_screen=lambda: c.ocr(c.image()), sleep=c.sleep, clock=lambda: c.now)
    assert c.now >= 60                                        # PS5 espera ao menos 60 s
    assert list((tmp_path / 'Timedefora' / 'diag').glob('abertura-inconclusiva-*.png'))


def test_ps5_game_without_title_text_on_screen_is_visible_when_presence_has_code(monkeypatch):
    """Abertura real do jogo mostra logos/créditos, não o título: a presença com o código basta."""
    from consoleagent import vision
    from test_ps5_close_detect import Console as PS5Console
    c = PS5Console()
    real_ocr = c.ocr
    c.ocr = lambda img: ['Graphics Program', 'Kentaro Suzuki'] if c.kind == 'game' else real_ocr(img)
    monkeypatch.setattr(vision, 'read_text', c.ocr)
    result = linked.open_linked_game(c, c, lambda: True, '', 'Gran Turismo 7', platform='PS5', detect=True,
        screen=c.image, read_screen=lambda: c.ocr(c.image()), sleep=c.sleep, clock=lambda: c.now)
    assert result.title_id == 'PPSA11111' and not c.running
