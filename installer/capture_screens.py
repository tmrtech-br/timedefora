"""Captura somente a UI com dados fictícios. Não roda nenhuma etapa."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
import tempfile
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase
from installer import history
from installer.app import STYLE, Window
from installer.engine import Installer


def main():
    app = QApplication([])
    fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    for name in ('segoeui.ttf', 'segoeuib.ttf', 'seguisym.ttf', 'SegUIVar.ttf'):
        QFontDatabase.addApplicationFont(str(fonts / name))
    app.setStyleSheet(STYLE)
    Installer.inventory = lambda self: ([], 0, 0)    # captura não lê o PC real
    output = Path(__file__).with_name('screenshots')
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        fake = Path(temporary)
        history.add('Backup', 'full', r'F:\Backup-TDF\TimeDeFora-full-exemplo.tdfbackup', True, fake)
        window = Window(history_folder=fake)
        window.show()

        def capture(name):
            app.processEvents()
            window.grab().save(str(output / name))

        window.destination.setText(r'E:\Backup-TDF')
        window.included.setText('Vai incluir 1,4 GB antes de compactar.')
        capture('janela-sistema.png')
        window.create_scope.full.setChecked(True)
        if window.measure_task:
            window.measure_task.wait()
        app.processEvents()
        window.included.setText('Vai incluir 3,8 GB antes de compactar.')
        window.source.setText(r'F:\Backup-TDF\TimeDeFora-full-exemplo.tdfbackup')
        window.restore_scope.full.setChecked(True)
        window.stages.addItems(['✓  Conferir backup e senha', '✓  Restaurar arquivos',
                                '…  Recriar segredos para este usuário', '○  Instalar ferramentas'])
        window.bar.setRange(0, 4)
        window.bar.setValue(2)
        window.log.setPlainText('Prévia com dados fictícios. Nenhuma operação foi executada.')
        capture('janela-full.png')
        window.close()


if __name__ == '__main__':
    main()
