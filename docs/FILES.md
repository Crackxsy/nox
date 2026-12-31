# Files

Nox can look at and change files in the folders you name, and nowhere else.

The list ships **empty**. A fresh installation can read, write and move nothing outside its own
vault, and the tools say which setting to add a folder to rather than failing in some confusing way.

```yaml
files:
  roots:
    - "%USERPROFILE%/Downloads"
    - "%USERPROFILE%/Documents/Notizen"
```

## Why an empty list means "nowhere"

Because the other reading is how a guard meant to restrict ends up permitting. An empty allow-list
that is treated as "no restrictions" is a classic, and it would mean a default installation where
`file.read` reaches your whole disk.

## How a path is checked

The path is **resolved first and checked second**. `Path.resolve()` follows `..`, symlinks and
Windows junctions, so the check is against where the path really leads:

- `Downloads/../../Windows/System32` - refused.
- A junction inside `Downloads` that points at `C:/Users` - refused. There are no dots to notice in
  that one, which is why resolving first matters.
- A file that does not exist yet - allowed for a write, as long as its folder is inside a root.

There is a test for each of those, and the junction test creates a real junction.

The permission check and the confirmation see the resolved path, and a call whose path leads
somewhere else by the time it runs is refused.

## What is never reachable

Even inside a configured folder, Nox does not list into, read, write, move or delete:

- its own settings, database, secrets and installation (the vault stays open),
- key and password files (`.env`, `secrets.json`, private keys, password databases) and folders
  such as `.ssh`,
- paths in one of your privacy zones.

A configured folder itself, and any folder that holds one, is never moved or deleted. The same
goes for a folder with anything from this list inside it, and for one that cannot be looked through
completely (more than 20000 entries, or not readable); links in it are not followed. An environment
file (`.env`) inside a project folder does not block the folder, but moving it always asks.

## What each tool may do

| Tool | Risk | Notes |
| --- | --- | --- |
| `file.roots` | read | Which folders exist. Ask before guessing a path. |
| `file.list` | read | Names, sizes, dates. Capped, and says when a listing was cut. |
| `file.read` | read | Text and office documents (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.ods`, `.odp`), capped. Refuses pictures and binaries. Asks first when the file looks sensitive (name or content). |
| `file.search` | read | By name or pattern, by words inside, by the days it was changed. Answers with paths, never with lines of a file. |
| `file.open` | medium | Windows. Asks first. Shows a folder, or opens a document, picture, sound or video in your default program. |
| `file.write` | medium | Asks first. Never replaces a file unless told to, never creates folders. |
| `file.move` | medium | Asks first. Both ends inside a root, and profile rules apply to both. High when it may replace a file. Never remembered. |
| `file.delete` | high | Asks first, and only into the Recycle Bin. |

"Asks first" is the permission engine's default for that risk level in every profile that has not
explicitly allowed the tool. A profile rule can narrow by folder, because each tool reports its path
as the permission target: *writing is fine under Downloads, ask me anywhere else* is a rule, not a
code change.

## Searching and opening

A search stays inside your folders and keeps out of everything listed above. A file that looks
sensitive is not searched inside; the answer says how many were left out that way. A search ends
after 10 seconds or 200000 entries and then says that it is incomplete. Without a folder it covers
all configured folders, so a profile that narrows the file system asks you to name one.

`file.open` opens only types that show or play. Programs, scripts, shortcuts, web pages, pictures
with scripts in them (`.svg`), old or macro-carrying Office files and playlists are refused.

## Replacing

A file that `file.write` or `file.move` replaces goes to the Recycle Bin first. Where the bin cannot
take it (see below), nothing is replaced. A new version is written next to the old one and swapped
in, so a failure halfway leaves the old file as it was. Between two drives only single files are
moved: copied, compared, then the original goes to the Recycle Bin. The new content is beside its
destination before the old file leaves it; if the original then cannot be recycled after a
replacement, both copies stay and the answer says so.

## Deleting

There is no delete that cannot be undone. `file.delete` goes through the Windows shell with
`FOF_ALLOWUNDO`, which is what puts a file in the Recycle Bin; `os.unlink` does not, whatever flags
it is given. If the shell call is unavailable or fails, the file stays and the tool says so.

Where Windows would delete for good instead, Nox does not delete at all and says why: network and
removable drives, a Recycle Bin that is switched off (policy, or "delete immediately" for that
drive), a file or folder larger than the bin (where no size is stored, 5 % of the drive), a path of
260 characters or more, and whenever one of these cannot be read. Delete such a file yourself in
Explorer, which asks before it destroys something.

Turning `files.delete_to_recycle_bin` off does not switch to a plain delete - it removes the delete
tool entirely.

## Limits you can change

| Setting | Default | Why there is a limit at all |
| --- | --- | --- |
| `max_read_bytes` | 262144 | A file read becomes part of a prompt. One wrong path would otherwise make one very expensive turn. |
| `max_list_entries` | 200 | A folder with 40000 files must not become one answer. |
| `max_write_bytes` | 262144 | Bounds a runaway loop. |

## What Nox still cannot do with files

Everything outside `files.roots`, and:

- run a program that is not a registered preset action,
- change file permissions or owners,
- read a PDF, a picture or another file that is neither text nor one of the office documents above.
  In a spreadsheet a date is read as the number it is stored as.

Ask Nox - `capabilities.check` answers from a list rather than guessing, and says "no entry for
that" when it does not know.
