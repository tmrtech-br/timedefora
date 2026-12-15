"""Compatibilidade auditada para o BIO DTLS do aiortc 1.17.0 (card #341).

OpenSSL 4 pode gerar flights DTLS 1.3 maiores que a leitura única de 1500
bytes do aiortc. Restringimos o contexto a DTLS 1.2 antes de criar conexões,
sem substituir handshake, certificados, validação de fingerprint ou SRTP.
Remover esta adaptação somente após validar a drenagem/MTU na biblioteca.
"""
from functools import wraps
import threading

_install_lock = threading.Lock()


def ensure_dtls12():
    """Instala uma única vez; versões não auditadas falham antes de abrir mídia."""
    import aiortc
    from aiortc.rtcdtlstransport import RTCCertificate

    if aiortc.__version__ != '1.17.0':
        raise RuntimeError('Compatibilidade DTLS exige aiortc 1.17.0.')
    with _install_lock:
        original = RTCCertificate._create_ssl_context
        if getattr(original, '_locaplay_dtls12', False) is True:
            return

        @wraps(original)
        def create_context(self, srtp_profiles):
            context = original(self, srtp_profiles)
            # DTLS usa numeração inversa; 0xFEFD é DTLS 1.2 no OpenSSL.
            context.set_max_proto_version(0xFEFD)
            return context

        create_context._locaplay_dtls12 = True
        RTCCertificate._create_ssl_context = create_context
