import runpy
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class InicializacaoEgressTest(unittest.TestCase):
    def test_script_referencia_inicializador_e_parametros(self):
        script = Path(__file__).with_name('Iniciar-Api.ps1').read_text(encoding='utf-8-sig')
        for item in ('DB_POOL_MAX_SIZE', 'DB_HEARTBEAT_POOL_MAX_SIZE', 'DB_POOL_HTTP_503', 'DB_POOL_TIMEOUT', 'DB_POOL_METRICS', 'DB_EGRESS_METRICS', 'TURN_CREDENTIAL_TTL_S', 'uvicorn_egress.py'):
            self.assertIn(item, script)

    def test_configura_logger_e_inicia_uvicorn_sem_rede(self):
        uvicorn = types.ModuleType('uvicorn')
        uvicorn.run = MagicMock()
        handler = MagicMock()
        script = Path(__file__).with_name('uvicorn_egress.py')
        with patch.dict(sys.modules, {'uvicorn': uvicorn}), patch('os.makedirs') as mkdir, patch('logging.handlers.RotatingFileHandler', return_value=handler) as factory, patch('logging.getLogger') as logger:
            runpy.run_path(str(script))
        mkdir.assert_called_once()
        self.assertTrue(factory.call_args.args[0].endswith('db-egress.log'))
        self.assertEqual(factory.call_args.kwargs['backupCount'], 20)
        logger.return_value.addHandler.assert_called_once_with(handler)
        uvicorn.run.assert_called_once_with('app.main:app', host='127.0.0.1', port=8000, workers=1)


if __name__ == '__main__':
    unittest.main()
