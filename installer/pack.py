"""Contêiner TDFB2: um único arquivo local, inteiro cifrado por senha.

Layout: MAGIC, tamanho do cabeçalho (4 bytes), cabeçalho JSON público e blocos AES-256-GCM.
O conteúdo dos blocos é um tar.gz; o último membro é o manifesto com o SHA-256 de cada arquivo.
Nada depende do DPAPI, então o backup abre depois de formatar o Windows. Não usa rede nem
arquivos temporários em claro.
"""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tarfile
import time
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from installer.files import BackupError, safe_file

MAGIC = b'TDFB2\n'
SUFFIX = '.tdfbackup'
ITERATIONS = 600000
CHUNK = 1024 * 1024
MANIFEST = '_meta/MANIFESTO.json'
MAX_HEADER = 65536
BAD = 'Senha errada ou backup corrompido/incompleto.'


def _cipher(password, salt):
    if len(password) < 12:
        raise BackupError('Use uma senha de pelo menos 12 caracteres.')
    return AESGCM(hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, ITERATIONS, 32))


class _Writer(io.RawIOBase):
    def __init__(self, stream, cipher, binding):
        self.stream, self.cipher, self.binding = stream, cipher, binding
        self.buffer, self.counter = bytearray(), 0

    def writable(self):
        return True

    def write(self, data):
        self.buffer += data
        while len(self.buffer) > CHUNK:
            self._emit(bytes(self.buffer[:CHUNK]), b'\x00')
            del self.buffer[:CHUNK]
        return len(data)

    def _emit(self, plain, final):
        sealed = self.cipher.encrypt(self.counter.to_bytes(12, 'big'), plain, self.binding + final)
        self.stream.write(final + struct.pack('>I', len(sealed)) + sealed)
        self.counter += 1

    def finish(self):
        self._emit(bytes(self.buffer), b'\x01')
        self.buffer.clear()


class _Reader(io.RawIOBase):
    def __init__(self, stream, cipher, binding):
        self.stream, self.cipher, self.binding = stream, cipher, binding
        self.buffer, self.counter, self.finished = b'', 0, False

    def readable(self):
        return True

    def _next(self):
        head = self.stream.read(5)
        if len(head) != 5 or head[:1] not in (b'\x00', b'\x01'):
            raise BackupError(BAD)
        size = struct.unpack('>I', head[1:])[0]
        if size > CHUNK + 16:
            raise BackupError(BAD)
        sealed = self.stream.read(size)
        try:
            plain = self.cipher.decrypt(self.counter.to_bytes(12, 'big'), sealed, self.binding + head[:1])
        except InvalidTag:
            raise BackupError(BAD) from None
        self.counter += 1
        if head[:1] == b'\x01':
            self.finished = True
            if self.stream.read(1):
                raise BackupError(BAD)
        return plain

    def readinto(self, target):
        while not self.buffer and not self.finished:
            self.buffer = self._next()
        count = min(len(target), len(self.buffer))
        target[:count] = self.buffer[:count]
        self.buffer = self.buffer[count:]
        return count


class _Hashing:
    def __init__(self, stream):
        self.stream, self.sha = stream, hashlib.sha256()

    def read(self, size=-1):
        data = self.stream.read(size)
        self.sha.update(data)
        return data


