"""Interface Qt; operações bloqueantes executadas fora da thread gráfica."""
import os
from pathlib import Path
import sys

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMainWindow, QMessageBox, QPushButton, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget)

from installer.engine import Installer, MANUAL, Runner, Settings

STYLE = '''
QWidget { background: #100d1c; color: #f3effa; font-family: "Segoe UI"; font-size: 14px; }
QLabel#brand { font-size: 22px; font-weight: 700; color: #c9a6ff; }
QLabel#title { font-size: 34px; font-weight: 700; }
QLabel#muted { color: #b8adc9; font-size: 15px; }
QWidget#rail { background: #1e1630; border-radius: 16px; }
QWidget#rail QLabel { background: transparent; }
QPushButton { background: #302141; border: 1px solid #60417d; border-radius: 9px; padding: 14px 22px; font-weight: 600; }
QPushButton:hover { background: #49305f; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus { border: 2px solid #c9a6ff; }
QPushButton#primary { background: #8e42ce; border-color: #b780e1; }
QPushButton:disabled { color: #8a7d99; background: #241c30; }
QLineEdit, QComboBox, QTextEdit, QListWidget { background: #20192e; border: 1px solid #4c3b61; border-radius: 8px; padding: 12px; }
QListWidget::item { padding: 8px; }
QListWidget::item:selected { background: #50316d; }
QCheckBox { spacing: 12px; }
'''


def label(text, kind=None):
    widget = QLabel(text)
    widget.setWordWrap(True)
    if kind:
        widget.setObjectName(kind)
    return widget


