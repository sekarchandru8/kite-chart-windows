"""Moving the login to another PC: login-transfer.json, an encrypted copy of
the API key, API secret, User ID and password that travels with the data folder.

The secrets themselves live in this PC's keyring, which a copied folder leaves
behind. The user picks a passphrase in the API keys box; the file is encrypted
with a key made from it (scrypt, then AES-256-GCM). On a new PC the app asks
for the passphrase and puts everything back. The passphrase is never stored:
its derived key is kept with the other login secrets, so that a password or
API key changed later also reaches the file. The access token isn't copied."""

from __future__ import annotations

import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import store
from .kite_client import KiteError

FIELDS = ("api_key", "api_secret", "user_id", "password")
MIN_PASSPHRASE = 8
SCRYPT_N = 2 ** 17        # about 128 MB and a fraction of a second per guess
AAD = b"kitechart-login-transfer-1"


def _path() -> str:
    return os.path.join(store.DATA_DIR, "login-transfer.json")


def _derive(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=8, p=1).derive(passphrase.encode())


def exists() -> bool:
    return os.path.isfile(_path())


def can_restore(kite: dict) -> bool:
    """A copied folder on a new PC: the file is here, the secrets aren't."""
    return exists() and not (kite["api_secret"] and kite["password"])


def new_key(passphrase: str) -> str:
    """The value kept as the `transfer_key` secret: salt + derived key."""
    salt = os.urandom(16)
    return base64.b64encode(salt + _derive(passphrase, salt)).decode()


def save(kite: dict) -> None:
    """(Re)write the encrypted copy with the key in kite["transfer_key"]."""
    raw = base64.b64decode(kite["transfer_key"])
    salt, key = raw[:16], raw[16:]
    nonce = os.urandom(12)
    plain = json.dumps({f: kite.get(f) or "" for f in FIELDS}).encode()
    doc = {name: base64.b64encode(v).decode() for name, v in
           (("salt", salt), ("nonce", nonce), ("data", AESGCM(key).encrypt(nonce, plain, AAD)))}
    store.write_private(_path(), json.dumps(doc).encode())


def restore(passphrase: str) -> None:
    """Decrypt the copy and save its login on this PC."""
    try:
        with open(_path(), "rb") as f:
            doc = json.load(f)
        salt, nonce, data = (base64.b64decode(doc[k]) for k in ("salt", "nonce", "data"))
    except (OSError, ValueError, KeyError, TypeError):
        raise KiteError("The saved login copy (login-transfer.json) is missing or damaged. "
                        "Enter the details in the API keys box instead.")
    key = _derive(passphrase, salt)
    try:
        login = json.loads(AESGCM(key).decrypt(nonce, data, AAD))
    except (InvalidTag, ValueError):
        raise KiteError("Wrong passphrase.")

    def _mut(c):
        c["kite"].update({f: login.get(f) or "" for f in FIELDS})
        c["kite"]["transfer_key"] = base64.b64encode(salt + key).decode()
        c["kite"]["access_token"] = ""
        c["kite"]["access_token_time"] = 0
    store.update(_mut)