class PackWriter:
    """Grava em `<destino>.partial` e só renomeia depois de reler e conferir tudo."""

    def __init__(self, target, password, header):
        self.target = Path(target)
        self.partial = self.target.with_name(self.target.name + '.partial')
        self.password = password
        self.header = dict(header, format='TDFB2', salt=os.urandom(16).hex(), iterations=ITERATIONS)
        self.files = {}

    def __enter__(self):
        raw = json.dumps(self.header, ensure_ascii=False).encode('utf-8')
        cipher = _cipher(self.password, bytes.fromhex(self.header['salt']))
        self.stream = self.partial.open('xb')
        try:
            prefix = MAGIC + struct.pack('>I', len(raw)) + raw
            self.stream.write(prefix)
            self.sink = _Writer(self.stream, cipher, hashlib.sha256(prefix).digest())
            self.gzip = gzip.GzipFile(fileobj=self.sink, mode='wb', compresslevel=1, mtime=0)
            self.tar = tarfile.open(fileobj=self.gzip, mode='w|', format=tarfile.PAX_FORMAT)
        except BaseException:
            self._discard()
            raise
        return self

    def _add(self, name, stream, size, mtime):
        if name in self.files:
            raise BackupError('Arquivo duplicado na seleção do backup.')
        info = tarfile.TarInfo(name)
        info.size, info.mtime = size, mtime
        hashing = _Hashing(stream)
        self.tar.addfile(info, hashing)
        self.files[name] = hashing.sha.hexdigest()

    def add_bytes(self, name, data):
        self._add(name, io.BytesIO(data), len(data), int(time.time()))

    def add_file(self, name, path):
        try:
            before = path.stat()
            with path.open('rb') as stream:
                self._add(name, stream, before.st_size, before.st_mtime)
            after = path.stat()
        except OSError:
            raise BackupError(f'Não foi possível ler um arquivo do backup: {name}. '
                              'Feche o programa que o usa e tente novamente.') from None
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise BackupError(f'Arquivo mudou durante a cópia: {name}. Feche o programa que o usa.')

    def __exit__(self, kind, value, traceback):
        if kind:
            self._discard()
            return False
        try:
            manifest = json.dumps(self.files, ensure_ascii=False).encode('utf-8')
            info = tarfile.TarInfo(MANIFEST)
            info.size = len(manifest)
            self.tar.addfile(info, io.BytesIO(manifest))
            self.tar.close()
            self.gzip.close()
            self.sink.finish()
            self.stream.flush()
            os.fsync(self.stream.fileno())
            self.stream.close()
            verify(self.partial, self.password)
            os.replace(self.partial, self.target)
        except BaseException:
            self._discard()
            raise
        return False

    def _discard(self):
        self.stream.close()
        self.partial.unlink(missing_ok=True)


def _header(stream):
    if stream.read(len(MAGIC)) != MAGIC:
        raise BackupError('O arquivo escolhido não é um backup do Time de Fora.')
    size = stream.read(4)
    if len(size) != 4 or struct.unpack('>I', size)[0] > MAX_HEADER:
        raise BackupError(BAD)
    raw = stream.read(struct.unpack('>I', size)[0])
    try:
        header = json.loads(raw.decode('utf-8'))
        salt = bytes.fromhex(header['salt'])
        if header['format'] != 'TDFB2' or header['iterations'] != ITERATIONS or header['mode'] not in ('sistema', 'full'):
            raise BackupError('Versão ou modo de backup incompatível com este aplicativo.')
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        if isinstance(exc, BackupError):
            raise
        raise BackupError(BAD) from None
    return header, salt, hashlib.sha256(MAGIC + size + raw).digest()


def read_header(path):
    """Cabeçalho público (modo, data, tamanho), sem senha. Só é autenticado por verify()."""
    try:
        with Path(path).open('rb') as stream:
            return _header(stream)[0]
    except OSError:
        raise BackupError('Não foi possível abrir o arquivo de backup.') from None


def walk(path, password, visit):
    """Percorre o backup chamando visit(info, stream) para cada arquivo; confere o manifesto no fim."""
    seen, manifest = {}, None
    try:
        with Path(path).open('rb') as stream:
            header, salt, binding = _header(stream)
            reader = _Reader(stream, _cipher(password, salt), binding)
            unzip = gzip.GzipFile(fileobj=reader, mode='rb')
            with tarfile.open(fileobj=unzip, mode='r|') as tar:
                for info in tar:
                    if not info.isfile() or info.name in seen or manifest is not None:
                        raise BackupError(BAD)
                    content = tar.extractfile(info)
                    if info.name == MANIFEST:
                        manifest = json.loads(content.read())
                        continue
                    safe_file(Path(path).parent, info.name)
                    hashing = _Hashing(content)
                    visit(info, hashing)
                    while hashing.read(CHUNK):
                        pass
                    seen[info.name] = hashing.sha.hexdigest()
            while unzip.read(CHUNK):
                pass
            if not reader.finished or manifest != seen:
                raise BackupError(BAD)
    except (tarfile.TarError, EOFError, zlib.error, gzip.BadGzipFile, json.JSONDecodeError):
        raise BackupError(BAD) from None
    return header


def verify_with_meta_times(path, password):
    """Confere o backup inteiro sem gravar nada. Retorna (cabeçalho, entries, meta, meta_mtimes)."""
    entries, meta, meta_mtimes = {}, {}, {}

    def visit(info, stream):
        if info.name.startswith('_meta/') and info.name != '_meta/locaplay.bundle':
            key = info.name[6:]
            meta[key] = stream.read()
            meta_mtimes[key] = info.mtime
        else:
            entries[info.name] = (info.size, info.mtime)

    header = walk(path, password, visit)
    return header, entries, meta, meta_mtimes


def verify(path, password):
    """Confere o backup inteiro sem gravar nada. Retorna (cabeçalho, {nome: (tamanho, mtime)}, meta)."""
    header, entries, meta, _ = verify_with_meta_times(path, password)
    return header, entries, meta
