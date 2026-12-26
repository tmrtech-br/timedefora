"""Card 449: episódios em que o jogador ficou sem vídeo porque a placa estava lotada.

A API lê a lista na resposta autenticada de status e guarda cada episódio; aqui é só memória.
Vídeo direto preservado não abre episódio.
"""
import threading
import time
import uuid

KEEP_EPISODES = 50
KEEP_SESSIONS = 32


class CapacityOutages:
    def __init__(self, now=time.monotonic):
        self._now = now
        self._lock = threading.Lock()  # o encoder avisa de outra thread
        self._sessions = {}

    def _open(self, session_id):
        episodes = self._sessions.get(session_id)
        return episodes[-1] if episodes and episodes[-1]['end'] is None else None

    def begin(self, session_id, *, free, attached):
        """attached: há conexão viva bloqueada, e é ela que avisa o fim."""
        with self._lock:
            current = self._open(session_id)
            if current is not None:
                current.update(free=free, attached=attached or current['attached'])
                return
            episodes = self._sessions.setdefault(session_id, [])
            episodes.append({'episode': uuid.uuid4().hex, 'start': self._now(), 'end': None,
                             'free': free, 'attached': attached})
            del episodes[:-KEEP_EPISODES]
            while len(self._sessions) > KEEP_SESSIONS:
                self._sessions.pop(next(iter(self._sessions)))

    def end(self, session_id):
        with self._lock:
            current = self._open(session_id)
            if current is not None:
                current['end'] = self._now()

    def detach(self, session_id):
        """A conexão bloqueada fechou: o episódio segue enquanto não houver vaga."""
        with self._lock:
            current = self._open(session_id)
            if current is not None:
                current['attached'] = False

    def report(self, session_id):
        with self._lock:
            now = self._now()
            current = self._open(session_id)
            if current is not None and not current['attached'] and current['free']():
                current['end'] = now
            return [{'episode': e['episode'], 'started_seconds_ago': max(0, now - e['start']),
                     'ended_seconds_ago': None if e['end'] is None else max(0, now - e['end'])}
                    for e in self._sessions.get(session_id, [])]
