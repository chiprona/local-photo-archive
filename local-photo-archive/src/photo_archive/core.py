"""Filesystem reconciliation and SQLite history (standard library only)."""
import csv
import hashlib
import os
import re
import sqlite3
import stat
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
DIGEST = re.compile(r"[0-9a-f]{64}")
CHUNK = 1024 * 1024


def month_date(value):
    if not MONTH.fullmatch(value):
        raise ValueError("Month must be YYYY-MM.")
    return date.fromisoformat(value + "-01")


def closed_months(start, today=None):
    today = today or date.today()
    current = month_date(start)
    while current < today.replace(day=1):
        yield current.strftime("%Y-%m")
        current = date(current.year + (current.month == 12),
                       current.month % 12 + 1, 1)


def relative_path(value):
    path = Path(value)
    if path.is_absolute() or not path.parts or any(
        p == ".." or p.startswith(".") for p in path.parts
    ):
        raise ValueError("Unsafe relative path: " + str(value))
    return path


def safe_path(root, relative):
    path = root / relative_path(relative)
    if path.resolve() != path:
        raise RuntimeError("Path traverses a symbolic link: " + str(path))
    return path


def files(root):
    """Enumerate regular files, ignoring hidden OSXPhotos metadata."""
    def fail(error):
        raise error
    for current, dirs, names in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(current)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")
                         and not (parent / d).is_symlink())
        for name in sorted(names):
            p = parent / name
            if not name.startswith(".") and stat.S_ISREG(p.lstat().st_mode):
                yield p


def fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns)


def sha256(path):
    """Reject symlinks, non-regular files and changes during the read."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        before = os.fstat(f.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise RuntimeError("Not a regular file: " + str(path))
        h = hashlib.sha256()
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
        if fingerprint(before) != fingerprint(os.fstat(f.fileno())):
            raise RuntimeError("File changed during hashing: " + str(path))
        return h.hexdigest()


class Archive:
    """Archive root anchored to a mounted device; no deletion or replacement."""
    def __init__(self, root, device):
        self.root = root
        self.device = device
        self.check()

    def check(self):
        if (self.root.resolve() != self.root or not self.root.is_dir()
                or self.root.stat().st_dev != self.device):
            raise RuntimeError("Archive unavailable or device changed.")

    def folder(self, relative):
        self.check()
        p = self.root
        for part in relative_path(relative).parts:
            p = safe_path(self.root, (p / part).relative_to(self.root))
            try:
                p.mkdir()
            except FileExistsError:
                pass
            if not p.is_dir() or p.stat().st_dev != self.device:
                raise RuntimeError("Unsafe archive directory: " + str(p))
        return p

    def index(self):
        self.check()
        result = defaultdict(list)
        for p in files(self.root):
            info = p.stat()
            if info.st_dev != self.device:
                raise RuntimeError("Unexpected device inside archive.")
            result[info.st_size].append(p.relative_to(self.root).as_posix())
        self.check()
        return result

    def existing(self, relative, digest):
        self.check()
        p = safe_path(self.root, relative)
        try:
            info = p.lstat()
        except FileNotFoundError:
            return False
        return (stat.S_ISREG(info.st_mode) and info.st_dev == self.device
                and sha256(p) == digest)

    def copy(self, source, relative, digest):
        """Exclusive creation, flush and read-back; failed new files are retained."""
        self.check()
        relative = relative_path(relative)
        parent = self.folder(relative.parent)
        destination = safe_path(self.root, relative)
        dfd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(dfd).st_dev != self.device:
                raise RuntimeError("Destination device changed.")
            with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
                before = os.fstat(src.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise RuntimeError("Source is not a regular file.")
                fd = os.open(relative.name, os.O_WRONLY | os.O_CREAT |
                             os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd)
                with os.fdopen(fd, "wb") as out:
                    h = hashlib.sha256()
                    for block in iter(lambda: src.read(CHUNK), b""):
                        out.write(block)
                        h.update(block)
                    out.flush()
                    os.fsync(out.fileno())
                if (h.hexdigest() != digest or fingerprint(before) !=
                        fingerprint(os.fstat(src.fileno()))):
                    raise RuntimeError("Source changed during copy; review new file.")
            if not self.existing(relative, digest):
                raise RuntimeError("Destination verification failed: " + str(destination))
        finally:
            os.close(dfd)
        return destination


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE content (
    sha256 TEXT PRIMARY KEY, size_bytes INTEGER NOT NULL,
    excluded INTEGER NOT NULL DEFAULT 0 CHECK(excluded IN (0,1))
);
CREATE TABLE locations (
    sha256 TEXT NOT NULL REFERENCES content(sha256),
    path TEXT NOT NULL,
    PRIMARY KEY (sha256, path)
);
CREATE TABLE completed_months (month TEXT PRIMARY KEY, completed_at TEXT NOT NULL);
CREATE TABLE decisions (
    batch TEXT NOT NULL, month TEXT NOT NULL, source TEXT NOT NULL,
    sha256 TEXT NOT NULL, action TEXT NOT NULL, destination TEXT NOT NULL,
    PRIMARY KEY(batch, source)
);
"""


def initialise(path, identity):
    # The user must explicitly initialise; never silently replace a lost ledger.
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.executemany("INSERT INTO meta VALUES (?,?)",
                       {"schema": "portable-1", **identity}.items())


