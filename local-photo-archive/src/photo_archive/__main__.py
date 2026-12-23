"""User-initiated macOS workflow. Run python -m photo_archive --help."""
import argparse
import contextlib
import fcntl
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid
from collections import Counter
from datetime import date
from pathlib import Path

from . import core

ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
SUMMARY = re.compile(r"Processed:\s*([\d,]+)\s+photos\s*,\s*exported:\s*([\d,]+)\s*,\s*updated:\s*([\d,]+)\s*,.*?missing:\s*([\d,]+)\s*,\s*error:\s*([\d,]+)", re.S | re.I)


def absolute_path(value):
    p = Path(value).expanduser()
    if not p.is_absolute() or p.resolve() != p:
        raise ValueError("Use an absolute, non-symlink path: " + str(p))
    return p


def within(path, root):
    return path == root or root in path.parents


class Config:
    def __init__(self, path):
        settings = json.loads(path.read_text(encoding="utf-8"))
        self.mount = absolute_path(settings["archive_mount"])
        self.workspace = absolute_path(settings["workspace"])
        self.library = absolute_path(settings["photos_library"])
        self.folder = settings["archive_folder"]
        self.volume_uuid = str(uuid.UUID(settings["archive_volume_uuid"])).upper()
        self.start = settings["start_month"]
        core.month_date(self.start)
        self.tool = settings.get("osxphotos", "osxphotos")
        folder = core.relative_path(self.folder)
        if len(folder.parts) != 1 or self.folder == "PhotoArchive_Portable_Metadata":
            raise ValueError("archive_folder must be one normal folder name.")
        if self.mount.parent != Path("/Volumes"):
            raise ValueError("archive_mount must be a named volume under /Volumes.")
        if any(within(a, b) or within(b, a) for a, b in (
            (self.workspace, self.mount), (self.workspace, self.library),
            (self.library, self.mount)
        )):
            raise ValueError("Workspace, Photos library and archive must be separate.")
        self.archive = self.mount / self.folder
        self.metadata = self.mount / "PhotoArchive_Portable_Metadata"
        self.db = self.workspace / "history.sqlite3"
        self.identity = {"volume_uuid": self.volume_uuid, "folder": self.folder,
                         "start_month": self.start}

    def mounted(self):
        if sys.platform != "darwin":
            raise RuntimeError("The live Photos workflow requires macOS.")
        if not self.mount.is_dir() or not os.path.ismount(self.mount):
            raise RuntimeError("Connect the designated external archive drive.")
        info = plistlib.loads(subprocess.check_output(
            ["/usr/sbin/diskutil", "info", "-plist", str(self.mount)]))
        if (str(info.get("VolumeUUID", "")).upper() != self.volume_uuid
                or info.get("MountPoint") != str(self.mount)):
            raise RuntimeError("Mounted volume identity does not match configuration.")
        device = self.mount.stat().st_dev
        return core.Archive(self.archive, device)

    def metadata_dir(self, archive):
        archive.check()
        if self.mount.stat().st_dev != archive.device:
            raise RuntimeError("Volume device changed.")
        if self.metadata.resolve() != self.metadata:
            raise RuntimeError("Metadata directory is a symbolic link.")
        self.metadata.mkdir(exist_ok=True)
        if self.metadata.stat().st_dev != archive.device:
            raise RuntimeError("Metadata directory device changed.")
        return self.metadata


