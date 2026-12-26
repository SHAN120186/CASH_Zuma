"""Retire legacy recoverable copies without loading ciphertext or requiring a key."""
from sqlalchemy import delete
from .db import UserCredential


def forget(s, user):
    if user.id is not None:
        s.execute(delete(UserCredential).where(UserCredential.user_id == user.id))


def retire_legacy_copies(s):
    """Explicit operator action only. Never run automatically at startup."""
    return s.execute(delete(UserCredential)).rowcount
