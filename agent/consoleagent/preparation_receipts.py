"""Journal privado de tentativas sem concessão; ausência de linha não prova limpeza."""
import hashlib
import json
import os
import threading
from contextlib import ExitStack
from pathlib import Path
from remoteplay.psn.lease import reserve_process_keys


class ReceiptRejected(ValueError):
    pass


class PreparationReceipts:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()
        self._holds = {}

    @staticmethod
    def _validate(physical, scope):
        if (not isinstance(physical, str) or not physical or not isinstance(scope, dict)
                or set(scope) != {'console_id', 'reservation_id', 'attempt'}
                or any(not isinstance(scope[k], str) or not scope[k] or len(scope[k]) > 128
                       for k in ('console_id', 'reservation_id'))
                or type(scope['attempt']) is not int or scope['attempt'] < 1):
            raise ReceiptRejected('Escopo de preparo inválido.')

    def _path(self, physical):
        return self.root / (hashlib.sha256(physical.encode()).hexdigest() + '.json')

    def _read(self, physical):
        try:
            path = self._path(physical)
            if not path.exists():
                return {'active': None, 'pending': [], 'completed': [], 'resolved': []}
            data = json.loads(path.read_text(encoding='utf-8'))
            if (not isinstance(data, dict) or set(data) != {'active', 'pending', 'completed', 'resolved'}
                    or not isinstance(data['completed'], list) or not isinstance(data['pending'], list)
                    or not isinstance(data['resolved'], list)):
                raise ValueError
            for scope in data['pending'] + data['completed'] + data['resolved'] + ([data['active']] if data['active'] is not None else []):
                self._validate(physical, scope)
            return data
        except (OSError, ValueError, TypeError):
            raise ReceiptRejected('Journal de preparo indisponível.') from None

    def _write(self, physical, data):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            path = self._path(physical)
            tmp = path.with_suffix('.tmp')
            with tmp.open('w', encoding='utf-8') as stream:
                json.dump(data, stream)
                stream.flush()
                os.fsync(stream.fileno())
            tmp.replace(path)
        except OSError:
            raise ReceiptRejected('Journal de preparo indisponível.') from None

    def begin(self, physical, scope):
        self._validate(physical, scope)
        with self.lock:
            acquired = physical not in self._holds
            if acquired:
                stack = ExitStack()
                try:
                    stack.enter_context(reserve_process_keys(
                        ['physical:' + physical], root=self.root.parent / 'locks'))
                except (OSError, ConnectionError):
                    stack.close()
                    raise ReceiptRejected('Console ocupado por outro processo.') from None
                self._holds[physical] = stack
            try:
                data = self._read(physical)
                active = data['active']
                if active is not None and acquired and (
                        active['console_id'] != scope['console_id']
                        or active['reservation_id'] != scope['reservation_id']
                        or active['attempt'] >= scope['attempt']):
                    raise ReceiptRejected('Preparo anterior exige recuperação.')
                if scope in data['completed'] or scope in data['pending'] or scope in data['resolved']:
                    raise ReceiptRejected('Outra tentativa exige limpeza.')
                if active is not None and active != scope:
                    if (active['console_id'] != scope['console_id'] or active['reservation_id'] != scope['reservation_id']
                            or active['attempt'] >= scope['attempt']):
                        raise ReceiptRejected('Outra tentativa exige limpeza.')
                    data['pending'].append(active)
                if active != scope:
                    data['active'] = dict(scope)
                    self._write(physical, data)
            except Exception:
                if acquired:
                    self._holds.pop(physical).close()
                raise

    def completed(self, physical, scope):
        self._validate(physical, scope)
        with self.lock:
            return scope in self._read(physical)['completed']

    def active(self, physical):
        with self.lock:
            return self._read(physical)['active']

    def confirm(self, physical, scope):
        self._validate(physical, scope)
        with self.lock:
            data = self._read(physical)
            if scope in data['completed']:
                return
            if data['active'] != scope or physical not in self._holds:
                raise ReceiptRejected('Tentativa de preparo divergente.')
            data['completed'].extend(data['pending'])
            data['completed'].append(dict(scope))
            data['pending'] = []
            data['active'] = None
            self._write(physical, data)
            held = self._holds.pop(physical, None)
            if held:
                held.close()

    def resolve_manually(self, physical, scope):
        """Fecha a cerca sem declarar que o agente confirmou limpeza."""
        self._validate(physical, scope)
        with self.lock:
            acquired = physical not in self._holds
            resolved_active = False
            if acquired:
                stack = ExitStack()
                try:
                    stack.enter_context(reserve_process_keys(
                        ['physical:' + physical], root=self.root.parent / 'locks'))
                except (OSError, ConnectionError):
                    stack.close()
                    raise ReceiptRejected('Console ocupado por outro processo.') from None
                self._holds[physical] = stack
            try:
                data = self._read(physical)
                if scope in data['completed'] or scope in data['resolved']:
                    return
                if data['active'] is not None and data['active'] != scope:
                    raise ReceiptRejected('Outra tentativa está ativa.')
                data['resolved'].extend(data['pending'])
                data['resolved'].append(dict(scope))
                data['pending'] = []
                data['active'] = None
                self._write(physical, data)
                resolved_active = True
            finally:
                held = self._holds.pop(physical, None) if acquired or resolved_active else None
                if held:
                    held.close()
