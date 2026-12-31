""".github/workflows/release-assets.yml: the release key is handled the way docs/RELEASES.md says.

Read as YAML, so these hold for the workflow that actually runs: every action pinned to a commit,
the secret only in the one signing step of the one job in the protected environment, the signer
started isolated with the key on stdin, and an unsigned release never published as signed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release-assets.yml"
SECRET = "secrets.NOX_RELEASE_SIGNING_KEY"


def _workflow() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text("utf-8"))
    return data


def _steps(job: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = _workflow()["jobs"][job]["steps"]
    return steps


def test_every_action_is_pinned_to_a_full_commit_sha() -> None:
    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]


def test_the_secret_appears_in_exactly_one_step_of_the_protected_job() -> None:
    text = WORKFLOW.read_text("utf-8")
    assert text.count(SECRET) == 1
    jobs = _workflow()["jobs"]
    holders = [
        (name, step.get("name"))
        for name, job in jobs.items()
        for step in job["steps"]
        if SECRET in str(step.get("env", {}))
    ]
    assert holders == [("manifest", "Write the manifest and sign it")]
    assert jobs["manifest"]["environment"] == "release-signing"
    assert jobs["manifest"]["permissions"] == {"contents": "read"}


def test_the_signer_runs_isolated_with_the_key_on_stdin_only() -> None:
    step = next(s for s in _steps("manifest") if s.get("name") == "Write the manifest and sign it")
    run = " ".join(step["run"].split())
    assert run.startswith(
        "printf '%s\\n' \"$NOX_RELEASE_SIGNING_KEY\" | env -u NOX_RELEASE_SIGNING_KEY"
    )
    assert "python -I -S source/scripts/sign_release.py --key-stdin" in run
    assert '--lib "$RUNNER_TEMP/signer-lib"' in run
    # Nothing else runs in that step: no command substitution, no second command.
    assert "$(" not in run and ";" not in run and "&&" not in run
    install = next(
        s for s in _steps("manifest") if "signer-lib" in str(s.get("run", "")) and s is not step
    )
    assert "--require-hashes" in install["run"] and "--no-deps" in install["run"]
    assert "--only-binary :all:" in install["run"]
    assert "signing-requirements.txt" in install["run"]


# ---- the dry run ------------------------------------------------------------------------------

RELEASE_ONLY = "github.event_name == 'release'"
#: What only a job that signs or publishes may contain.
REACHES_OUT = (
    "secrets",
    "nox_release_signing_key",
    "--key-stdin",
    "release-signing",
    "github.token",
    "gh_token",
    "gh release",
    "gh api",
    "git push",
    "git tag",
)


def _text(job: dict[str, Any]) -> str:
    """Everything a job runs or is given: its YAML without the comments."""
    return yaml.safe_dump(job, width=10_000).lower()


def _run_of(job: str, name: str) -> str:
    return str(next(s for s in _steps(job) if s.get("name") == name)["run"])


def _triggers(data: dict[Any, Any]) -> dict[str, Any]:
    triggers: dict[str, Any] = data[True]  # YAML 1.1 reads the key `on` as a boolean
    return triggers


def _can_sign_or_publish(job: dict[str, Any]) -> bool:
    return (
        "environment" in job
        or "secrets" in _text(job)
        or "secrets" in job
        or "write" in str(job.get("permissions", "write"))
    )


def test_the_triggers_are_a_release_a_hand_run_and_pull_requests_to_the_machinery() -> None:
    triggers = _triggers(_workflow())
    assert set(triggers) == {"release", "workflow_dispatch", "pull_request"}
    assert triggers["release"] == {"types": ["published"]}
    paths = triggers["pull_request"]["paths"]
    for needed in (
        ".github/workflows/release-assets.yml",
        "scripts/release_train.py",
        "scripts/sign_release.py",
        "scripts/build_app_bundle.py",
        "scripts/signing-requirements.txt",
        "installer/**",
        "scripts/unpack_ui_bundle.py",
        "scripts/uv-requirements.txt",
        "src/nox/__init__.py",
        "src/nox/release/**",
    ):
        assert needed in paths
    repo = WORKFLOW.parents[2]
    for path in paths:
        assert (repo / path.removesuffix("/**")).exists(), path


@pytest.mark.parametrize("name", ["release-assets.yml", "os-image.yml"])
def test_what_can_sign_or_publish_runs_for_a_published_release_only(name: str) -> None:
    data = yaml.safe_load((WORKFLOW.parent / name).read_text("utf-8"))
    assert data["permissions"] == {}, "every job asks for its rights itself"
    powerful = {job for job, spec in data["jobs"].items() if _can_sign_or_publish(spec)}
    for job in powerful:
        assert data["jobs"][job].get("if") == RELEASE_ONLY, job
    expected = {"manifest", "upload"} if name == "release-assets.yml" else {"sign", "publish"}
    assert powerful == expected


@pytest.mark.parametrize("name", ["plan", "build", "installer", "rehearse"])
def test_the_jobs_of_a_dry_run_cannot_reach_the_key_or_a_release(name: str) -> None:
    job = _workflow()["jobs"][name]
    assert "environment" not in job
    assert job["permissions"] == {"contents": "read"}
    text = _text(job)
    for forbidden in REACHES_OUT:
        assert forbidden not in text, f"{name}: {forbidden}"
    for step in job["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False
        if str(step.get("uses", "")).startswith("actions/upload-artifact@"):
            days = str(step["with"]["retention-days"])
            assert days in {"3", "${{ github.event_name == 'release' && 90 || 3 }}"}


def test_the_dry_run_job_never_runs_for_a_release_and_signs_nothing() -> None:
    job = _workflow()["jobs"]["rehearse"]
    assert job["if"] == "github.event_name != 'release'"
    signing = [s for s in job["steps"] if "sign_release.py" in str(s.get("run", ""))]
    assert len(signing) == 1
    run = signing[0]["run"].strip()
    assert "--allow-unsigned" in run and "--key" not in run
    assert run.endswith("< /dev/null"), "nothing reaches the signer on stdin"
    assert "env" in signing[0] and "KEY" not in " ".join(signing[0]["env"])


@pytest.mark.parametrize(
    ("release_job", "step"),
    [
        ("manifest", "The files the release publishes"),
        ("manifest", "The commit the tag points to, its node protocols, changed libraries"),
        ("manifest", "The node bundle"),
        ("manifest", "Signer dependencies (hash-pinned, nothing else)"),
        ("upload", "The manifest lists exactly the files that are uploaded"),
    ],
)
def test_the_dry_run_runs_the_very_steps_of_a_release(release_job: str, step: str) -> None:
    assert _run_of("rehearse", step) == _run_of(release_job, step)


def test_the_dry_run_calls_the_signer_with_the_releases_arguments() -> None:
    def arguments(run: str) -> list[str]:
        words = run.replace("\\\n", " ").split()
        return words[words.index("source/scripts/sign_release.py") + 1 :]

    release = arguments(_run_of("manifest", "Write the manifest and sign it"))
    rehearsal = arguments(
        _run_of("rehearse", "Write the manifest, unsigned (a rehearsal never signs)")
    )
    release.remove("--key-stdin")
    release[release.index("signed")] = "manifest"  # the folder the upload job reads
    rehearsal.remove("--allow-unsigned")  # only a rehearsal may write an unsigned manifest
    assert rehearsal == [*release, "<", "/dev/null"]


def test_a_release_tag_is_checked_before_anything_is_built() -> None:
    jobs = _workflow()["jobs"]
    assert 'check-tag "$RELEASE_TAG" --prerelease "$PRERELEASE"' in _run_of("plan", "The version")
    assert jobs["build"]["needs"] == "plan"
    assert jobs["installer"]["needs"] == ["plan", "build"]
    assert jobs["manifest"]["needs"] == ["plan", "build", "installer"]
    assert jobs["upload"]["needs"] == ["plan", "build", "installer", "manifest"]


def test_a_candidate_never_counts_as_the_previous_release() -> None:
    run = _run_of("manifest", "The commit the tag points to, its node protocols, changed libraries")
    assert "--match 'v[0-9]*' --exclude '*-*'" in run


def test_the_dry_run_applies_the_size_limit_of_a_node() -> None:
    from nox.node.device.update.updater import MAX_BUNDLE_BYTES

    run = _run_of("rehearse", "Checksums, sizes and the checks an installation makes")
    assert "limit = 64 * 1024 * 1024" in run
    assert MAX_BUNDLE_BYTES == 64 * 1024 * 1024


def test_without_the_release_key_the_signing_job_fails_and_nothing_is_attached() -> None:
    assert "--allow-unsigned" not in _run_of("manifest", "Write the manifest and sign it")
    # The upload job needs the manifest job; even so, it refuses before it attaches anything.
    names = [step.get("name") for step in _steps("upload")]
    refuse = _steps("upload")[names.index("Refuse to publish an unsigned release")]
    assert names.index("Refuse to publish an unsigned release") < names.index("Upload")
    assert refuse["if"] == "needs.manifest.outputs.signed != 'true'"
    assert "exit 1" in refuse["run"]
    upload = _run_of("upload", "Upload")
    assert "manifest/release-manifest.json manifest/release-manifest.json.sig" in upload
    assert "SIGNED" not in upload


def test_the_node_bundle_is_kept_even_when_signing_fails() -> None:
    """After a key leak the release is signed offline with the recovery key, from these files."""
    steps = _steps("manifest")
    kept = next(
        i for i, s in enumerate(steps) if s.get("with", {}).get("name") == "node-bundle"
    )
    signing = [s.get("name") for s in steps].index("Write the manifest and sign it")
    assert kept < signing


# ---- the Windows installer --------------------------------------------------------------------

INSTALLER_FILE = '"files/$INSTALLER"'


def test_the_installer_is_built_from_the_tag_and_tried_before_it_leaves_its_job() -> None:
    job = _workflow()["jobs"]["installer"]
    assert job["runs-on"] == "windows-latest"
    assert "if" not in job, "the dry run builds the installer too"
    names = [step.get("name") for step in job["steps"]]
    order = [
        "Unpack the dashboard and pet built above",
        "Build the payload (installer/build.py)",
        "installer/requirements.lock matches uv.lock",
        "Compile the installer (ISCC)",
        "The installer's SHA-256",
        "Install, doctor, upgrade, uninstall",
    ]
    assert [name for name in names if name in order] == order
    assert job["steps"][0]["with"]["ref"] == "${{ github.event.release.tag_name || github.sha }}"
    # The interfaces come from the build job: no npm code runs where the installer is made.
    assert "npm " not in _text(job)
    checksum = _run_of("installer", "The installer's SHA-256")
    assert 'sha256sum "$INSTALLER" > "$INSTALLER.sha256"' in checksum


def test_the_installer_job_never_changes_the_checkout_it_builds() -> None:
    """A changed tracked file costs the installer its commit stamp (installer/build.py)."""
    assert "release_train.py" not in _text(_workflow()["jobs"]["installer"])
    run = _run_of("plan", "The version")
    assert run.count('code_version="$(python3 -I scripts/release_train.py show') == 1
    assert 'code_version="$version"' not in run


def test_the_release_builds_with_the_same_pinned_inno_setup_as_the_installer_workflow() -> None:
    other = yaml.safe_load((WORKFLOW.parent / "installer-windows.yml").read_text("utf-8"))
    env = _workflow()["jobs"]["installer"]["env"]
    for name in ("INNO_URL", "INNO_SHA256"):
        assert env[name] == other["env"][name]
    step = "Inno Setup (pinned by SHA-256)"
    theirs = next(s for s in other["jobs"]["installer"]["steps"] if s.get("name") == step)
    assert _run_of("installer", step) == theirs["run"]


@pytest.mark.parametrize("job", ["manifest", "rehearse"])
def test_the_installer_is_checked_and_listed_in_the_manifest(job: str) -> None:
    files = _run_of(job, "The files the release publishes")
    assert 'sha256sum --quiet -c "$INSTALLER.sha256"' in files
    assert 'cp "setup/$INSTALLER" files/' in files
    signing = next(s for s in _steps(job) if "sign_release.py" in str(s.get("run", "")))
    assert INSTALLER_FILE in signing["run"]
    assert signing["env"]["INSTALLER"] == "${{ needs.plan.outputs.installer }}"


def test_the_installer_is_attached_with_its_checksum() -> None:
    upload = _run_of("upload", "Upload")
    assert '"setup/$INSTALLER" "setup/$INSTALLER.sha256"' in upload
    checked = _run_of("upload", "The manifest lists exactly the files that are uploaded")
    assert '"setup/$INSTALLER" <<' in checked


def test_the_plan_names_the_installer_after_the_version_in_the_code() -> None:
    plan = _workflow()["jobs"]["plan"]
    assert plan["outputs"]["installer"] == "${{ steps.plan.outputs.installer }}"
    run = _run_of("plan", "The version")
    assert 'echo "installer=Nox-Setup-$code_version.exe" >> "$GITHUB_OUTPUT"' in run


def test_the_dry_run_holds_only_what_a_node_downloads_to_the_nodes_size_limit() -> None:
    run = _run_of("rehearse", "Checksums, sizes and the checks an installation makes")
    assert 'assert name.endswith(".exe") or size <= limit' in run


def test_the_interfaces_are_unpacked_outside_the_checkout_and_checked() -> None:
    run = _run_of("installer", "Unpack the dashboard and pet built above")
    assert 'sha256sum --quiet -c "nox-ui-$TAG.tar.gz.sha256"' in run
    assert 'python -I scripts/unpack_ui_bundle.py "bundle/nox-ui-$TAG.tar.gz"' in run
    assert '--work "$RUNNER_TEMP/ui"' in run
    assert "tar " not in _text(_workflow()["jobs"]["installer"])


def test_tracked_files_are_unchanged_before_anything_is_built() -> None:
    names = [step.get("name") for step in _steps("installer")]
    check = "Tracked files are unchanged"
    assert names.index("Unpack the dashboard and pet built above") < names.index(check)
    assert names.index(check) < names.index("Build the payload (installer/build.py)")
    run = _run_of("installer", check)
    assert "git status --porcelain --untracked-files=no" in run
    assert "exit 1" in run
    assert "if" not in _steps("installer")[names.index(check)]


def test_uv_is_installed_by_hash_only() -> None:
    installs = [
        " ".join(str(step["run"]).split())
        for job in _workflow()["jobs"].values()
        for step in job["steps"]
        if "pip install" in str(step.get("run", ""))
    ]
    assert len(installs) == 4
    for run in installs:
        assert "--require-hashes" in run and "--no-deps" in run, run
        assert "--only-binary :all:" in run, run
    assert sum("scripts/uv-requirements.txt" in run for run in installs) == 2
    text = (WORKFLOW.parents[2] / "scripts" / "uv-requirements.txt").read_text("utf-8")
    assert re.search(r"^uv==[0-9.]+ \\$", text, re.MULTILINE)
    assert len(re.findall(r"--hash=sha256:[0-9a-f]{64}", text)) == 4
