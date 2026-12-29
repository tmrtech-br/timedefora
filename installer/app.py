"""Time de Fora — Backup e Restauração. Trabalho bloqueante sempre fora da thread gráfica."""
import os
from pathlib import Path
import shutil
import sys

from PySide6.QtCore import QThread, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFileDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMainWindow, QMessageBox, QProgressBar, QPushButton, QRadioButton,
    QScrollArea, QTabWidget, QTextEdit, QVBoxLayout, QWidget)

from installer import history, pack
from installer.engine import NOT_INCLUDED, Installer, Runner, Settings, StageError
from installer.files import BackupError
from installer.vault import VaultError

STYLE = '''
QWidget { background: #100d1c; color: #f3effa; font-family: "Segoe UI Variable Text", "Segoe UI"; font-size: 14px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 24px; font-weight: 700; }
QLabel#heading { font-size: 20px; font-weight: 600; }
QLabel#muted { color: #b8adc9; font-size: 13px; }
QLabel#error { color: #ffb4a8; }
QFrame#panel { background: #19132a; border: 1px solid #3b2f55; border-radius: 14px; }
QFrame#panel QRadioButton, QFrame#panel QLabel, QFrame#panel QWidget#scope { background: transparent; }
QFrame#panel QLabel#block { background: #4a2470; }
QFrame#panel QLabel#block:disabled { background: transparent; }
QLabel#block { border: 1px solid #b780e1; background: #4a2470; border-radius: 6px; padding: 10px; font-weight: 600; }
QLabel#block:disabled { border: 1px dashed #4c3b61; background: transparent; color: #8a7d99; }
QPushButton { background: #302141; border: 1px solid #60417d; border-radius: 8px; padding: 9px 16px; font-weight: 600; }
QPushButton:hover { background: #49305f; }
QPushButton#primary { background: #8e42ce; border-color: #b780e1; padding: 13px 16px; }
QPushButton#primary:hover { background: #9d55da; }
QPushButton:disabled, QPushButton#primary:disabled { color: #8a7d99; background: #241c30; border-color: #3b2f55; }
QLineEdit, QTextEdit, QListWidget { background: #100d1c; border: 1px solid #4c3b61; border-radius: 8px; padding: 8px; }
QPushButton:focus, QLineEdit:focus, QRadioButton:focus, QListWidget:focus { border: 2px solid #c9a6ff; }
QRadioButton { spacing: 8px; font-size: 15px; padding: 3px; border: 2px solid transparent; border-radius: 6px; }
QRadioButton:disabled { color: #6f6480; }
QRadioButton::indicator { width: 14px; height: 14px; border-radius: 8px; border: 1px solid #b8adc9; background: #100d1c; }
QRadioButton::indicator:checked { width: 8px; height: 8px; border: 4px solid #c9a6ff; background: #100d1c; }
QScrollBar:vertical { background: #100d1c; width: 10px; }
QScrollBar::handle:vertical { background: #4c3b61; border-radius: 5px; min-height: 32px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QProgressBar { background: #19132a; border: 1px solid #3b2f55; border-radius: 6px; height: 14px; text-align: center; font-size: 11px; }
QProgressBar::chunk { background: #8e42ce; border-radius: 5px; }
QTabWidget::pane { border: 1px solid #3b2f55; border-radius: 8px; }
QTabBar::tab { background: transparent; color: #b8adc9; padding: 8px 16px; }
QTabBar::tab:selected { color: #f3effa; border-bottom: 2px solid #c9a6ff; }
'''

SCOPE_NAMES = {'sistema': 'Sistema', 'full': 'Full'}


def size_text(value):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{value:.0f} {unit}' if unit in ('B', 'KB') else f'{value:.1f} {unit}'.replace('.', ',')
        value /= 1024


def free_space(path):
    """Espaço livre do disco que receberá o caminho, mesmo que a pasta ainda não exista."""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return shutil.disk_usage(candidate).free
    return None


def label(text, kind=None):
    widget = QLabel(text)
    widget.setWordWrap(True)
    if kind:
        widget.setObjectName(kind)
    return widget


