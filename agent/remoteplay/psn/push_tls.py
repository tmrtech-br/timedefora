# SPDX-License-Identifier: AGPL-3.0-only
"""Strict, root-anchored trust for the PSN PUSH WebSocket only. No AIA fetch."""
from hashlib import sha256
from pathlib import Path
import ssl

import certifi

INTERMEDIATE_PATH = Path(__file__).with_name('certs') / 'comodo_rsa_dv_secure_server_ca.pem'
INTERMEDIATE_SHA256 = '02ab57e4e67a0cb48dd2ff34830e8ac40f4476fb08ca6be3f5cd846f646840f0'

# OpenSSL verify codes mapped to fixed text: never copy exception messages.
CERTIFICATE_MESSAGES = {
    2: 'unable to get issuer certificate',
    9: 'certificate is not yet valid',
    10: 'certificate has expired',
    18: 'self-signed certificate',
    19: 'self-signed certificate in certificate chain',
    20: 'unable to get local issuer certificate',
    21: 'unable to verify the first certificate',
    62: 'hostname mismatch',
    64: 'IP address mismatch',
}
CERTIFICATE_UNKNOWN = 'certificate verification failed'


def safe_certificate_fields(hostname=None, verify_code=None):
    # Import lazily to share the existing endpoint allowlist without a cycle.
    from .negotiation import SONY_FQDN
    host = hostname if isinstance(hostname, str) and len(hostname) <= 253 and SONY_FQDN.fullmatch(hostname) else '-'
    code = verify_code if type(verify_code) is int and 0 < verify_code <= 9999 else 0
    return host, code, CERTIFICATE_MESSAGES.get(code, CERTIFICATE_UNKNOWN)


def create_push_ssl_context() -> ssl.SSLContext:
    pem = INTERMEDIATE_PATH.read_text(encoding='ascii')
    # Hash the exact DER bytes loaded below; comments/line endings are immaterial.
    if pem.count('-----BEGIN CERTIFICATE-----') != 1 or pem.count('-----END CERTIFICATE-----') != 1:
        raise ValueError('Invalid PSN PUSH intermediate certificate bundle')
    start = pem.index('-----BEGIN CERTIFICATE-----')
    end = pem.index('-----END CERTIFICATE-----') + len('-----END CERTIFICATE-----')
    certificate = pem[start:end]
    der = ssl.PEM_cert_to_DER_cert(certificate)
    if sha256(der).hexdigest() != INTERMEDIATE_SHA256:
        raise ValueError('PSN PUSH intermediate certificate fingerprint mismatch')
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    ctx.verify_flags |= ssl.VERIFY_X509_STRICT
    ctx.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.load_verify_locations(cadata=certificate)
    return ctx
