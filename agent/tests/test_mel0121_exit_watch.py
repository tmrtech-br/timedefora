"""MEL-0121: decisão de reabrir o jogo após sair pelo menu."""
from consoleagent.exit_watch import ExitWatch

SYS, GAME, OTHER = 'TELA_DE_SISTEMA', 'JOGO_ESPERADO', 'OUTRA'


def feed(w, kinds, start=0.0, step=3.0):
    out, t = [], start
    for k in kinds:
        out.append(w.observe(k, t))
        t += step
    return out


def test_so_reabre_apos_leituras_seguidas():
    w = ExitWatch(reads=3)
    assert feed(w, [SYS, SYS, SYS]) == [None, None, 'reopen']


def test_leitura_de_jogo_zera_a_contagem():
    w = ExitWatch(reads=3)
    assert feed(w, [SYS, SYS, GAME, SYS, SYS]) == [None] * 5


def test_respeita_pausa_entre_tentativas_e_desiste_no_limite():
    w = ExitWatch(reads=2, max_attempts=2, cooldown=45)
    r = feed(w, [SYS] * 4, step=3.0)
    assert r == [None, 'reopen', None, None]          # nova tentativa só depois da pausa (45 s)
    r = feed(w, [SYS, SYS], start=100.0)
    assert r == ['reopen', None]                       # continuava fora: reabre assim que a pausa passa
    r = feed(w, [SYS, SYS, SYS, SYS], start=200.0)
    assert r == ['give_up', None, None, None]          # avisa uma vez só
    assert w.attempts == 2 and w.given_up


def test_jogo_estavel_libera_novas_tentativas():
    w = ExitWatch(reads=2, max_attempts=1, stable_reset=90)
    feed(w, [SYS, SYS])
    assert w.attempts == 1
    feed(w, [GAME] * 40, start=10.0, step=3.0)
    assert w.attempts == 0 and not w.given_up


def test_tela_desconhecida_nao_conta_como_saida():
    w = ExitWatch(reads=2)
    assert feed(w, [OTHER] * 6) == [None] * 6
