"""Limites de duração, sem dependências de servidor ou acesso ao banco."""
import sys
import unittest
import ast
from datetime import datetime, date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.booking_duration import validate_booking_minutes
from app.core.errors import AppError, unprocessable


class MinimumDurationTests(unittest.TestCase):
    def test_nine_minutes_is_rejected(self):
        with self.assertRaises(AppError) as result:
            validate_booking_minutes(9)
        self.assertEqual(result.exception.status, 422)
        self.assertEqual(result.exception.message, 'A duração mínima é de 10 minutos.')

    def test_ten_minutes_is_accepted(self):
        self.assertEqual(validate_booking_minutes(10), 10)

    def test_invalid_and_fractional_minutes_are_rejected(self):
        for value in (None, '10', True, 9.99, 10.5, 0, -1):
            with self.subTest(value=value), self.assertRaises(AppError):
                validate_booking_minutes(value)

    def test_service_rejects_before_accessing_database(self):
        # Executa a função real extraída por AST: o módulo completo depende de
        # psycopg. O sentinela interrompe no primeiro acesso externo do serviço.
        source = Path(__file__).resolve().parents[1] / 'app/services/scheduling.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'create_reservation')
        class ReachedBookingChecks(Exception):
            pass
        def booking_open(conn):
            raise ReachedBookingChecks
        namespace = dict(datetime=datetime, date=date, validate_booking_minutes=validate_booking_minutes,
                         unprocessable=unprocessable, owner_terms=SimpleNamespace(lock=lambda conn: None),
                         maintenance=SimpleNamespace(require_booking_open=booking_open))
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
        for mode in ('queue', 'scheduled'):
            for minutes, expected in ((9, AppError), (10, ReachedBookingChecks)):
                with self.subTest(mode=mode, minutes=minutes), self.assertRaises(expected) as result:
                    namespace['create_reservation'](None, None, minutes, mode,
                                                    datetime.fromisoformat('2026-12-07T09:00:00-03:00'), None, True)
                if minutes == 9:
                    self.assertEqual(result.exception.status, 422)
                    self.assertEqual(result.exception.message, 'A duração mínima é de 10 minutos.')


if __name__ == '__main__':
    unittest.main()
