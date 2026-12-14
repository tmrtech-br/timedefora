"""Integridade e remapeamento de caminhos sem executar conteúdo do backup."""
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re


class BackupError(ValueError):
    pass


def reject_links(path):
    """lstat mantém o atributo reparse (stat seguiria uma junction)."""
    for p in (path, *path.parents):
        if p.exists() or p.is_symlink():
            attrs = getattr(p.lstat(), 'st_file_attributes', 0)
            if p.is_symlink() or attrs & 1024:
                raise BackupError('Links e junctions não são permitidos nas pastas selecionadas.')


def safe_file(root, relative):
    win = PureWindowsPath(relative)
    if win.is_absolute() or win.drive or win.root or '..' in win.parts or ':' in relative:
        raise BackupError('Caminho inseguro no backup.')
    target = root.joinpath(*win.parts)
    if not target.resolve().is_relative_to(root.resolve()):
        raise BackupError('Arquivo fora da pasta de backup.')
    return target


def inventory(root):
    reject_links(root)
    result = []
    for p in root.rglob('*'):
        if p.is_symlink() or getattr(p.lstat(), 'st_file_attributes', 0) & 1024:
            raise BackupError('Links e junctions não são permitidos no backup.')
        if p.is_file() and p != root / 'MANIFESTO.sha256':
            result.append(p)
    return sorted(result)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def write_manifest(root):
    lines = [f'{digest(p)}  {p.relative_to(root)}' for p in inventory(root)]
    (root / 'MANIFESTO.sha256').write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')


def verify_manifest(root):
    manifest = root / 'MANIFESTO.sha256'
    if not manifest.is_file():
        raise BackupError('MANIFESTO.sha256 ausente. Gere uma cópia íntegra antes de restaurar.')
    seen = set()
    for line in manifest.read_text(encoding='utf-8-sig').splitlines():
        if not re.fullmatch(r'[a-fA-F0-9]{64}  .+', line):
            raise BackupError('Linha inválida no manifesto.')
        expected, relative = line.split('  ', 1)
        p = safe_file(root, relative)
        identity = str(p.resolve()).casefold()
        if identity in seen or not p.is_file() or digest(p) != expected.lower():
            raise BackupError('Backup diferente do manifesto; gere uma nova cópia íntegra.')
        seen.add(identity)
    actual = {str(p.resolve()).casefold() for p in inventory(root)}
    if seen != actual or not seen:
        raise BackupError('Há arquivos ausentes ou não listados no manifesto.')


def remap_text(text, mapping, json_mode=False):
    # Substituição simultânea: não remapear novamente um destino que contém uma origem.
    pairs = {old.rstrip('\\/'): new.rstrip('\\/') for old, new in mapping if old}
    if not pairs:
        return text
    def replace(value):
        pattern = re.compile('|'.join(re.escape(k) for k in sorted(pairs, key=len, reverse=True)), re.I)
        def sub(match):
            end = match.end()
            if end < len(value) and value[end] not in '\\/\"\' \r\n\t;':
                return match.group()
            return next(v for k, v in pairs.items() if k.casefold() == match.group().casefold())
        return pattern.sub(sub, value)
    if json_mode:
        def walk(value):
            if isinstance(value, str):
                return replace(value)
            if isinstance(value, list):
                return [walk(v) for v in value]
            if isinstance(value, dict):
                return {replace(k): walk(v) for k, v in value.items()}
            return value
        return json.dumps(walk(json.loads(text)), ensure_ascii=False, indent=2) + '\n'
    return replace(text)


def remap_tree(root, mapping):
    for p in inventory(root):
        if p.suffix.lower() not in {'.ps1', '.json', '.txt', '.cmd', '.bat'}:
            continue
        if any('venv' in part.lower() for part in p.relative_to(root).parts):
            continue
        raw = p.read_bytes()
        encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        try:
            text = raw.decode(encoding)
            changed = remap_text(text, mapping, p.suffix.lower() == '.json')
        except (UnicodeError, ValueError):
            raise BackupError('Configuração de texto inválida; revise o backup.') from None
        if changed != text:
            p.write_text(changed, encoding=encoding)