def button(text, callback, primary=False):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName('primary')
    widget.setCursor(Qt.PointingHandCursor)
    widget.clicked.connect(lambda checked=False: callback())
    return widget


def safe_message(exc):
    """Erro externo pode conter nomes sensíveis: só mensagens do próprio aplicativo são mostradas."""
    if isinstance(exc, (StageError, BackupError, VaultError)):
        return str(exc)
    return 'Não foi possível concluir. Confira as pastas e as permissões e tente novamente.'


class Task(QThread):
    done = Signal(object, str)

    def __init__(self, action, parent=None):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.done.emit(self.action(), '')
        except Exception as exc:
            self.done.emit(None, safe_message(exc))


class Operation(QThread):
    update = Signal(int, str)
    bytes_done = Signal(int)
    result = Signal(bool)

    def __init__(self, runner, parent=None):
        super().__init__(parent)
        self.runner = runner

    def run(self):
        self.result.emit(self.runner.run(lambda i, state: self.update.emit(i, state)))


class ScopePicker(QWidget):
    """Sistema ou Full, desenhado como composição: o bloco Orca só acende no Full."""
    changed = Signal()

    def __init__(self, name):
        super().__init__()
        self.setObjectName('scope')
        self.setAttribute(Qt.WA_StyledBackground)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.system = QRadioButton('Sistema')
        self.full = QRadioButton('Full (Sistema + Orca)')
        self.system.setChecked(True)
        group = QButtonGroup(self)
        for radio in (self.system, self.full):
            radio.setAccessibleName(f'{name}: {radio.text()}')
            group.addButton(radio)
            row.addWidget(radio)
        row.addStretch()
        box.addLayout(row)
        blocks = QHBoxLayout()
        self.base = label('Sistema\nAPI, agente, avatares, logins PSN', 'block')
        self.orca = label('Orca\nbots, memórias, perfis de IA', 'block')
        self.orca.setEnabled(False)
        blocks.addWidget(self.base, 1)
        blocks.addWidget(self.orca, 1)
        box.addLayout(blocks)
        self.full.toggled.connect(lambda on: (self.orca.setEnabled(on), self.changed.emit()))

    @property
    def value(self):
        return 'full' if self.full.isChecked() else 'sistema'


