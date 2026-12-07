# SPDX-License-Identifier: AGPL-3.0-only
"""Exclusão não bloqueante entre CLI de bancada e agente, liberada pelo SO."""
from contextlib import ExitStack, contextmanager
import hashlib
from pathlib import Path
import os
import tempfile

LOCK_ROOT = Path(tempfile.gettempdir()) / 'locaplay-psn-native-leases'


@contextmanager
def reserve_process_keys(keys, *, root=None):
    root = Path(root) if root is not None else LOCK_ROOT
    root.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        for key in sorted(set(keys)):
            name = hashlib.sha256(key.encode('utf-8')).hexdigest()
            handle = stack.enter_context((root / name).open('a+b'))
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ConnectionError('Conta ou dispositivo PSN em uso por outro processo.') from None
            # Fechar o handle libera o lock, inclusive após cancelamento ou queda do processo.
        yield
