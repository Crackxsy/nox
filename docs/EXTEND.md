# Asking Nox to change itself

Nox can write a proposed change to its own source, run your tests against it, and show you the
diff. It cannot apply one.

That split is the whole feature. Merging a branch and restarting Nox on the result are things you
do with your own git, which is what keeps "Nox can extend itself" from meaning "Nox can change what
it is while you are not looking".

## Switching it on

Nothing happens until you name a checkout:

```yaml
extend:
  workspace: "D:/src/nox"           # a git repository. Empty = Nox may not touch anything
  test_command:                     # absolute path first, the way preset actions work
    - "D:/src/nox/.venv/Scripts/python.exe"
    - "-m"
    - "pytest"
    - "tests/unit"
    - "-q"
```

The test command has to use the Python that Nox itself runs on, with what the tests need installed
in it: the sandbox the tests run in cannot read other programs in your user folder.

You also need the **coding profile**. The plugin that writes the change only runs there - its
manifest says `profiles: [coding]`, and the plugin manager refuses to spawn it under any other
profile before a subprocess exists. Asking from the companion profile gets you a sentence saying so,
not a silent failure.

## What happens when you ask

1. Nox asks you first. `extend.propose` is high risk, so every profile that has not explicitly
   allowed it opens a confirmation - and the confirmation shows what the change is *for*, not an
   identifier.
2. It checks the checkout (see below) and makes a throwaway folder in it,
   `.nox-proposals/<id>`, with the committed files and an empty `.git` of its own.
3. The `coding` plugin writes the change in that folder. That is a Claude Code session with Read,
   Edit, Write, Glob and Grep - deliberately no shell.
4. Nox takes the contents of the changed files from the folder and makes one commit on a new branch,
   `nox/proposal/<id>`, on top of your current HEAD. Then it deletes the folder.
5. It runs your `test_command` in a sandbox, on a fresh copy of that branch's files.
6. It tells you what it found.

The branch you are on is never switched, and your files and your index are not touched. Nox runs no
git hook and no signing program here. What a session wrote before it failed or was cancelled is
committed to the branch as unfinished. If it cannot be taken over at all, the plain files stay in a
`<id>-kept-...` folder below `.nox-proposals`, and the note says where.

Not taken over, and named in the note: links, `.gitmodules`, new files your ignore rules cover,
files that go through a configured git filter (Git LFS for example), and a file that would replace
a folder holding one of these.

## When Nox refuses a checkout

`extend.workspace` must be the top folder of a repository with a branch checked out and nothing
uncommitted. A repository is refused if it has submodules, committed files in `.nox-proposals`,
`include` or `includeIf` entries in its own git config, or git hooks inside the checkout
(`core.hooksPath` or a link): a merged proposal could change what runs on your computer. Only one
proposal runs at a time.

## The tests

They are code a model wrote a moment ago. They run in a strong sandbox, on a copy of the committed
files of the new branch - no `.git`, nothing ignored, no network - or not at all. Without a strong
sandbox (see [`SECURITY.md`](SECURITY.md)), the proposal ends as `tests_failed` and says that
nothing was run; `hands.accept_weak_sandbox` does not change that.

## What you get back

| State | Meaning |
| --- | --- |
| `ready` | There is a diff and the tests passed. |
| `tests_failed` | There is a diff and the tests did not pass or could not run. The branch stays - a red diff is still evidence. |
| `empty` | The session ran and changed nothing. Not a failure, just nothing to read. |
| `failed` | It did not get as far as a diff. The note says why. |

`extend.status` lists the files that changed, git's own one-line summary, and the tail of the test
output - which is where a test runner says what broke.

With no `test_command` configured, a proposal says *"no test command is configured, so nothing was
run"* rather than implying that silence means it passed.

## What it will never do

No merge. No push. No `reset --hard`. No checkout. No branch deletion. No restarting itself. The
only reference it writes is the new proposal branch, and the absences are deliberate.

It also cannot run a shell: the coding plugin's allowed tools are Read, Edit, Write, Glob and Grep,
and the only command Nox runs itself is the test command *you* configured, with an absolute path -
the same rule preset actions follow, and for the same reason.

## Reading a proposal

```
git -C <workspace> log --oneline nox/proposal/<id>
git -C <workspace> diff develop...nox/proposal/<id>
```

If you want it, merge it like any other branch and restart Nox. If you do not, delete the branch.
Nox will not do either for you.