class Window(QMainWindow):
    def __init__(self, history_folder=None):
        super().__init__()
        self.setWindowTitle('Time de Fora — Backup e Restauração')
        self.resize(1140, 860)
        self.setMinimumSize(980, 680)
        self.history_folder = history_folder
        self.runner = self.installer = self.operation = self.task = self.measure_task = None
        self.kind = ''
        self.pending_measure = False
        host = QWidget()
        box = QVBoxLayout(host)
        box.setContentsMargins(24, 20, 24, 20)
        box.setSpacing(14)
        box.addWidget(label('Time de Fora — Backup e Restauração', 'brand'))
        box.addWidget(label('Guarde o sistema neste PC ou num disco externo e traga de volta depois de formatar. '
                            'Nada é enviado para a internet.', 'muted'))
        self.root = self.path_row(box, 'Pasta do Time de Fora', r'E:\LocadoraOnline', self.pick_folder)
        panels = QHBoxLayout()
        panels.setSpacing(16)
        panels.addWidget(self.create_panel(), 1)
        panels.addWidget(self.restore_panel(), 1)
        box.addLayout(panels)
        self.status = label('', 'error')
        box.addWidget(self.status)
        box.addLayout(self.progress_row())
        box.addWidget(self.tabs(), 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(host)
        self.setCentralWidget(scroll)
        self.root.editingFinished.connect(self.measure)
        self.refresh_history()
        self.update_labels()

    # ---- montagem
    def path_row(self, box, caption, value, picker, extra=()):
        box.addWidget(label(caption))
        row = QHBoxLayout()
        edit = QLineEdit(value)
        edit.setAccessibleName(caption)
        row.addWidget(edit, 1)
        row.addWidget(button('Escolher', lambda: picker(edit, caption)))
        for text, callback in extra:
            row.addWidget(button(text, lambda callback=callback: callback(edit)))
        box.addLayout(row)
        return edit

    def password_field(self, box, caption):
        box.addWidget(label(caption))
        edit = QLineEdit()
        edit.setEchoMode(QLineEdit.Password)
        edit.setAccessibleName(caption)
        box.addWidget(edit)
        return edit

    def panel(self, title):
        frame = QFrame()
        frame.setObjectName('panel')
        box = QVBoxLayout(frame)
        box.setContentsMargins(20, 18, 20, 18)
        box.setSpacing(8)
        box.addWidget(label(title, 'heading'))
        return frame, box

    def create_panel(self):
        frame, box = self.panel('Criar backup')
        self.create_scope = ScopePicker('Criar')
        self.create_scope.changed.connect(self.update_labels)
        self.create_scope.changed.connect(self.measure)
        box.addWidget(self.create_scope)
        self.destination = self.path_row(box, 'Salvar em', '', self.pick_folder)
        self.destination.textChanged.connect(self.update_space)
        self.space = label('Escolha um disco diferente do sistema, se puder.', 'muted')
        box.addWidget(self.space)
        passwords = QHBoxLayout()
        first, second = QVBoxLayout(), QVBoxLayout()
        self.new_password = self.password_field(first, 'Senha (12 caracteres ou mais)')
        self.repeat_password = self.password_field(second, 'Repita a senha')
        passwords.addLayout(first)
        passwords.addLayout(second)
        box.addLayout(passwords)
        box.addWidget(label('Sem essa senha o backup não abre. Guarde fora deste PC.', 'muted'))
        self.included = label('', 'muted')
        box.addWidget(self.included)
        box.addWidget(label(f'Atenção: {NOT_INCLUDED}', 'error'))
        box.addStretch()
        self.create_button = button('', self.create, True)
        box.addWidget(self.create_button)
        return frame

    def restore_panel(self):
        frame, box = self.panel('Restaurar backup')
        self.restore_scope = ScopePicker('Restaurar')
        self.restore_scope.changed.connect(self.update_labels)
        box.addWidget(self.restore_scope)
        self.source = self.path_row(box, 'Arquivo de backup', '', self.pick_file,
                                    [('Pasta antiga', lambda edit: self.pick_folder(edit, 'Backup antigo'))])
        self.source.textChanged.connect(self.inspect)
        self.source_info = label('Escolha um arquivo .tdfbackup.', 'muted')
        box.addWidget(self.source_info)
        self.restore_password = self.password_field(box, 'Senha usada ao criar o backup')
        self.windows_password = self.password_field(box, 'Senha da conta Windows atual (opcional para início automático)')
        box.addWidget(label('Use a senha da conta, não o PIN. Deixe em branco para restaurar sem registrar a tarefa.', 'muted'))
        box.addWidget(label('O arquivo é conferido antes de qualquer gravação, e você confirma '
                            'antes de substituir algo.', 'muted'))
        box.addWidget(label(f'Atenção: {NOT_INCLUDED}', 'error'))
        box.addStretch()
        self.restore_button = button('', self.restore, True)
        box.addWidget(self.restore_button)
        return frame

    def progress_row(self):
        row = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setAccessibleName('Progresso')
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        row.addWidget(self.bar, 1)
        self.retry = button('Tentar a etapa de novo', self.start)
        self.panel_link = button('Abrir painel', lambda: QDesktopServices.openUrl(QUrl('http://127.0.0.1:8770/')))
        for widget in (self.retry, self.panel_link):
            widget.setVisible(False)
            row.addWidget(widget)
        return row

    def tabs(self):
        tabs = QTabWidget()
        tabs.setMinimumHeight(180)
        progress = QWidget()
        row = QHBoxLayout(progress)
        self.stages = QListWidget()
        self.stages.setAccessibleName('Etapas')
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setAccessibleName('Registro sem segredos')
        self.log.setPlaceholderText('O registro da operação aparece aqui.')
        row.addWidget(self.stages, 2)
        row.addWidget(self.log, 3)
        tabs.addTab(progress, 'Andamento')
        self.history_list = QListWidget()
        self.history_list.setAccessibleName('Histórico local')
        tabs.addTab(self.history_list, 'Histórico')
        return tabs

    # ---- seletores e informações
    def pick_folder(self, edit, caption):
        path = QFileDialog.getExistingDirectory(self, caption, edit.text())
        if path:
            edit.setText(os.path.normpath(path))
            if edit is self.root:
                self.measure()

    def pick_file(self, edit, caption):
        path, _ = QFileDialog.getOpenFileName(self, caption, edit.text(), f'Backup Time de Fora (*{pack.SUFFIX})')
        if path:
            edit.setText(os.path.normpath(path))

    def update_labels(self):
        self.create_button.setText(f'Criar backup {SCOPE_NAMES[self.create_scope.value]}')
        self.restore_button.setText(f'Restaurar backup {SCOPE_NAMES[self.restore_scope.value]}')

    def update_space(self):
        text = self.destination.text().strip()
        try:
            free = free_space(Path(text)) if text and Path(text).is_absolute() else None
        except OSError:
            free = None
        self.space.setText(f'Livre no disco de destino: {size_text(free)}' if free is not None
                           else 'Escolha um disco diferente do sistema, se puder.')

    def measure(self):
        """Mostra o que será incluído e o tamanho, sem travar a janela."""
        root = self.root.text().strip()
        if not root:
            return
        if self.measure_task and self.measure_task.isRunning():
            self.pending_measure = True
            return
        settings = Settings(Path(self.destination.text().strip() or '.'), Path(root), '', 'save',
                            scope=self.create_scope.value)
        self.included.setText('Calculando o que será incluído…')
        self.measure_task = Task(Installer(settings).inventory, self)
        self.measure_task.done.connect(self.measured)
        self.measure_task.start()

    def measured(self, result, error):
        if self.pending_measure:
            self.pending_measure = False
            self.measure_task.wait()
            self.measure()
            return
        if error:
            self.included.setText(error)
            return
        totals, total, links = result
        lines = [f'{name}: {size_text(size)}' for name, count, size in totals]
        self.included.setText(f'Vai incluir {size_text(total)} antes de compactar.')
        self.included.setToolTip('\n'.join(lines))
        if self.runner is None:
            self.log.setPlainText('O que entra no backup:\n' + '\n'.join(lines))

    def inspect(self):
        """Cabeçalho do arquivo escolhido: modo, data e tamanho (a senha confere o resto depois)."""
        self.restore_scope.full.setEnabled(True)
        text = self.source.text().strip()
        path = Path(text)
        if not text or not path.exists():
            self.source_info.setText('Escolha um arquivo .tdfbackup.')
            return
        if path.is_dir():
            self.source_info.setText('Backup no formato antigo (pasta).')
            return
        try:
            header = pack.read_header(path)
            self.source_info.setText(f'Backup {SCOPE_NAMES[header["mode"]]} de {header["created"][:10]}, '
                                     f'{size_text(header["bytes"])}.' + self.partial_text(header.get('missing')))
        except (BackupError, KeyError, TypeError) as exc:
            self.source_info.setText(str(exc) if isinstance(exc, BackupError) else 'Backup ilegível.')
            return
        if header['mode'] == 'sistema':
            self.restore_scope.system.setChecked(True)
            self.restore_scope.full.setEnabled(False)

    @staticmethod
    def partial_text(missing):
        if not missing:
            return ''
        more = f' e mais {len(missing) - 3}' if len(missing) > 3 else ''
        return f'\nBackup PARCIAL, faltam: {"; ".join(str(item) for item in missing[:3])}{more}.'

    def refresh_history(self):
        self.history_list.clear()
        for item in history.load(self.history_folder):
            result = 'falhou' if not item.get('ok') else 'PARCIAL' if item.get('partial') else 'concluído'
            self.history_list.addItem(f'{item.get("when")}   {item.get("operation")} '
                                      f'{SCOPE_NAMES.get(item.get("scope"), "")}, {result}\n{item.get("path")}')
        if not self.history_list.count():
            self.history_list.addItem('Nenhuma operação neste PC ainda.')

    # ---- operações
    def busy(self):
        return any(t is not None and t.isRunning() for t in (self.operation, self.task))

    def set_busy(self, busy):
        for widget in (self.create_button, self.restore_button, self.root, self.destination, self.source,
                       self.create_scope, self.restore_scope):
            widget.setEnabled(not busy)

    def fail(self, message):
        self.status.setText(message)

    def create(self):
        if self.busy():
            return
        root, destination = self.root.text().strip(), self.destination.text().strip()
        password = self.new_password.text()
        if not root or not destination:
            return self.fail('Informe a pasta do Time de Fora e onde salvar.')
        if len(password) < 12:
            return self.fail('Use uma senha de pelo menos 12 caracteres.')
        if password != self.repeat_password.text():
            return self.fail('As senhas não conferem.')
        settings = Settings(Path(destination), Path(root), password, 'save', scope=self.create_scope.value)
        self.new_password.clear()
        self.repeat_password.clear()
        self.begin('Backup', Installer(settings))

    def restore(self):
        if self.busy():
            return
        root, source = self.root.text().strip(), self.source.text().strip()
        password = self.restore_password.text()
        if not root or not source or not Path(source).exists():
            return self.fail('Informe a pasta do Time de Fora e o backup a restaurar.')
        if len(password) < 12:
            return self.fail('Informe a senha do backup.')
        settings = Settings(Path(source), Path(root), password, 'restore', scope=self.restore_scope.value)
        settings.windows_password = self.windows_password.text()
        installer = Installer(settings)
        self.status.setText('Conferindo o backup…')
        self.set_busy(True)
        self.task = Task(installer.preview if installer.packed else installer.preview_folder, self)
        self.task.done.connect(lambda result, error: self.previewed(installer, result, error))
        self.task.start()

    def previewed(self, installer, result, error):
        self.task.wait()
        self.set_busy(False)
        self.status.setText('')
        if error:
            return self.fail(error)
        if result:
            counts = result[0]
            detail = (f'{counts["novos"]} arquivo(s) novos, {counts["substituidos"]} serão substituídos e '
                      f'{counts["preservados"]} mais recentes neste PC serão mantidos.')
        else:
            detail = 'Arquivos existentes podem ser substituídos; os mais recentes são mantidos.'
        newer_secrets = list(installer.newer_secrets)
        secrets_note = ''
        if newer_secrets:
            listed = ', '.join(newer_secrets[:5])
            more = f' e mais {len(newer_secrets) - 5}' if len(newer_secrets) > 5 else ''
            secrets_note = (f'\nSegredos (.dpapi) mais novos ou sem data confiável no backup ({len(newer_secrets)}): '
                            f'{listed}{more}. Por padrão eles serão mantidos.')
        orca = ('\nOs dados do Orca não serão alterados.' if installer.s.scope == 'sistema'
                else '\nOs dados do Orca também serão restaurados; feche o Orca.')
        partial = self.partial_text(installer.meta.get('meta', {}).get('missing'))
        if not self.ask('Confirmar restauração',
                        f'{detail}{secrets_note}{orca}{partial}\n\n{NOT_INCLUDED}\n\nRestaurar agora?'):
            return
        if newer_secrets:
            items = '\n'.join(f'- {name}' for name in newer_secrets[:10])
            more = f'\n- e mais {len(newer_secrets) - 10}' if len(newer_secrets) > 10 else ''
            overwrite_msg = (
                'Os segredos (.dpapi) abaixo já existem neste PC e são mais novos (ou o backup não tem data confiável):\n'
                f'{items}{more}\n\n'
                'Sobrescrever esses segredos pelos do backup?\n'
                'Escolha "Não" para manter os segredos deste PC (recomendado).'
            )
            installer.s.overwrite_newer_secrets = self.ask('Sobrescrever segredos existentes?', overwrite_msg)
        installer.s.confirmed = True
        self.restore_password.clear()
        self.windows_password.clear()
        self.begin('Restauração', installer)

    def ask(self, title, text):
        return QMessageBox.question(self, title, text, QMessageBox.Yes | QMessageBox.No,
                                    QMessageBox.No) == QMessageBox.Yes

    def begin(self, kind, installer):
        self.kind, self.installer = kind, installer
        self.startup_retry_required = False
        self.runner = Runner(installer.steps())
        self.stages.clear()
        self.log.clear()
        for name, _ in self.runner.steps:
            self.stages.addItem(f'○  {name}')
        history.log(f'{kind} {SCOPE_NAMES[installer.s.scope]} iniciado', self.history_folder)
        self.start()

    def start(self):
        if self.busy() or self.runner is None:
            return
        if (self.startup_retry_required and self.runner.completed < len(self.runner.steps)
                and self.runner.steps[self.runner.completed][1].__name__ in ('startup', 'require_startup_credential')
                and not self.installer.s.windows_password):
            if not self.windows_password.text():
                self.status.setText('Informe novamente a senha Windows em Restaurar backup e tente a etapa de novo.')
                return
            self.installer.s.windows_password = self.windows_password.text()
            self.windows_password.clear()
        self.startup_retry_required = False
        self.status.setText('')
        self.retry.setVisible(False)
        self.panel_link.setVisible(False)
        self.set_busy(True)
        self.bar.setRange(0, len(self.runner.steps))
        self.bar.setValue(self.runner.completed)
        self.operation = Operation(self.runner, self)
        self.operation.update.connect(self.advance)
        self.operation.result.connect(self.finished)
        self.installer.s.progress = self.operation.bytes_done.emit
        self.operation.bytes_done.connect(self.byte_progress)
        self.operation.start()

    def byte_progress(self, percent):
        self.bar.setRange(0, 100)
        self.bar.setValue(percent)

    def advance(self, index, state):
        name = self.runner.steps[index][0]
        mark = '✓' if state == 'OK' else '…' if state == 'Executando' else '!'
        self.stages.item(index).setText(f'{mark}  {name}')
        self.stages.setCurrentRow(index)
        if state == 'Executando':       # volta a contar etapas depois de uma barra de cópia
            self.bar.setRange(0, len(self.runner.steps))
            self.bar.setValue(index)
        self.log.append(f'{name}: {state}')
        history.log(f'{name}: {state}', self.history_folder)
        if state not in ('OK', 'Executando'):
            self.status.setText(state)

    def finished(self, success):
        self.operation.wait()
        self.set_busy(False)
        self.startup_retry_required = not success
        settings = self.installer.s
        self.bar.setRange(0, len(self.runner.steps))
        self.bar.setValue(self.runner.completed)
        for text in settings.warnings:
            self.log.append(f'Atenção: {text}')
            history.log(f'Atenção: {text}', self.history_folder)
        if success:
            self.log.append(f'Backup criado em {settings.result}' if self.kind == 'Backup'
                            else settings.report or 'Restauração concluída.')
            settings.password = ''
        partial = success and self.kind == 'Backup' and bool(settings.missing)
        if partial:
            self.status.setText(f'Backup PARCIAL: {len(settings.missing)} parte(s) ficaram fora. Veja o registro.')
            for text in settings.missing:
                self.log.append(f'Fora do backup: {text}')
                history.log(f'Fora do backup: {text}', self.history_folder)
        self.retry.setVisible(not success)
        self.panel_link.setVisible(success and self.kind != 'Backup')
        path = settings.result if self.kind == 'Backup' and settings.result else settings.backup
        history.add(self.kind, settings.scope, path, success, self.history_folder, partial)
        self.refresh_history()

    def closeEvent(self, event):
        if self.busy():
            QMessageBox.information(self, 'Operação em andamento', 'Aguarde terminar antes de fechar.')
            event.ignore()
            return
        if self.measure_task and self.measure_task.isRunning():
            self.measure_task.wait()
        if self.installer:
            self.installer.s.password = ''
            self.installer.s.windows_password = ''
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet(STYLE)
    window = Window()
    window.show()
    window.measure()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
