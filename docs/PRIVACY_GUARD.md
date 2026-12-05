# Keeping personal data out of this repository

This repository is public and Nox is meant to work for anybody, so nothing in it may describe a
real person or a real machine: no names, places, schools, employers, mail addresses, home folders,
private paths, hardware or accounts. That covers code, tests, fixtures, documentation, file names,
**commit signatures, commit messages, branch names** and pull-request text. Use made-up values
(`Alex`, `Springfield`, `calendar.example.org`, `alex@example.org`). Never copy an example out of
your own notes, chats or calendar into a fixture; this goes for AI coding agents too.

Once pushed, a value stays public even if a later commit removes it. So check before you push.

| Layer | What it knows | When it runs |
|---|---|---|
| Generic guard, `scripts/check_privacy.py` | shapes of personal data, no names | CI, local |
| Private-term check, `scripts/privacy_terms.py` | your own terms, as keyed fingerprints | CI once you set it up, local |
| Local hook, `scripts/hooks/` | both, with your readable block list | before commit and push, only if you switch it on |

None of them reads pull-request titles, descriptions or comments, image metadata or the contents
of binary files. Read those yourself before you publish them.

## The generic guard

```powershell
python scripts/check_privacy.py
python scripts/check_privacy.py --range origin/develop..HEAD --branch my-branch
```

In every tracked file and file name it refuses (NUL bytes are dropped before reading, so UTF-16
text is read too; only known binary formats such as images, audio, fonts and archives are not):

- **user-path** - a home folder that names an account (`C:\Users\<name>`, `/home/<name>`,
  `/Users/<name>`, also as WSL or Git Bash spell it). Write `<user>` or `%USERPROFILE%`. A short
  list of made-up and service accounts (`PLACEHOLDER_USERS` in the script) is accepted.
- **drive-path** - an absolute Windows path outside the folders every installation has.
- **private-ip** - an address in `10.0.0.0/8`, `172.16.0.0/12` or `192.168.0.0/16`. In
  documentation prefer `192.0.2.x`, which is reserved for examples.
- **email** - any address except the reserved documentation domains, noreply and service
  addresses.

For the commits of a range it also refuses **author-email** and **committer-email** that are not a
GitHub noreply or bot address, applies the rules above to each message, and to every line a commit
adds - including lines a later commit takes out again. CI runs this on each pull request (its
commits and its branch name) and on each push to `develop`.

Findings name the rule and the place, never the value, because CI logs are public. Run with
`--show` on your own machine to see it.

### Exceptions

A made-up address in a network test is not personal data. It goes into
`scripts/privacy_allowlist.txt`:

```text
rule :: one/exact/file :: exact value :: why this describes nobody
```

The file is one path, never a pattern, and the value is spelled out, one line per value. An entry
that matches nothing any more fails the check. Never add an exception for a real value - change the
value.

## The private-term check

Shapes cannot tell your town from a made-up one. This check can, without the repository learning
your terms: `scripts/privacy_term_fingerprints.txt` holds HMAC-SHA256 fingerprints made with a
secret key.

**It is not active until the maintainer sets it up.** Until then CI shows a warning, the job
"Privacy guard (private term list)" shows as **skipped**, and `scan` exits with 3. To set it up
(once, on your own machine):

1. Make a key and keep it in your password manager: `python scripts/privacy_terms.py new-key`.
   Anyone who has the key can test guessed words against the public list, so treat it like a
   password. Do not paste it into a file, an issue or a chat.
2. Add each term: `python scripts/privacy_terms.py add-term`. The key and the term are typed at a
   prompt, so neither lands in your shell history (set `PII_GUARD_KEY` in that shell to skip the
   key prompt). Only whole words match: add every part of a name separately, each spelling
   (with and without umlauts), derived forms, neighbouring places and your machine's name.
3. Create the repository secret `PII_GUARD_KEY` with that key (GitHub: Settings, Secrets and
   variables, Actions).
4. Check and commit: with `PII_GUARD_KEY` set, `python scripts/privacy_terms.py scan` must pass;
   then commit the changed fingerprint file in a pull request. The job now runs instead of being
   skipped. Add it to the required status checks if you want it to block a merge.

A key that does not match the list is an error. So is a missing secret once terms are listed,
except on pull requests from forks and from Dependabot, which GitHub never gives secrets; there
the check reports that it is not active. A pull request from a branch of this repository can read
the secret through the workflow it changes, so only give push access to people you trust with it.

To change the key, empty the fingerprint file down to its comments and add the terms again.

## The local hook (optional)

CI runs after the push, when the value is already public. A local hook runs before. It applies
the generic guard and a block list of your own that **must live outside every repository**: one
regular expression per line, case-insensitive, `#` starts a comment. Regular expressions also
catch what the fingerprints cannot, such as a word inside a longer word.

Nothing installs it. To switch it on for this clone, point git at the folder and say where the
list is:

```powershell
setx NOX_PRIVATE_TERMS_FILE "%USERPROFILE%\.nox-private\pii-terms.txt"
git config core.hooksPath scripts/hooks
```

(`core.hooksPath` replaces the hooks in `.git/hooks`; move any hooks you already have, or call
`python scripts/hooks/privacy_hook.py pre-commit|commit-msg|pre-push` from them instead. Set
`NOX_PYTHON` if `python` is not the interpreter to use.) Switch it off with
`git config --unset core.hooksPath`.

Without a readable list the hook **aborts** the commit or push and says so. It prints the place
and the line number in your list, never the matched text. `git commit --no-verify` skips hooks;
do not use it to get past a finding.

Also turn on "Keep my email addresses private" and "Block command line pushes that expose my
email" in your GitHub account's email settings, and set `git config user.email` to your noreply
address: web merges and new clones use whatever is configured there.
