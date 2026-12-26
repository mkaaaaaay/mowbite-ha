"""The encrypted door of MowBite OS: MQTT and the cameras over TLS. Its certificate is self-signed, what counts is the
key behind it, by its hash (pin). The mower vouches for the pin with the key Home Assistant logs in with."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
import ssl
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from cryptography import x509
from cryptography.hazmat.primitives import serialization

PATH = "/mqtt"
PREFIX = "mowbite-auth-1 "
# an account MowBite OS made, only its keys are random and known to the mower
ACCOUNT = re.compile(r"(?:ha|d)-[a-z0-9]{10}")
_PIN = re.compile(r"[A-Za-z0-9_-]{43}")
_MOWER_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SALT_BYTES = 12


class WrongKey(ssl.SSLError):
    """Whoever answers there has another key than the mower."""


class NotTheMower(Exception):
    """Whoever answers doesn't know any of Home Assistant's keys, or what it says about its door was changed."""


@dataclass(frozen=True)
class Door:
    """Where it is and the hash of its public key."""

    port: int
    pin: str

    @classmethod
    def read(cls, data: Any) -> Door | None:
        """From {"port", "pin"}, None when that's no door."""
        if not isinstance(data, Mapping):
            return None
        port, pin = data.get("port"), data.get("pin")
        if type(port) is not int or not 0 < port < 65536 or not isinstance(pin, str) or not _PIN.fullmatch(pin):
            return None
        return cls(port, pin)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def pin_of(certificate: bytes | None) -> str | None:
    """The pin of a certificate (DER), None for one that can't be read."""
    try:
        key = x509.load_der_x509_certificate(certificate or b"").public_key()
        spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    except Exception:  # noqa: BLE001 - whatever is wrong with it, it isn't the mower's
        return None
    return b64(hashlib.sha256(spki).digest())


class PinnedContext(ssl.SSLContext):
    """Ends the handshake unless the key is the one of pin, so nothing is sent to anyone else."""

    pin: str
    # aiomqtt passes on only the text of what went wrong
    wrong_key = False

    def check(self, connection: ssl.SSLSocket | ssl.SSLObject) -> None:
        found = pin_of(connection.getpeercert(binary_form=True))
        if found is None or not hmac.compare_digest(found, self.pin):
            self.wrong_key = True
            raise WrongKey("the key isn't the mower's")


class _Socket(ssl.SSLSocket):
    def do_handshake(self, block: bool = False) -> None:
        super().do_handshake(block)
        cast(PinnedContext, self.context).check(self)


class _Object(ssl.SSLObject):
    def do_handshake(self) -> None:
        super().do_handshake()
        cast(PinnedContext, self.context).check(self)


def pinned(pin: str) -> PinnedContext:
    """For one connection to the door with that pin."""
    context = PinnedContext(ssl.PROTOCOL_TLS_CLIENT)
    context.sslsocket_class = _Socket
    context.sslobject_class = _Object
    context.pin = pin
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # the certificate is self-signed, check() goes by its key instead
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def new_key() -> str:
    return secrets.token_urlsafe(32)


def new_nonce() -> str:
    return b64(os.urandom(32))


def _digest(key: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha512", key.encode(), salt, 1)


def key_hash(key: str) -> str:
    """The line the mower's broker keeps of a key."""
    salt = os.urandom(_SALT_BYTES)
    return f"$7$1${base64.b64encode(salt).decode()}${base64.b64encode(_digest(key, salt)).decode()}"


def is_mower_id(value: Any) -> bool:
    return isinstance(value, str) and _MOWER_ID.fullmatch(value) is not None


def vouched(answer: Any, keys: Iterable[str], mower_id: str, user: str, nonce: str) -> Door | None:
    """The door the mower vouches for in its answer to auth.mower_proof, None when it says it has none or is from
    before the door. Raises NotTheMower unless it knows one of keys."""
    if not isinstance(answer, Mapping):
        raise NotTheMower
    proof, salt, tls, tls_proof = (answer.get(key) for key in ("proof", "salt", "tls", "tls_proof"))
    if answer.get("rounds") != 1 or not isinstance(proof, str) or not isinstance(salt, str):
        raise NotTheMower
    try:
        salted = base64.b64decode(salt + "=" * (-len(salt) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as err:
        raise NotTheMower from err
    digest = next(
        (d for d in (_digest(key, salted) for key in keys) if _fits(proof, d, f"mower {mower_id} {user} {nonce}")), None
    )
    if digest is None:
        raise NotTheMower
    door = Door.read(tls)
    if tls is None and tls_proof is None:
        return None
    where = f"{door.port} {door.pin}" if door else "0 -"
    if (tls is not None and door is None) or not _fits(tls_proof, digest, f"mower-tls {mower_id} {user} {nonce} {where}"):
        raise NotTheMower
    return door


def _fits(proof: Any, digest: bytes, text: str) -> bool:
    made = b64(hmac.new(digest, (PREFIX + text).encode(), hashlib.sha256).digest())
    return isinstance(proof, str) and hmac.compare_digest(proof.encode(), made.encode())
