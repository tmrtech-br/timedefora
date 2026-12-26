"""Regressões leves da reserva NVENC, sem hardware ou serviços."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import unittest

spec = importlib.util.spec_from_file_location('slots449', Path(__file__).parents[1] / 'consoleagent' / 'n12_slots.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class TestCard449(unittest.TestCase):
    def test_legado_nao_ultrapassa_limite(self):
        slots = module.NvencSlots()
        ativos = [slots.try_acquire(30) for _ in range(4)]
        self.assertTrue(all(ativos))
        self.assertIsNone(slots.track_open(30))
        self.assertEqual(slots.used(), 4)
        for ativo in ativos:
            ativo.release()

    def test_cinco_sessoes_mistas_e_adiamento_em_ordens_distintas(self):
        for ordem in ((None, 30, 30, 30, 30), (30, 30, None, 30, 30),
                      (30, 30, 30, 30, None)):
            slots = module.NvencSlots()
            ativos = [slots.try_acquire(fps) if fps is not None else None for fps in ordem]
            self.assertEqual(sum(item is not None for item in ativos), 4)
            self.assertEqual(slots.used(), 4)
            self.assertIsNone(slots.try_acquire(30))
            self.assertEqual(slots.used(), 4)
            for item in ativos:
                if item:
                    item.release()
            self.assertEqual(slots.used(), 0)

    def test_disputa_mista_nao_ultrapassa_limite(self):
        slots = module.NvencSlots()
        barrier = Barrier(12)
        def abrir(indice):
            barrier.wait()
            return slots.track_open(30) if indice % 2 else slots.try_acquire(30)
        with ThreadPoolExecutor(max_workers=12) as pool:
            reservas = list(pool.map(abrir, range(12)))
        self.assertEqual(sum(item is not None for item in reservas), 4)
        self.assertEqual(slots.used(), 4)
        for reserva in reservas:
            if reserva:
                reserva.release()
                reserva.release()
        self.assertEqual(slots.used(), 0)


if __name__ == '__main__':
    unittest.main()
