# Local Photo Archive
![Python Tests](https://github.com/chiprona/local-photo-archive/actions/workflows/tests.yml/badge.svg)

**Privacy-conscious photo archiving with Python, SQLite and SHA-256 integrity verification.**

A user-initiated monthly workflow for maintaining an independent, chronological photo archive from Apple Photos on macOS. It retains original file formats, recognises identical content regardless of filename, and remembers archived or deliberately excluded content.

> **Status: v0.1.0 — portable prototype.** The original personal implementation successfully migrated 6,001 files and passed a subsequent real-data monthly preview. This repository contains a separate, configuration-based implementation of the same approach. Its 17 synthetic tests pass; the portable application's live macOS/OSXPhotos integration and full monthly lifecycle still need validation. Do not replace an existing working archive system or history database with this prototype.

## Case study

The project originated in a real photography archive of more than 58,000 files.

| Initial migration | Result |
|---|---:|
| Existing archive files indexed | 58,098 |
| Exported files assessed | 6,030 |
| New copies checksum-verified | 6,001 |
| Exact duplicate source files skipped | 29 |
| New archive data | 22.38 GB |
| Intentional removals recorded | 11 |

These are results from the original personal implementation, not performance benchmarks for this portable version.

See the [original project report](docs/case-study.md) for the architecture, validation, operational routine and design decisions.

## How it works

```mermaid
flowchart TD
    A[Apple Photos] --> B[OSXPhotos monthly export]
    B --> C[Local staging and SHA-256 plan]
    D[Existing archive] --> C
    E[SQLite history] --> C
    C --> F{Decision}
    F -->|New or collision| G[Exclusive copy and verify]
    F -->|Duplicate| H[Record or skip]
    F -->|Excluded or missing from history| I[Skip and report]
    G --> J[Update ledger]
    H --> J
    I --> J
    J --> K[Verified external database snapshot]
```

- **Chronological organisation:** `YYYY/YYYY-MM/YYYY-MM-DD HH-MM-SS.ext`.
- **Original formats:** media is exported through OSXPhotos without an explicit format conversion.
- **Exact deduplication:** size-based candidate lookup followed by SHA-256 equality, not visual similarity detection.
- **Non-destructive copying:** new files use exclusive creation; the application does not overwrite or delete existing media.
- **Curated archives:** a known hash missing from its recorded location is reported, not automatically restored. Explicitly excluded hashes are skipped.
- **Closed-month catch-up:** pending months are processed in sequence, excluding the current calendar month.
- **Verified history:** a persistent SQLite ledger and separately named external snapshots support recovery.
- **Manual initiation:** users connect their designated drive and run the tool. There is no background job or notification service in this portable prototype.

## Source layout

```text
src/photo_archive/
    __init__.py
    __main__.py       # CLI, configuration, drive checks and OSXPhotos export
    core.py           # File reconciliation, verified copies and SQLite
tests/test_archive.py # Synthetic tests
examples/config.example.json
docs/case-study.md
pyproject.toml
requirements.txt
.gitignore
```

## Getting started — isolated evaluation only

**Do not use the same archive folder, workspace or ledger as an existing installation.** Begin with a separate non-critical test volume or test archive folder and a small set of non-sensitive media. This portable schema does not import the original personal implementation's ledger, closed months or exclusions.

Requirements:

- macOS with Apple Photos and local originals available (not just iCloud thumbnails).
- Python 3.9 or later.
- OSXPhotos executable accessible via PATH (or a full executable path in configuration). The original implementation used version 0.78.3; that version is the initial integration target.
- Permission for the logged-in user to access the Photos library and test drive. Do not bypass macOS privacy controls or grant background processes unnecessary access.
- A mounted external volume with a pre-existing, dedicated test archive folder.

The core Python application has no third-party package dependencies. Install the external CLI separately if needed, using an existing isolated tool manager such as `uv`:

```sh
uv tool install osxphotos==0.78.3
osxphotos --version
```

From the repository root:

```sh
cp examples/config.example.json config.json
```

Edit your own ignored `config.json`: enter the path of a separate local workspace, your test archive drive and folder, your Photos library path, the first month you intend to archive, and the volume UUID. The example uses an invalid placeholder UUID deliberately; it will refuse to run until configured. On macOS, inspect the test drive's identity locally:

```sh
diskutil info "/Volumes/EXAMPLE_PHOTO_DRIVE"
```

Use the **Volume UUID**, not the disk/partition UUID. Keep it private. Do not edit the checked-in example with personal settings.

Run the suite before trying the CLI:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Initialise a **new portable test ledger**, then check the selected month without copying:

```sh
PYTHONPATH=src python3 -m photo_archive --config config.json init
PYTHONPATH=src python3 -m photo_archive --config config.json preview --month 2026-01
PYTHONPATH=src python3 -m photo_archive --config config.json status
```

Inspect the generated `plan.csv` in the configured workspace. When satisfied with your isolated test and the set of pending months, run:

```sh
PYTHONPATH=src python3 -m photo_archive --config config.json run
```

The `run` command processes **all** outstanding completed months from `start_month`, not only the previewed month. It does not import or alter personal implementation scripts. It creates a new, distinct history and saves unique snapshots in `PhotoArchive_Portable_Metadata` on the test drive. The commands require sufficient free staging and archive space.

A known SHA-256 hash may be explicitly excluded without deleting any media:

```sh
PYTHONPATH=src python3 -m photo_archive --config config.json exclude SHA256_FROM_PLAN
```

Replace the placeholder with a real lowercase hexadecimal checksum from a reviewed local plan; never publish personal checksums.

### Staging and recovery

Every preview and run exports to a fresh local batch directory. Preview does not change archive media, history or completion records. The portable implementation intentionally **retains staging**, even after success. This is a conservative departure from the personal version's automatic move-to-Trash behaviour. After reviewing a successful batch's `VERIFIED.txt`, `plan.csv` and external database snapshot, manually move only that batch's `export/` folder to Trash when appropriate. Keep reports and the database. Preview staging can be removed manually after inspection; it is not evidence of a completed backup.

If a run fails, keep staging and review its plan and archive. Previously verified copies are recorded individually. A later run recognises them and does not overwrite existing files. A write failure can leave a newly created partial file; the tool deliberately does not delete it. Review partial files manually before retrying. If a snapshot fails after a month closes locally, a later run can generate a new snapshot; the prior staging remains for review. If the local ledger is missing, restore a verified compatible snapshot rather than initialising a new history.

Restore media from backups manually. This archive is not a two-way synchronisation system.

## Verification and coverage

The independently runnable test suite creates artificial byte strings only. It passed 17 tests with Python 3.12.16 on Linux, covering calendar boundaries, exact duplicate detection, same-size nonduplicates, same-name collisions, verified exclusive copies, staged duplicates, known missing and excluded files, changed-source refusal, interrupted-run resume, SQLite snapshot verification, path safety, ledger identity, wrong-device refusal and export-summary parsing. The CLI help command also ran successfully.

Not validated by these tests: actual Apple Photos export on macOS, permissions, real-volume UUID discovery, storage disconnects during writes, OS/filesystem durability under power failure, sustained large-video performance or complete disaster recovery. The original implementation's real-data results do not establish that the portable code is ready for production.

## Design limits

- Byte-level deduplication does not recognise visually similar images. Edited versions and different-format encodings may be separate files.
- Late imports and changes to previously completed capture months need a separate reconciliation.
- Historical files not encountered through reconciliation lack ledger coverage. Missing hashes are checked when encountered in staged content; this prototype does not independently audit every historical location.
- The prototype retains one fresh export per attempt until manually removed, and indexes the archive for every processed month. This trades disk space and scanning time for simple recoverability.
- A database snapshot stored on the same external drive does not protect against loss of that drive. Maintain a separate media backup.
- The independently developed portable schema is incompatible with the private personal ledger. No migration utility is included.
- Concurrent external changes to the archive during a run are unsupported. Avoid editing the archive or disconnecting the drive until the workflow ends.

## Privacy and publication

The repository includes only source code, generic configuration, synthetic tests and the anonymised case study. Keep your actual configuration, volume UUIDs, database, exports, photographs, checksums and operational logs offline. Review files and Git history before making the repository public; the ignore rules are a safeguard, not a substitute for review.

External dependency: [OSXPhotos](https://github.com/RhetTbull/osxphotos).

Publication is for project review. A licence has not yet been selected for this repository.
