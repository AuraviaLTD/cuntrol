"""Web Push sender: VAPID (RFC 8292) and aes128gcm payload encryption (RFC 8291).

Uses the `cryptography` package when it is installed. Without it, `AVAILABLE` is
False and the inbox simply offers no push; nothing else depends on this module.
"""
import base64
import hashlib
import hmac
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the host
    AVAILABLE = False

# Push services of the browsers we support. A subscription endpoint elsewhere is
# refused, so a stored subscription can never make this host call arbitrary URLs.
PUSH_HOSTS = ('fcm.googleapis.com', 'updates.push.services.mozilla.com', 'web.push.apple.com')
PUSH_HOST_SUFFIXES = ('.notify.windows.com', '.push.apple.com')


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def unb64u(text):
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _hkdf(salt, ikm, info, length):
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b'\x01', hashlib.sha256).digest()[:length]


def _public_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def allowed_endpoint(endpoint):
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    return (parts.scheme == 'https' and not parts.username and not parts.password and parts.port in (None, 443)
            and (host in PUSH_HOSTS or host.endswith(PUSH_HOST_SUFFIXES)))


def encrypt(plaintext, ua_public_b64, auth_b64, salt=None, private_key=None, record_size=4096):
    """Return the aes128gcm body for one push message (single record)."""
    ua_public = unb64u(ua_public_b64)
    auth = unb64u(auth_b64)
    if len(ua_public) != 65 or ua_public[0] != 4 or len(auth) != 16:
        raise ValueError('Ungültiges Push-Abonnement.')
    if len(plaintext) > record_size - 17 - 86:
        raise ValueError('Die Push-Nachricht ist zu lang.')
    salt = salt or os.urandom(16)
    key = private_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_bytes(key)
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh = key.exchange(ec.ECDH(), peer)
    ikm = _hkdf(auth, ecdh, b'WebPush: info\x00' + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b'Content-Encoding: aes128gcm\x00', 16)
    nonce = _hkdf(salt, ikm, b'Content-Encoding: nonce\x00', 12)
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext + b'\x02', None)
    return salt + struct.pack('!IB', record_size, len(as_public)) + as_public + ciphertext


def private_key_from_raw(raw32):
    return ec.derive_private_key(int.from_bytes(raw32, 'big'), ec.SECP256R1())


class Vapid:
    """The application server identity. The key is created once and kept private."""

    def __init__(self, path, subject):
        if not subject.startswith(('mailto:', 'https://')):
            raise ValueError('Der VAPID-Absender muss mit mailto: oder https:// beginnen.')
        self.subject = subject
        if path.exists():
            self.key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        else:
            self.key = ec.generate_private_key(ec.SECP256R1())
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
            os.replace(tmp, path)
        self.public_key = b64u(_public_bytes(self.key))

    def header(self, endpoint, now=None):
        parts = urlsplit(endpoint)
        claims = {'aud': f'{parts.scheme}://{parts.netloc}', 'exp': int((now or time.time()) + 12 * 3600), 'sub': self.subject}
        signing_input = b64u(json.dumps({'typ': 'JWT', 'alg': 'ES256'}, separators=(',', ':')).encode()) + '.' + \
            b64u(json.dumps(claims, separators=(',', ':')).encode())
        r, s = decode_dss_signature(self.key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
        token = signing_input + '.' + b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
        return f'vapid t={token}, k={self.public_key}'


def send(vapid, subscription, payload, ttl=6 * 3600, urgency='high', timeout=15):
    """Send one message. Returns 'sent', 'gone' (drop the subscription) or 'failed'."""
    endpoint = subscription.get('endpoint', '')
    if not allowed_endpoint(endpoint):
        return 'gone'
    keys = subscription.get('keys') or {}
    body = encrypt(json.dumps(payload, ensure_ascii=False).encode(), keys.get('p256dh', ''), keys.get('auth', ''))
    request = urllib.request.Request(endpoint, data=body, method='POST', headers={
        'Authorization': vapid.header(endpoint), 'Content-Encoding': 'aes128gcm',
        'Content-Type': 'application/octet-stream', 'TTL': str(ttl), 'Urgency': urgency})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 'sent' if 200 <= response.status < 300 else 'failed'
    except urllib.error.HTTPError as exc:
        return 'gone' if exc.code in (404, 410) else 'failed'
    except (urllib.error.URLError, OSError, TimeoutError):
        return 'failed'
