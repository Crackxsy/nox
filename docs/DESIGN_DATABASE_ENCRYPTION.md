# Design note: encrypting the database at rest

Status: **not built.** The owner agreed to it in principle; backups came first, because an encrypted
database without a tested way back is the faster way to lose it. This note records what has to be
decided before building it. It describes nothing Nox does today - see
[`PRIVACY.md`](PRIVACY.md#what-is-not-protected-at-rest).

## What it should protect against

A lost or stolen disk or SD card, and copies of the data folder in a backup or cloud sync. It does
not protect against a program running as the same user: it can ask the same key store.

## Direction

- SQLite page encryption (SQLCipher or SQLite3 Multiple Ciphers) rather than encrypting single
  columns: full-text and vector indexes would otherwise hold the plain text again.
- A random 256-bit key per installation in the OS keyring. The PIN is no key material: it is short.
- Backups are encrypted with the same key by construction (the backup copies pages into an
  encrypted destination), including the `damaged` folder.

## Open questions, each a blocker

1. **Recovery of the key.** A reinstalled Windows or a lost keyring would make every backup
   unreadable. Needed: an exportable recovery key the user is asked to store, and a clear message.
2. **Headless Linux.** Without a keyring the key would sit in a file next to the database, which
   protects against nothing. Options: full-disk encryption instead, or a passphrase at boot.
3. **Packaging.** A binding with wheels for Windows, Linux x86-64 and ARM64 and macOS, with a
   compatible licence, that still loads `sqlite-vec`.
4. **Migration.** Encrypt a copy, verify it, then swap - never in place; the unencrypted original
   and old backups have to be removed on purpose, and that step explained.
5. **Performance** on a Raspberry Pi: boot integrity check, backup and search, measured.

The other unencrypted files (logs, clips, `personality.md`, the vault, the network keys) are outside
this note.
