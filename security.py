import base64
import getpass
import hashlib
import hmac
import json
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SECURITY_FILE = BASE_DIR / "security.json"
PBKDF2_ITERATIONS = 300_000


def _hash_keyword(keyword: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        keyword.encode("utf-8"),
        salt,
        PBKDF2_ITERATIONS,
    ).hex()


def setup_security() -> None:
    print("\nJ.A.R.V.I.S. Security Setup")
    print("Create the authorization keyword used for protected PC actions.")
    first = getpass.getpass("Enter security keyword: ")
    second = getpass.getpass("Confirm security keyword: ")

    if not first:
        raise ValueError("Security keyword cannot be empty.")
    if first != second:
        raise ValueError("Security keywords do not match.")

    salt = secrets.token_bytes(32)
    data = {
        "algorithm": "PBKDF2-HMAC-SHA256",
        "iterations": PBKDF2_ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "hash": _hash_keyword(first, salt),
    }

    SECURITY_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Security configuration saved to: {SECURITY_FILE}")


def is_configured() -> bool:
    return SECURITY_FILE.exists()


def verify_keyword(keyword: str) -> bool:
    try:
        data = json.loads(SECURITY_FILE.read_text(encoding="utf-8"))
        salt = base64.b64decode(data["salt"])
        expected = data["hash"]
        actual = _hash_keyword(keyword, salt)
        return hmac.compare_digest(actual, expected)
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return False


def authorize() -> bool:
    if not is_configured():
        print("Security is not configured. Run: python security.py setup")
        return False

    keyword = getpass.getpass("Authorization keyword: ")
    return verify_keyword(keyword)


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 2 and sys.argv[1].lower() == "setup":
        try:
            setup_security()
        except ValueError as exc:
            print(f"Setup failed: {exc}")
    else:
        print("Usage: python security.py setup")
