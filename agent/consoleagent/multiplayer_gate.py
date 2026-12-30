"""Canal autenticado de sinais do gate; não afirma fechamento remoto."""
import httpx
from .boot_identity import BOOT_ID


class GateSignalError(RuntimeError):
    pass


class GateSignals:
    def __init__(self, api_url, agent_token, grant, generation, *, post=httpx.post):
        if (not isinstance(api_url, str) or not api_url or not isinstance(agent_token, str) or not agent_token
                or not isinstance(grant, dict) or type(generation) is not int or generation < 0):
            raise GateSignalError('Configuração da trava inválida.')
        self.api_url = api_url.rstrip('/')
        self._token = agent_token
        self._grant = dict(grant)
        self.generation = generation
        self.interval_seconds = grant.get('multiplayer_gate_interval_seconds', 10)
        self.retry_seconds = grant.get('multiplayer_gate_retry_seconds', 30)
        if (type(self.interval_seconds) is not int or not 1 <= self.interval_seconds <= 600
                or type(self.retry_seconds) is not int or not self.interval_seconds < self.retry_seconds <= 3600):
            raise GateSignalError('Intervalo de recuperação inválido.')
        self._post = post

    def signal(self, operation, *, clean=False):
        if operation not in ('begin', 'opened', 'guest_begin', 'closed', 'failed') or type(clean) is not bool:
            raise GateSignalError('Sinal da trava inválido.')
        try:
            body = {'console_id': self._grant['console_id'], 'lease_generation': self._grant['generation'],
                    'binding': self._grant['binding'], 'gate_generation': self.generation,
                    'operation': operation, 'clean': clean, 'agent_boot_id': BOOT_ID}
            response = self._post(self.api_url + '/agents/multiplayer-gate/signal', json=body,
                                  headers={'Authorization': 'Bearer ' + self._token}, timeout=3)
            if response.status_code != 200:
                raise GateSignalError('Sinal da trava recusado.')
            result = response.json()
            expected = {'begin': 'opening', 'opened': 'active', 'guest_begin': 'guest_active',
                        'closed': 'waiting' if clean else 'blocked'}
            if (not isinstance(result, dict) or type(result.get('generation')) is not int
                    or result.get('state') not in ({expected[operation]} if operation in expected else {'retry_wait', 'blocked'})
                    or result['generation'] != self.generation + (1 if operation == 'begin' else 0)):
                raise GateSignalError('Resposta da trava inválida.')
            self.generation = result['generation']
            return result['state']
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise GateSignalError('Sinal da trava não confirmado.') from None
