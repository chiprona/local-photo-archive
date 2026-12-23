# Local Photo Archive Automation

A privacy-conscious, Python-based workflow for maintaining an independent, long-term photographic archive from Apple Photos on macOS.

The project combines incremental media processing, content-based deduplication, file-integrity verification, a persistent SQLite ledger and a manually initiated monthly backup routine. It was designed, implemented and tested against a real photography archive containing more than 58,000 existing files.

> **Project status:** Working personal implementation; initial reconciliation and archive migration completed. The monthly preview and intentional-exclusion logic passed real-data testing. The first complete scheduled-period monthly run is still to be validated. This case study is documentation-only; a portable, sanitised source-code release is a separate next step.

## 1. Problem and objectives

A historical photography collection organised into year/month folders needed to be updated from a newer Apple Photos library. Manual exports had become irregular, and the collection contained potentially duplicated photographs, videos, edited versions and Live Photo components.

The solution needed to:

- Preserve original media formats, quality and embedded metadata.
- Maintain chronological folders and deterministic capture-date filenames.
- Detect byte-identical files regardless of their existing names or locations.
- Avoid overwriting or deleting existing archive files.
- Verify every new copy by reading it back and comparing a SHA-256 checksum.
- Remember previously archived content, including deliberately excluded items.
- Process only completed calendar months and catch up when a backup is missed.
- Minimise local staging storage and avoid unnecessary background-process permissions.

## 2. Technology stack

| Component | Role |
|---|---|
| Python | Orchestration, validation, reconciliation and verified file copying |
| OSXPhotos | Access to the local Apple Photos library and original-media export |
| SQLite | Persistent archive history, file locations, exclusions, batches and completion records |
| SHA-256 | Exact-content deduplication and post-copy integrity verification |
| CSV and JSON | Reconciliation reports, copy logs and latest workflow status |
| macOS Terminal | User-initiated execution of the backup workflow |
| External storage | Independent archive and verified database snapshots |

The implementation uses Python's standard library for its own processing logic. OSXPhotos is an external dependency installed in an isolated Python environment.

## 3. System architecture

```mermaid
flowchart TD
    A["Apple Photos library"] --> B["OSXPhotos: export capture month"]
    B --> C["Temporary local staging"]
    C --> D["SHA-256 reconciliation"]
    E["SQLite archive history"] --> D
    F["Existing external archive"] --> D
    D --> G{"Content classification"}
    G -->|"New content"| H["Exclusive copy + read-back verification"]
    G -->|"Already archived / excluded"| I["Skip and record decision"]
    G -->|"Previously archived but missing"| J["Flag for review; do not restore"]
    H --> K["Update archive ledger"]
    I --> K
    J --> K
    K --> L["Verify SQLite snapshot on external drive"]
    L --> M["Move verified staging to Trash"]
    K --> N["Reports and status"]
```

All media processing is local. The workflow does not send photographs or archive metadata to an additional cloud service. The source Apple Photos library may itself be synchronised with iCloud.

## 4. File organisation

Media is organised by capture date, independent of the date on which a backup is run.

Example layout using illustrative filenames:

```text
Photos/
├── 2026/
│   ├── 2026-11/
│   │   └── 2026-11-18 14-32-05.HEIC
│   └── 2026-12/
│       ├── 2026-12-05 09-15-42.HEIC
│       ├── 2026-12-05 09-15-42.MOV
│       └── 2026-12-05 09-15-42 (1).HEIC
└── 2027/
    └── 2027-01/
```

The naming template is `YYYY-MM-DD HH-MM-SS.ext`. Different files with the same timestamp are retained, and filename collisions receive a numerical suffix. Live Photo video components and edited variants may therefore accompany the original still image. Files are not converted to JPEG merely for uniformity.

## 5. Reconciliation and integrity design

### Content-based comparison

The existing archive is indexed by file size. SHA-256 checksums are then used to confirm content identity for candidate matches. This avoids unnecessarily hashing every historical file while still detecting duplicates across different names and folders.

The following decisions are represented in the workflow:

| Decision | Treatment |
|---|---|
| New content | Copy, then verify the destination checksum |
| Identical existing content | Preserve the existing file; do not create another copy |
| Identical staged content | Keep one verified archive copy |
| Same filename, different content | Generate a unique destination name |
| Same capture time, different content | Preserve both files |
| Deliberately excluded content | Skip according to persistent history |
| Previously archived but missing content | Flag for review; do not automatically restore |
| Failed or incomplete copy | Stop and retain staging for investigation or retry |

Copying uses exclusive file creation rather than replacing an existing destination. Source checksums are checked against the reconciliation plan; copied bytes are read back and verified. Existing archive files are not automatically deleted, renamed or overwritten.

**Deduplication scope:** SHA-256 identifies byte-for-byte identical files. It does not identify visually similar photographs recompressed into different formats or edited versions that have different binary contents.

### Persistent history

The SQLite database separates content identity from physical archive location.

| Table | Responsibility |
|---|---|
| `archived_content` | Unique content hashes, sizes, capture time, verification and exclusion state |
| `archive_locations` | Known archive paths and verification evidence |
| `batches` | Completed processing and audit batches |
| `batch_files` | Source-to-archive mapping and decision for each batch file |
| `completed_months` | Calendar months already archived |
| `meta` | Schema version and archive policy |

The ledger makes the workflow suitable for a curated archive rather than a synchronised mirror. If an archived photograph is intentionally removed, its content identity remains recorded and it is not automatically reintroduced. An absent previously verified location can be reported without assuming the absence is accidental.

Database snapshots are stored separately from media on the external archive drive and checksum-verified.

## 6. Resilience and storage management

