import hashlib
import hmac
import re
import secrets
import time

ROLES = ("admin", "doctor", "researcher")
LIFETIME = 8 * 60 * 60


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 0, created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE TABLE IF NOT EXISTS sessions (
        token TEXT PRIMARY KEY, username TEXT NOT NULL, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS login_attempts (
        key TEXT PRIMARY KEY, count INTEGER NOT NULL, until INTEGER NOT NULL);
    """)


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=64*1024**2)


def encode(password):
    salt = secrets.token_bytes(16)
    return salt.hex() + ":" + digest(password, salt).hex()


def validate(username, password):
    if not isinstance(username, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,39}", username):
        raise ValueError("Use a lowercase username of 3–40 letters, digits, dots, underscores or hyphens.")
    if not isinstance(password, str) or not 12 <= len(password) <= 128:
        raise ValueError("Use a password of 12–128 characters.")


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(db, username):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?)", (token_hash(token), username, now+LIFETIME))
    return token


def identity(db, token):
    return db.execute("""
        SELECT u.username, u.role FROM sessions s JOIN users u ON u.username=s.username
        WHERE s.token=? AND s.expires>? AND u.active=1
        """, (token_hash(token), int(time.time()))).fetchone()


def check_password(stored, password):
    salt, expected = stored.split(":")
    return hmac.compare_digest(bytes.fromhex(expected), digest(password, bytes.fromhex(salt)))


def count_attempt(db, key, maximum):
    now = int(time.time())
    db.execute("DELETE FROM login_attempts WHERE until<=?", (now,))
    row = db.execute("SELECT count FROM login_attempts WHERE key=?", (key,)).fetchone()
    if row and row["count"] >= maximum:
        return False
    db.execute("""INSERT INTO login_attempts VALUES (?,1,?)
                  ON CONFLICT(key) DO UPDATE SET count=count+1""", (key, now+300))
    return True
