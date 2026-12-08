"""MEL-0121: vigia de saída do jogo durante a sessão (menu "Sair do jogo" leva à home do console)."""


class ExitWatch:
    """Decide quando reabrir o jogo; sem I/O, para ser testável.

    `observe` recebe o tipo da tela (classify_screen) a cada leitura e devolve:
    'reopen' (reabrir agora), 'give_up' (esgotou as tentativas: avisar a equipe) ou None.
    """

    def __init__(self, reads: int = 3, max_attempts: int = 2, cooldown: float = 45.0, stable_reset: float = 90.0):
        self.reads, self.max_attempts = max(2, reads), max(1, max_attempts)
        self.cooldown, self.stable_reset = cooldown, stable_reset
        self.attempts = 0
        self.given_up = False
        self._away = 0
        self._next_at = 0.0
        self._stable_since = None

    def observe(self, kind: str, now: float):
        if kind != 'TELA_DE_SISTEMA':
            self._away = 0
            if kind == 'JOGO_ESPERADO':
                if self._stable_since is None:
                    self._stable_since = now
                elif now - self._stable_since >= self.stable_reset:
                    self.attempts, self.given_up = 0, False  # jogo estável: novas saídas voltam a ser tratadas
            else:
                self._stable_since = None
            return None
        self._stable_since = None
        self._away += 1
        if self._away < self.reads or now < self._next_at:
            return None
        self._away = 0
        if self.attempts >= self.max_attempts:
            if self.given_up:
                return None
            self.given_up = True
            return 'give_up'
        self.attempts += 1
        self._next_at = now + self.cooldown
        return 'reopen'