The workflow checks the identity of the external volume rather than relying solely on its display name. It uses a local process lock to prevent overlapping backup runs.

Monthly staging is retained if an export, verification or database snapshot fails. After a successful month is recorded and the database snapshot is verified, the corresponding staging folder is moved to the local Trash. This retains a reversible recovery opportunity; the user must empty the relevant Trash contents to reclaim physical disk space.

A reconciliation report is prepared before the initial migration. A small real-data copy test was performed before the full migration batch was applied.

## 7. Implementation components

The personal implementation contains the following components:

| Component | Responsibility |
|---|---|
| `photo_archive_reconcile.py` | Initial read-only reconciliation and audit report |
| `photo_archive_apply.py` | Verified application of a reconciliation plan, with resumable copy behaviour |
| `photo_archive_history.py` | Bootstrap the persistent ledger from verified copy and reconciliation evidence |
| `photo_archive_monthly.py` | Database-aware monthly export, classification, copy, verification and history update |
| One-click Terminal launcher | Initiate a monthly run as the logged-in user |
| Experimental scheduling component | Assess background execution and permission requirements; not enabled |

An earlier full-reconciliation orchestration script was superseded by the ledger-based monthly workflow.

### Operating routine

1. Receive a recurring monthly reminder.
2. Connect the designated external archive drive.
3. Launch the monthly workflow.
4. Review the result and any missing-file report.
5. Safely eject the drive and remove verified temporary staging from Trash when appropriate.

The monthly workflow processes pending, completed calendar months. An open current month is not closed prematurely. If one or more monthly runs are missed, the next run catches up on uncompleted months.

For reference, the personal installation exposes the following two modes:

```bash
python3 photo_archive_monthly.py --preview-current
python3 photo_archive_monthly.py --run --notify
```

The first is a preview without archive copying; the second runs the pending-month workflow. These commands illustrate the implemented interface, not installation instructions for a released package.

## 8. Validation results

The following anonymised results are from an actual personal-archive migration and a monthly preview, not synthetic benchmarks.

| Validation stage | Observed result |
|---|---:|
| Existing archive files indexed | 58,098 |
| Initial exported files assessed | 6,030 |
| New archive files copied and checksum-verified | 6,001 |
| Exact duplicate source files skipped | 29 |
| New archive data | 22.38 GB |
| Initial copy-test batch | 10/10 verified |
| Remaining copy batch | 5,991/5,991 verified |
| Remaining copy-plan files after migration | 0 |
| Unique content checksums recorded | 6,005 |
| Verified archive locations after intentional removals | 5,994 |
| Confirmed exclusions recorded | 11 |
| Historical monthly periods recorded as completed | 30 |

The most recent current-month preview selected 48 photo assets and exported 53 individual media files. It correctly classified 42 as already archived and 11 as deliberately excluded, with no new files, missing exports or export errors.

The history database and a separate external-drive snapshot were successfully created and verified. Temporary initial exports were moved to Trash only after verification.

Additional synthetic tests exercised exact duplicates, same-name collisions, missing-content handling, exclusion provenance, idempotent resume, exclusive destination creation, database integrity and snapshot verification. These were targeted implementation tests, not a published automated test suite.

## 9. Security and design trade-offs

A scheduled background execution test using macOS `launchd` was blocked by the operating system's privacy controls when accessing the external archive. Rather than grant a general-purpose background Python interpreter broad additional disk permissions, the final design uses a monthly reminder and a one-click Terminal launcher.

This is a deliberate balance between convenience, user control and least privilege. The local process still requires the macOS permissions necessary for permitted access to the Photos library and external drive.

The external archive is independent of the source library: a deletion in the source application is not automatically propagated to the archive, and a deletion in the archive is not automatically reversed.

## 10. Current limitations and further development

- **Monthly lifecycle:** the real-data monthly preview passed; the first complete, closed-month run is pending validation.
- **Capture-date scope:** late imports or revisions of content from a month already recorded as complete require a separate historical reconciliation.
- **Curated deletion policy:** the workflow does not automatically restore missing previously archived files. Such files need manual review or explicit restoration.
- **History coverage:** the initial ledger covers the reconciled files and subsequent monthly runs, not every pre-existing historical archive file.
- **Disaster recovery:** the external drive and its database snapshot are not a substitute for an independent second physical copy of the media archive.
- **Portability:** the original personal implementation uses a configured workspace, archive volume and Photos library path. Before public code release, these must be externalised into a generic configuration file.
- **Quality assurance:** a reusable test suite with generated sample files, broader failure-injection tests and documented macOS permission setup would improve maintainability.

## 11. Prospective public repository

A future public implementation should separate portable source code from local configuration and generated output.

```text
local-photo-archive/
├── README.md
├── src/
├── tests/
├── examples/
│   └── config.example.json
├── requirements.txt
├── .gitignore
└── LICENSE
```

Only publish sanitised scripts, example configuration and synthetic test data. Keep actual media, personal paths, local volume identifiers, SQLite databases, CSV/JSON reports, logs, staging folders, and machine-specific settings outside the repository. Review the full Git history for sensitive information before making a repository public.

## 12. Skills demonstrated

- Python workflow automation and safe filesystem operations
- Data ingestion, validation and reconciliation
- Content-based deduplication and integrity verification
- Relational database design and persistent processing state
- Idempotent and recoverable batch processing
- Audit trails and operational reporting
- Practical privacy and security trade-off analysis
- Incremental delivery, testing and real-world troubleshooting

## External dependency

- [OSXPhotos](https://github.com/RhetTbull/osxphotos): open-source Python tooling for working with Apple Photos libraries.

---

This is a personal project, independent of any employer or institution. The example paths and names are illustrative; no photographic content, private database or individual machine identifier is included in this report.