def connect(path, identity):
    if not path.is_file() or path.is_symlink():
        raise RuntimeError("Ledger missing. Restore it from a verified snapshot; do not reinitialise.")
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Ledger integrity check failed.")
        if dict(db.execute("SELECT key,value FROM meta")) != {
            "schema": "portable-1", **identity
        }:
            raise RuntimeError("Ledger identity or schema mismatch.")
        return db
    except Exception:
        db.close()
        raise


def snapshot(db, metadata, device):
    """Create and verify a new SQLite snapshot; never overwrite another snapshot."""
    if metadata.resolve() != metadata or metadata.stat().st_dev != device:
        raise RuntimeError("Invalid metadata directory.")
    path = metadata / ("history-" + uuid.uuid4().hex + ".sqlite3")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    target = sqlite3.connect(path)
    try:
        db.backup(target)
        if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("Snapshot integrity check failed.")
    finally:
        target.close()
    with path.open("rb") as f:
        os.fsync(f.fileno())
    # Read the completed database again and compare all stored rows with source.
    with sqlite3.connect(path) as verified:
        for table in ("meta", "content", "locations", "completed_months", "decisions"):
            # Only fixed, program-defined table names.
            src = sorted(db.execute("SELECT * FROM " + table))
            dst = sorted(verified.execute("SELECT * FROM " + table))
            if src != dst:
                raise RuntimeError("Snapshot contents differ from local ledger.")
    return path, sha256(path)


def prepare(stage, month):
    """Validate capture-month structure and compute file identities before copying."""
    month_date(month)
    expected = Path(month[:4]) / month
    records = []
    for path in files(stage):
        rel = path.relative_to(stage)
        if rel.parent != expected or not path.name.startswith(month + "-"):
            raise RuntimeError("Unexpected staged file: " + str(rel))
        if path.stat().st_size == 0:
            raise RuntimeError("Empty staged file: " + str(rel))
        records.append((path, rel.as_posix(), path.stat().st_size, sha256(path)))
    return records


def plan(db, archive, records):
    """Read-only classification; hashes existing candidates only when sizes match."""
    index = archive.index()
    known = dict(db.execute("SELECT sha256, excluded FROM content"))
    locations = defaultdict(list)
    for digest, path in db.execute("SELECT sha256,path FROM locations"):
        locations[digest].append(path)
    seen = {}
    reserved = set()
    hash_cache = {}
    rows = []
    for source, relative, size, digest in records:
        if digest in seen:
            first = seen[digest]
            action = ("DUPLICATE_STAGED" if first["action"] not in
                      ("EXCLUDED", "PREVIOUSLY_ARCHIVED_MISSING") else first["action"])
            destination = first["destination"]
        elif known.get(digest) == 1:
            action, destination = "EXCLUDED", ""
        elif digest in known:
            destination = next((p for p in locations[digest]
                                if archive.existing(p, digest)), "")
            action = "ALREADY_ARCHIVED" if destination else "PREVIOUSLY_ARCHIVED_MISSING"
        else:
            destination = ""
            for candidate in index.get(size, []):
                if candidate not in hash_cache:
                    p = safe_path(archive.root, candidate)
                    hash_cache[candidate] = sha256(p)
                if hash_cache[candidate] == digest:
                    destination = candidate
                    break
            if destination:
                action = "MATCHED_HISTORICAL"
            else:
                p = Path(relative)
                candidate = p
                n = 0
                while (safe_path(archive.root, candidate).exists()
                       or candidate.as_posix().casefold() in reserved):
                    n += 1
                    candidate = p.with_name(f"{p.stem} ({n}){p.suffix}")
                destination = candidate.as_posix()
                reserved.add(destination.casefold())
                action = "COPY_COLLISION" if n else "COPY_NEW"
        row = dict(source=relative, sha256=digest, size_bytes=size,
                   action=action, destination=destination)
        seen.setdefault(digest, row)
        rows.append(row)
    archive.check()
    return rows


def report(path, rows):
    with path.open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["source", "sha256", "size_bytes",
                                               "action", "destination"])
        writer.writeheader()
        writer.writerows(rows)


def apply(db, archive, stage, month, batch, rows):
    """Apply a plan and persist each verified decision; close only after all pass."""
    if month not in list(closed_months(month)):
        raise RuntimeError("The current or future month cannot be closed.")
    for row in rows:
        digest, action, dest = row["sha256"], row["action"], row["destination"]
        source = safe_path(stage, row["source"])
        if source.stat().st_size != row["size_bytes"] or sha256(source) != digest:
            raise RuntimeError("Staged content changed after planning.")
        if action in ("COPY_NEW", "COPY_COLLISION"):
            archive.copy(source, dest, digest)
        if dest and not archive.existing(dest, digest):
            raise RuntimeError("Archive destination no longer verifies.")
        with db:
            if dest:
                db.execute("INSERT OR IGNORE INTO content(sha256,size_bytes) VALUES (?,?)",
                           (digest, row["size_bytes"]))
                db.execute("INSERT OR IGNORE INTO locations VALUES (?,?)", (digest, dest))
            db.execute("INSERT INTO decisions VALUES (?,?,?,?,?,?)",
                       (batch, month, row["source"], digest, action, dest))
    archive.check()
    with db:
        db.execute("INSERT INTO completed_months VALUES (?,?)",
                   (month, datetime.now().astimezone().isoformat()))
    return Counter(row["action"] for row in rows)


def exclude(db, digest):
    if not DIGEST.fullmatch(digest):
        raise ValueError("Expected a lowercase SHA-256 checksum.")
    with db:
        result = db.execute("UPDATE content SET excluded=1 WHERE sha256=?", (digest,))
        if result.rowcount != 1:
            raise RuntimeError("Checksum must already exist in history.")