class Worker(QThread):
    update = Signal(int, str)
    result = Signal(bool)

    def __init__(self, runner):
        super().__init__()
        self.runner = runner

    def run(self):
        self.result.emit(self.runner.run(lambda i, state: self.update.emit(i, state)))


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Time de Fora • Assistente de instalação')
        self.resize(1100, 800)
        self.setMinimumSize(960, 740)
        self.worker = None
        self.runner = None
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(28, 28, 28, 28)
        row.setSpacing(32)
        rail = QWidget()
        rail.setObjectName('rail')
        rail.setFixedWidth(235)
        nav = QVBoxLayout(rail)
        nav.setContentsMargins(24, 30, 24, 30)
        nav.addWidget(label('Time de Fora', 'brand'))
        nav.addWidget(label('Seu sistema.\nNo próximo computador.', 'muted'))
        nav.addSpacing(42)
        self.navigation = label('1   Escolha o que fazer\n\n2   Pastas e cofre\n\n3   Acompanhe as etapas\n\n4   Próximos passos')
        nav.addWidget(self.navigation)
        nav.addStretch()
        nav.addWidget(label('Backup portátil\nWindows 10 / 11 · 64 bits', 'muted'))
        row.addWidget(rail)
        self.pages = QStackedWidget()
        row.addWidget(self.pages, 1)
        self.setCentralWidget(host)
        self.welcome()
        self.configure()
        self.progress()
        self.summary()

    def page(self, title, subtitle):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(18)
        layout.addWidget(label(title, 'title'))
        layout.addWidget(label(subtitle, 'muted'))
        self.pages.addWidget(page)
        return layout

    def button(self, text, callback, primary=False):
        b = QPushButton(text)
        if primary:
            b.setObjectName('primary')
        b.clicked.connect(callback)
        return b

    def welcome(self):
        box = self.page('Leve o Time de Fora\ncom você.',
                        'Escolha um backup, restaure suas configurações e prepare o sistema para voltar a jogar.')
        box.addSpacing(24)
        for title, mode in [('Preparar um novo PC', 'new'), ('Restaurar um backup', 'restore'), ('Salvar tudo deste PC', 'save')]:
            box.addWidget(self.button(title, lambda checked=False, m=mode: self.choose(m), mode == 'new'))
        box.addStretch()
        box.addWidget(label('Para salvar ou restaurar, feche o Orca por completo antes de continuar.\nO backup inclui configurações de contas e SSH: guarde a pasta em local protegido.', 'muted'))

    def choose(self, mode):
        self.mode = mode
        self.mode_name.setText({'new': 'Preparar um novo PC', 'restore': 'Restaurar um backup', 'save': 'Salvar tudo deste PC'}[mode])
        self.confirm.setVisible(mode == 'save')
        self.confirm_label.setVisible(mode == 'save')
        self.pages.setCurrentIndex(1)

    def folder(self, box, caption, value):
        box.addWidget(label(caption))
        row = QHBoxLayout()
        edit = QLineEdit(value)
        edit.setAccessibleName(caption)
        row.addWidget(edit, 1)
        def browse():
            path = QFileDialog.getExistingDirectory(self, caption, edit.text())
            if path:
                edit.setText(path)
        row.addWidget(self.button('Escolher pasta', browse))
        box.addLayout(row)
        return edit

    def configure(self):
        box = self.page('Pastas e proteção', 'Os segredos do cofre serão protegidos para o usuário atual do Windows.')
        self.mode_name = label('Restaurar um backup')
        box.addWidget(self.mode_name)
        self.backup = self.folder(box, 'Pasta do backup (ao salvar, use uma pasta nova e vazia)', '')
        self.root = self.folder(box, 'Raiz do Time de Fora', r'E:\LocadoraOnline')
        box.addWidget(label('Senha do cofre · mínimo de 12 caracteres'))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setAccessibleName('Senha do cofre')
        box.addWidget(self.password)
        self.confirm_label = label('Repita a senha ao salvar')
        box.addWidget(self.confirm_label)
        self.confirm = QLineEdit()
        self.confirm.setEchoMode(QLineEdit.Password)
        self.confirm.setAccessibleName('Confirmar senha do cofre')
        box.addWidget(self.confirm)
        self.consent = QCheckBox('Conferi as pastas e fechei o Orca. Ao restaurar, arquivos existentes podem ser substituídos.')
        box.addWidget(self.consent)
        self.error = label('', 'muted')
        box.addWidget(self.error)
        box.addStretch()
        row = QHBoxLayout()
        row.addWidget(self.button('Voltar', lambda: self.pages.setCurrentIndex(0)))
        row.addWidget(self.button('Começar', self.begin, True))
        box.addLayout(row)

    def begin(self):
        if not self.backup.text().strip() or not self.root.text().strip() or len(self.password.text()) < 12:
            self.error.setText('Informe as pastas e uma senha de pelo menos 12 caracteres.')
            return
        if self.mode == 'save' and self.password.text() != self.confirm.text():
            self.error.setText('As senhas não conferem.')
            return
        if not self.consent.isChecked():
            self.error.setText('Confira as pastas e feche o Orca antes de começar.')
            return
        self.settings = Settings(Path(self.backup.text().strip()), Path(self.root.text().strip()), self.password.text(), self.mode)
        self.password.clear()
        self.confirm.clear()
        self.runner = Runner(Installer(self.settings).steps())
        self.stages.clear()
        self.log.clear()
        for name, action in self.runner.steps:
            self.stages.addItem(f'○  {name}')
        self.pages.setCurrentIndex(2)
        self.run()

    def progress(self):
        box = self.page('Tudo em seu lugar.', 'Cada etapa só continua quando a anterior termina. Se algo falhar, corrija e tente essa etapa novamente.')
        self.stages = QListWidget()
        self.stages.setAccessibleName('Progresso das etapas')
        box.addWidget(self.stages, 3)
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumHeight(130)
        self.log.setAccessibleName('Registro de progresso sem segredos')
        box.addWidget(self.log, 1)
        row = QHBoxLayout()
        self.retry = self.button('Tentar de novo a etapa que falhou', self.run)
        self.reconfigure = self.button('Rever pastas e senha', lambda: self.pages.setCurrentIndex(1))
        self.next = self.button('Ver resumo', lambda: self.pages.setCurrentIndex(3), True)
        row.addWidget(self.retry)
        row.addWidget(self.reconfigure)
        row.addWidget(self.next)
        box.addLayout(row)

    def run(self):
        self.retry.setEnabled(False)
        self.reconfigure.setEnabled(False)
        self.next.setEnabled(False)
        self.worker = Worker(self.runner)
        self.worker.update.connect(self.update)
        self.worker.result.connect(self.finished)
        self.worker.start()

    def update(self, i, state):
        name = self.runner.steps[i][0]
        prefix = '✓' if state == 'OK' else '…' if state == 'Executando' else '!'
        self.stages.item(i).setText(f'{prefix}  {name} — {state}')
        self.stages.setCurrentRow(i)
        self.log.append(f'{name}: {state}')

    def finished(self, success):
        self.worker.wait()
        self.retry.setEnabled(not success)
        self.reconfigure.setEnabled(not success)
        self.next.setEnabled(True)
        self.summary_title.setText('Backup conferido.' if success and self.mode == 'save' else 'Sistema preparado.' if success else 'Há uma etapa pendente.')
        warnings = ''.join(f'ATENÇÃO: {text}\n' for text in self.settings.warnings)
        self.summary_text.setText(('A cópia foi salva e seu manifesto foi conferido.\n\n' if self.mode == 'save' else '')
                                  + (warnings + '\n' if warnings else '') + MANUAL)
        self.panel.setEnabled(success and self.mode != 'save')
        if success:
            self.settings.password = ''

    def summary(self):
        box = self.page('Próximos passos', 'Algumas configurações precisam de você no novo computador.')
        self.summary_title = label('Aguardando as etapas', 'brand')
        box.addWidget(self.summary_title)
        self.summary_text = label(MANUAL)
        box.addWidget(self.summary_text)
        box.addStretch()
        self.panel = self.button('Abrir painel Time de Fora', lambda: QDesktopServices.openUrl(QUrl('http://127.0.0.1:8770/')), True)
        self.panel.setEnabled(False)
        box.addWidget(self.panel)
        box.addWidget(self.button('Voltar às etapas', lambda: self.pages.setCurrentIndex(2)))

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, 'Etapa em andamento', 'Aguarde a etapa terminar antes de fechar o assistente.')
            event.ignore()
        else:
            if hasattr(self, 'settings'):
                self.settings.password = ''
            event.accept()


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    window = Window()
    window.show()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
