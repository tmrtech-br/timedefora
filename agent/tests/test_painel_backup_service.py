from types import SimpleNamespace

from painel.backup_service import BackupService


def test_validacao_reutiliza_motor_e_nao_revela_erro():
    events = []

    def settings(**kwargs):
        return SimpleNamespace(**kwargs, missing=[])

    class Installer:
        def __init__(self, config):
            self.config = config

        def preflight(self):
            events.append('preflight')
            raise ValueError(self.config.password)

        def save(self):
            events.append('save')

    service = BackupService(Installer, settings)
    result = service.execute('save', 'x', 'y', 'senha-exemplo', 'sistema')
    assert not result['ok']
    assert 'senha-exemplo' not in str(result)
    assert events == ['preflight']


def test_backup_parcial_e_operacao_concorrente():
    def settings(**kwargs):
        return SimpleNamespace(**kwargs, missing=[])

    class Installer:
        def __init__(self, config):
            self.config = config

        def preflight(self):
            pass

        def save(self):
            self.config.missing.append('arquivo ausente')

    service = BackupService(Installer, settings)
    assert service.execute('save', 'x', 'y', 'senha-exemplo', 'sistema')['parcial']
    service._lock.acquire()
    try:
        assert not service.execute('verify', 'x', 'y', 'senha-exemplo', 'sistema')['ok']
    finally:
        service._lock.release()
