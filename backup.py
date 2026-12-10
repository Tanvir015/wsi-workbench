"""Encrypted backups of the workbench database (AES-256-GCM).

The key is a 32-byte random file kept OUTSIDE the data volume (in production: the
hospital KMS / HSM or a secrets manager mounts it read-only). Backups can then be
copied to a second site without exposing their content.

    python backup.py keygen  --key C:\\keys\\wsi-backup.key
    python backup.py backup  --key C:\\keys\\wsi-backup.key --out backups
    python backup.py restore --key C:\\keys\\wsi-backup.key backups\\workbench-20261210T101500Z.db.enc --to restored.sqlite3
"""
import argparse
import datetime as dt
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent
MAGIC = b"WSIBK1"


def keygen(path):
    path = Path(path)
    if path.exists():
        raise SystemExit(f"{path} already exists; refusing to overwrite a key.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AESGCM.generate_key(bit_length=256))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print(f"New 256-bit key written to {path}. Store it apart from the backups.")


def load_key(path):
    key = Path(path).read_bytes()
    if len(key) != 32:
        raise SystemExit("The key file must contain exactly 32 bytes.")
    return key


def backup(db, key_path, out):
    key = load_key(key_path)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp)/"snapshot.sqlite3"
        # Consistent online copy, safe while the server is running.
        with closing(sqlite3.connect(db)) as source, closing(sqlite3.connect(snapshot)) as target:
            source.backup(target)
        plain = snapshot.read_bytes()
    nonce = os.urandom(12)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"workbench-{stamp}.db.enc"
    sealed = AESGCM(key).encrypt(nonce, plain, MAGIC + name.encode())
    (out/name).write_bytes(MAGIC + nonce + sealed)
    print(f"Encrypted backup: {out/name} ({len(plain)/1024:.0f} KiB plaintext)")
    return out/name


def restore(blob, key_path, to):
    data = Path(blob).read_bytes()
    if not data.startswith(MAGIC):
        raise SystemExit("Not a workbench backup.")
    nonce, sealed = data[6:18], data[18:]
    plain = AESGCM(load_key(key_path)).decrypt(nonce, sealed, MAGIC + Path(blob).name.encode())
    Path(to).write_bytes(plain)
    with closing(sqlite3.connect(to)) as db:
        check = db.execute("PRAGMA integrity_check").fetchone()[0]
    print(f"Restored to {to} (integrity: {check})")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen"); k.add_argument("--key", required=True)
    b = sub.add_parser("backup"); b.add_argument("--key", required=True); b.add_argument("--out", default="backups")
    b.add_argument("--db", default=str(ROOT/"data"/"workbench.sqlite3"))
    r = sub.add_parser("restore"); r.add_argument("blob"); r.add_argument("--key", required=True); r.add_argument("--to", required=True)
    args = parser.parse_args()
    if args.command == "keygen":
        keygen(args.key)
    elif args.command == "backup":
        backup(args.db, args.key, args.out)
    else:
        restore(args.blob, args.key, args.to)


if __name__ == "__main__":
    main()