@contextlib.contextmanager
def locked(workspace):
    if workspace.resolve() != workspace:
        raise RuntimeError("Unsafe workspace path.")
    workspace.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(workspace / ".backup.lock",
                          os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another archive operation is active.")
        yield


def tool_output(command):
    env = dict(os.environ, NO_COLOR="1", TERM="dumb", COLUMNS="240")
    result = subprocess.run(list(map(str, command)), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace", env=env)
    output = ANSI.sub("", result.stdout)
    print(output, end="")
    if result.returncode:
        raise RuntimeError("OSXPhotos failed; staging retained.")
    return output


def parse_count(output):
    counts = re.findall(r"^\s*([\d,]+)\s*$", output, re.M)
    if not counts:
        raise RuntimeError("Could not verify month query count.")
    return int(counts[-1].replace(",", ""))


def validate_export(output, count, report):
    match = SUMMARY.search(output)
    if not match or not report.is_file():
        raise RuntimeError("Could not validate export summary and report.")
    processed, exported, updated, missing, errors = [
        int(x.replace(",", "")) for x in match.groups()]
    if processed != count or missing or errors:
        raise RuntimeError("Incomplete export; stage retained. Download originals and retry.")


def export_month(config, month, batchdir):
    if not config.library.is_dir():
        raise RuntimeError("Photos library not found.")
    tool = shutil.which(os.path.expanduser(config.tool))
    if not tool:
        raise RuntimeError("OSXPhotos is not installed or not on PATH.")
    selector = ["--regex", f"^{month}$", "{created.year}-{created.mm}"]
    count = parse_count(tool_output([tool, "query", "--library", config.library,
                                    *selector, "--count"]))
    stage = batchdir / "export"
    stage.mkdir()
    if count == 0:
        return stage, 0
    report = batchdir / "osxphotos-report.csv"
    output = tool_output([tool, "export", stage, "--library", config.library, *selector,
                          "--directory", "{created.year}/{created.year}-{created.mm}",
                          "--filename", "{created.year}-{created.mm}-{created.dd} {created.hour}-{created.min}-{created.sec}",
                          "--update", "--report", report, "--no-progress"])
    validate_export(output, count, report)
    return stage, count


def save_snapshot(config, db):
    archive = config.mounted()
    path, digest = core.snapshot(db, config.metadata_dir(archive), archive.device)
    print(f"Verified database snapshot: {path}\nSHA-256: {digest}")


def process(config, db, month, apply):
    archive = config.mounted()
    batch = uuid.uuid4().hex
    batchdir = core.safe_path(config.workspace, Path("batches") / (month + "-" + batch))
    batchdir.mkdir(parents=True, exist_ok=False)
    stage, count = export_month(config, month, batchdir)
    records = core.prepare(stage, month)
    if count and not records:
        raise RuntimeError("Photos reported assets, but no files were staged.")
    rows = core.plan(db, archive, records)
    core.report(batchdir / "plan.csv", rows)
    print(f"\n{month}: {count} assets, {len(rows)} files")
    for action, number in sorted(Counter(row["action"] for row in rows).items()):
        print(f"  {action}: {number}")
    print("Plan:", batchdir / "plan.csv")
    if not apply:
        print("PREVIEW: no archive or ledger changes. Staging retained.")
        return
    archive = config.mounted()
    core.apply(db, archive, stage, month, batch, rows)
    save_snapshot(config, db)
    (batchdir / "VERIFIED.txt").write_text(
        "Month recorded and database snapshot verified. Review plan before removing export/."
        "\n", encoding="utf-8")
    print("SUCCESS: verified batch. Local export retained for manual cleanup.")


def run(args):
    config = Config(args.config)
    archive = config.mounted()
    with locked(config.workspace):
        if args.command == "init":
            # Never begin another ledger if recoverable history already exists.
            if config.metadata.exists() and any(
                config.metadata.glob("history-*.sqlite3")
            ):
                raise RuntimeError("Existing portable snapshots found. Restore history instead.")
            core.initialise(config.db, config.identity)
            with contextlib.closing(core.connect(config.db, config.identity)) as db:
                save_snapshot(config, db)
            print("Initialised new portable ledger.")
            return
        with contextlib.closing(core.connect(config.db, config.identity)) as db:
            completed = {row[0] for row in db.execute("SELECT month FROM completed_months")}
            due = [m for m in core.closed_months(config.start) if m not in completed]
            if args.command == "status":
                print("Completed:", ", ".join(sorted(completed)) or "none")
                print("Due:", ", ".join(due) or "none")
            elif args.command == "preview":
                month = args.month or date.today().strftime("%Y-%m")
                core.month_date(month)
                process(config, db, month, False)
            elif args.command == "run":
                for month in due:
                    process(config, db, month, True)
                if not due:
                    print("No completed months due.")
                    # Also enables recovery after a prior snapshot failed.
                    save_snapshot(config, db)
            elif args.command == "exclude":
                core.exclude(db, args.sha256)
                save_snapshot(config, db)
                print("Content excluded; no media deleted.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.json"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Create a new, separate portable history")
    commands.add_parser("status", help="List completed and due months")
    preview = commands.add_parser("preview", help="Export and plan without copying")
    preview.add_argument("--month", help="YYYY-MM (default: current month)")
    commands.add_parser("run", help="Archive all outstanding closed months")
    exclusion = commands.add_parser("exclude", help="Record a known hash as excluded")
    exclusion.add_argument("sha256")
    args = parser.parse_args()
    try:
        run(args)
    except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error,
            subprocess.SubprocessError) as error:
        print(f"STOPPED: {error}\nReview staging and reports; no existing media "
              "has been deliberately deleted or replaced.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
