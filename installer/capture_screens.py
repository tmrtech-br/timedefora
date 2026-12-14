"""Captura somente a UI com dados fictícios. Não roda nenhuma etapa."""
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QFontDatabase
from installer.app import STYLE, Window
from installer.engine import MANUAL


def main():
    app = QApplication([])
    fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    for name in ('segoeui.ttf', 'segoeuib.ttf', 'seguisym.ttf'):
        QFontDatabase.addApplicationFont(str(fonts / name))
    app.setStyleSheet(STYLE)
    window = Window()
    window.show()
    output = Path(__file__).with_name('screenshots')
    output.mkdir(exist_ok=True)
    def capture(name):
        app.processEvents()
        window.grab().save(str(output / name))
    capture('01-boas-vindas.png')
    window.choose('restore')
    window.backup.setText(r'F:\Backup-TimeDeFora')
    capture('02-restaurar.png')
    window.choose('save')
    capture('03-salvar.png')
    window.pages.setCurrentIndex(2)
    for text in ['✓  Conferir backup e senha — OK', '✓  Restaurar arquivos — OK',
                 '✓  Recriar segredos para este usuário — OK', '…  Ajustar caminhos — Executando',
                 '○  Instalar ferramentas', '○  Preparar código do Time de Fora',
                 '○  Criar ambientes e conferir painel', '○  Configurar energia',
                 '○  Registrar início automático', '○  Iniciar sistema', '○  Aguardar API responder']:
        window.stages.addItem(text)
    window.log.setPlainText('Prévia de interface com dados fictícios. Nenhuma instalação foi executada.')
    capture('04-progresso.png')
    window.pages.setCurrentIndex(3)
    window.summary_title.setText('Sistema preparado.')
    window.summary_text.setText(MANUAL)
    window.panel.setEnabled(True)
    capture('05-resumo.png')
    window.close()


if __name__ == '__main__':
    main()
