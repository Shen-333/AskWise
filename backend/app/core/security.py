"""密码和登录令牌。"""

import hashlib
import hmac
import secrets

ROUNDS = 600_000


def _derive(password: str, salt: bytes, rounds: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_bytes(16)
    return "$".join(
        (
            "pbkdf2_sha256",
            str(ROUNDS),
            salt.hex(),
            _derive(password, salt, ROUNDS).hex(),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, count, salt_hex, digest_hex = encoded.split("$")
        rounds = int(count)
        salt = bytes.fromhex(salt_hex)
        digest = bytes.fromhex(digest_hex)
        if (
            algorithm != "pbkdf2_sha256"
            or not 100_000 <= rounds <= 2_000_000
            or len(salt) != 16
            or len(digest) != 32
        ):
            return False
        return hmac.compare_digest(_derive(password, salt, rounds), digest)
    except ValueError:
        return False


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
