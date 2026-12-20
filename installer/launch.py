import sys


def self_test():
    """Smoke test do EXE sem instalar ferramentas nem iniciar serviços."""
    import os
    from pathlib import Path
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    from PySide6.QtWidgets import QApplication
    from installer.app import Window
    from installer import engine
    from installer.vault import seal, unseal, dpapi
    for name in ('register-startup.ps1', 'start-system.ps1', 'firewall.ps1'):
        assert Path(engine.__file__).with_name(name).is_file()
    data = {'teste.dpapi': 'dado-publico-smoke'}
    assert unseal(seal(data, 'senha-publica-smoke-331'), 'senha-publica-smoke-331') == data
    assert dpapi(dpapi(b'public-smoke-test'), False) == b'public-smoke-test'
    app = QApplication([])
    window = Window()
    assert window.create_button.text() and window.restore_button.text() and window.runner is None
    window.close()
    return 0

if __name__ == '__main__':
    if sys.argv[1:] == ['--self-test']:
        raise SystemExit(self_test())
    from installer.app import main
    raise SystemExit(main())
