# PubliVex Phase 8 — Encrypted Backup & Offline Restore Guide

Backup and restore live in `backend/app/ops/backup.py` and are invoked via `backend/app/cli.py`.

---

## 1. Security & Format Guarantees

- **Hot Consistent SQLite Snapshot**: `create_backup()` copies the active SQLite database via Python `sqlite3.Connection.backup()` even while the single-worker server is running (including committed WAL pages), runs `PRAGMA integrity_check` and `PRAGMA foreign_key_check` on the snapshot, and captures the live Alembic revision (`alembic_version`).
- **Protected Media Included**: Collects all directories under `MediaStore` (`reference_faces`, `detected_faces`, `videos`, `reports`), skipping temporary `.tmp-*` staging files. Biometric media inside the tarball stays ciphertext-encrypted under `BIOMETRIC_ENCRYPTION_KEY`.
- **Encrypted Envelope (`payload.enc`)**:
  - Streamed 1 MiB chunks (`CHUNK_SIZE = 1048576`) written into `PVXBAK01` framing (`archive.tar` -> `payload.enc`), using temp-file + `flush()` + `os.fsync()` + `os.replace()`.
  - Key derived from operator-supplied passphrase (**minimum 10 characters**) via `hashlib.scrypt(..., n=2**14, r=8, p=1, maxmem=64 MiB, dklen=32)` wrapped into **Fernet** (`AES-128-CBC + HMAC-SHA256`).
- **Secrets Excluded & Key Fingerprints**:
  - Backups **NEVER** store `.env`, `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY`, `BIOMETRIC_ENCRYPTION_KEY`, or backup passphrases.
  - `manifest.json` records `schema_version`, `created_at` (UTC), file count, plaintext/ciphertext SHA-256 checksums, and **SHA-256[:16] key fingerprints** (`biometric_key_fingerprint`, `secrets_key_fingerprint`), allowing verification against current `.env` keys without exposing secrets.

---

## 2. Backup Directory Layout

```text
<BACKUP_DIR>/
  backup_20261202T080000Z/
    manifest.json     # Unencrypted metadata & SHA-256 verification sums + scrypt salt
    payload.enc       # PVXBAK01 chunked Fernet-encrypted tar(db/publivex.db, storage/*)
```

---

## 3. CLI Operations Reference

Run inside `PubliVex\backend`:

### Create an Encrypted Backup

Interactive getpass prompt (recommended) or `--passphrase-file`:

```powershell
.\.venv\Scripts\python.exe -m app.cli backup create
.\.venv\Scripts\python.exe -m app.cli backup create --passphrase-file path\to\pass.txt
```

### List & Prune Backups

```powershell
.\.venv\Scripts\python.exe -m app.cli backup list
.\.venv\Scripts\python.exe -m app.cli backup prune --keep 7
```

Admin UI (`Settings -> Data and Storage -> Encrypted Backup Inventory`) shows existing bundles and alerts if no backup exists or if the newest backup exceeds `BACKUP_MAX_AGE_HOURS` (default `24`).

### Verify a Backup Bundle

Decrypts and checks `manifest.json`, `ciphertext_sha256`, every file inside `payload.tar`, SQLite `PRAGMA integrity_check`, and `PRAGMA foreign_key_check`:

```powershell
.\.venv\Scripts\python.exe -m app.cli backup verify --backup backups\backup_20261202T080000Z
```

### Offline Restore Procedure

> **IMPORTANT**: Always **stop the PubliVex server (`python -m app.serve` / `.\deploy\stop.ps1`) and any background workers** before restoring onto live paths. `restore` validates the decrypted SQLite snapshot + files into staging first, rejects overwriting the configured live `DATABASE_URL` / `STORAGE_ROOT` unless `--allow-dev-overwrite --force` is explicitly supplied, checks that biometric/secret key fingerprints decrypt cleanly (or surfaces key-mismatch warnings if restored onto fresh keys), and performs safe staging swaps with `.wal`/`.shm` cleanup.

Safe restore to a verification or staging target (zero effect on dev data):

```powershell
.\.venv\Scripts\python.exe -m app.cli restore ^
  --backup backups\backup_20261202T080000Z ^
  --database-url sqlite:///C:/restore_test/publivex.db ^
  --storage-root C:\restore_test\storage
```

Production/dev replacement after stopping the server (`python -m app.serve`):

```powershell
.\.venv\Scripts\python.exe -m app.cli restore ^
  --backup backups\backup_20261202T080000Z ^
  --database-url sqlite:///./publivex.db ^
  --storage-root ./storage ^
  --force --allow-dev-overwrite
```

---

## 4. Operational Warnings (Key Loss & Stale Backups)

1. **Losing the backup passphrase makes `payload.enc` unrecoverable.** There is no backdoor recovery key.
2. **Changing `BIOMETRIC_ENCRYPTION_KEY` or `SECRETS_ENCRYPTION_KEY`**: Encrypted face embeddings, reference photos, evidence crops, and camera RTSP credentials inside backups remain encrypted under those original keys. Keep offline rotated key copies until backups created under prior keys expire.
3. Restore runs strictly from CLI while the web process is stopped (the UI exposes backup inventory & CLI commands only).
