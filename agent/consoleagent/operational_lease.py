"""Fence central sobreposto aos locks PSN existentes. Sem chamadas de rede.

O bearer API→agente autentica o envelope. O fence persistido impede replay após
reinício; expiração revoga operação, mas não declara limpeza confirmada.
"""
from contextlib import ExitStack
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time

from remoteplay.psn.lease import LOCK_ROOT, reserve_process_keys

CAPABILITY = 'operational_lease_v1'


class LeaseRejected(ValueError):
    pass


class LeaseGuard:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else LOCK_ROOT / 'central'
        self.slots = {}
        self.lock = threading.RLock()
        self.on_finish = None

    @staticmethod
    def _validate(grant):
        try:
            if (not isinstance(grant, dict) or type(grant['generation']) is not int
                    or grant['generation'] < 1 or not isinstance(grant['console_id'], str)
                    or not isinstance(grant['agent_id'], str)
                    or not isinstance(grant['binding'], str)
                    or not re.fullmatch('[0-9a-f]{64}', grant['binding'])
                    or not isinstance(grant['resources'], list) or not 1 <= len(grant['resources']) <= 128
                    or any(not isinstance(k, str) or not re.fullmatch(
                        r'(physical:[0-9a-f-]{36}|sony:[0-9a-f]{64})', k) for k in grant['resources'])
                    or not any(k.startswith('physical:') for k in grant['resources'])
                    or type(grant['expires_at']) not in (int, float)
                    or not math.isfinite(grant['expires_at'])):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise LeaseRejected('Concessão operacional inválida.') from None

    @staticmethod
    def identity(grant):
        return (grant['generation'], grant['console_id'], grant['agent_id'], grant['binding'],
                tuple(sorted(grant['resources'])))

    def _fences(self, grant):
        return [self.root / (hashlib.sha256(k.encode()).hexdigest()+'.json') for k in grant['resources']]

    def _digest(self, grant):
        return hashlib.sha256(json.dumps(self.identity(grant)).encode()).hexdigest()

    def completed(self, grant, *, preparation=None):
        """Recibo idempotente após perda da resposta, inclusive após reinício."""
        self._validate(grant)
        with self.lock:
            try:
                rows = [json.loads(p.read_text(encoding='utf-8')) for p in self._fences(grant)]
                return all(r['generation'] == grant['generation'] and r['released']
                           and r['identity'] == self._digest(grant)
                           and (preparation is None or r.get('preparation') == preparation) for r in rows)
            except (OSError, KeyError, ValueError):
                return False

    def confirm_preparation_after_unscoped_cleanup(self, grant, preparation):
        """Vincula somente limpeza já concluída à tentativa verificada pelo chamador."""
        self._validate(grant)
        if (not isinstance(preparation, dict) or set(preparation) != {'reservation_id', 'attempt'}
                or not isinstance(preparation['reservation_id'], str) or not preparation['reservation_id']
                or type(preparation['attempt']) is not int or preparation['attempt'] < 1):
            return False
        with self.lock:
            try:
                fences = self._fences(grant)
                rows = [json.loads(path.read_text(encoding='utf-8')) for path in fences]
                if not all(row['generation'] == grant['generation'] and row['released']
                           and row['identity'] == self._digest(grant)
                           and row.get('preparation') in (None, preparation) for row in rows):
                    return False
                if any(set(slot['grant']['resources']) & set(grant['resources']) for slot in self.slots.values()):
                    return False
                for path in fences:
                    self._write(path, grant, True, preparation)
                return True
            except (OSError, KeyError, ValueError):
                return False

    def accept(self, grant, *, cleanup=False):
        self._validate(grant)
        remaining = grant['expires_at'] - time.time()
        if not cleanup and not 0 < remaining <= 65:
            raise LeaseRejected('Concessão expirada; confirme a limpeza.')
        with self.lock:
            prior = self.slots.get(grant['console_id'])
            if prior:
                if self.identity(prior['grant']) != self.identity(grant):
                    raise LeaseRejected('Outra geração ainda possui o console.')
                if not cleanup:
                    if prior['deadline'] <= time.monotonic():
                        raise LeaseRejected('Geração expirada exige limpeza.')
                    prior['deadline'] = max(prior['deadline'], time.monotonic()+remaining)
                return
            if any(set(s['grant']['resources']) & set(grant['resources']) for s in self.slots.values()):
                raise LeaseRejected('Recursos ocupados por outra operação.')
            stack = ExitStack()
            try:
                stack.enter_context(reserve_process_keys(grant['resources'], root=self.root / 'locks'))
                self.root.mkdir(parents=True, exist_ok=True)
                fences = self._fences(grant)
                for path in fences:
                    if path.exists():
                        old = json.loads(path.read_text(encoding='utf-8'))
                        if old['generation'] > grant['generation'] or (old['generation'] == grant['generation']
                                and (old['released'] or not cleanup or old['identity'] != self._digest(grant))):
                            raise LeaseRejected('Geração antiga ou reiniciada exige limpeza.')
                for path in fences:
                    self._write(path, grant, False)
                self.slots[grant['console_id']] = dict(grant=dict(grant), deadline=time.monotonic()+max(0, remaining),
                                                       stack=stack, fences=fences)
            except (OSError, ValueError, KeyError, ConnectionError):
                stack.close()
                raise LeaseRejected('Não foi possível reservar os recursos locais.') from None

    def _write(self, path, grant, released, preparation=None):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(dict(generation=grant['generation'], released=released,
                                            identity=self._digest(grant), preparation=preparation)), encoding='utf-8')
        temporary.replace(path)

    def live(self, console_id, generation=None):
        with self.lock:
            slot = self.slots.get(console_id)
            return (slot is not None and slot['deadline'] > time.monotonic()
                    and (generation is None or slot['grant']['generation'] == generation))

    def validator(self, console_id):
        with self.lock:
            slot = self.slots.get(console_id)
            if slot is None:
                return None
            generation = slot['grant']['generation']
            return lambda: self.live(console_id, generation)

    def snapshot(self, console_id):
        with self.lock:
            slot = self.slots.get(console_id)
            return dict(slot['grant']) if slot else None

    def renew(self, grant):
        self._validate(grant)
        with self.lock:
            slot = self.slots.get(grant['console_id'])
            if not slot or self.identity(slot['grant']) != self.identity(grant):
                return False
            self.accept(grant)
            slot['grant'] = dict(grant)
            return True

    def finish(self, grant, *, confirmed, preparation=None):
        with self.lock:
            slot = self.slots.get(grant['console_id'])
            if confirmed is not True or not slot or self.identity(slot['grant']) != self.identity(grant):
                return False
            for path in slot['fences']:
                self._write(path, grant, True, preparation)
            slot['stack'].close()
            del self.slots[grant['console_id']]
        if self.on_finish:
            self.on_finish(grant)
        return True

    def conflicts(self, console_id, physical_id):
        with self.lock:
            return console_id in self.slots or any('physical:'+str(physical_id) in slot['grant']['resources']
                                                   for slot in self.slots.values())
