import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from atelier.types import RECLAIM_LEVELS, RUNNERS, Reclaim

_ACTION = Path(__file__).parent.parent / ".github" / "actions" / "atelier" / "action.yaml"

# runner.os and runner.arch of a runner that can build each system natively
_PLATFORMS = {
    "x86_64-linux": ("Linux", "X64"),
    "aarch64-linux": ("Linux", "ARM64"),
    "aarch64-darwin": ("macOS", "ARM64"),
}


def _step_script(name: str) -> str:
    """The run body of one of the action's steps."""
    if not _ACTION.exists():
        # the flake's package fileset carries no action.yaml
        pytest.skip("action.yaml is not in this source tree")
    lines = _ACTION.read_text().splitlines()
    start = lines.index(f"    - name: {name}")
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == "run: |")
    body: list[str] = []
    for line in lines[run + 1 :]:
        if line.strip() and not line.startswith(" " * 8):
            break
        body.append(line)
    return textwrap.dedent("\n".join(body))


def _validate(
    system: str, runner_os: str, arch: str, reclaim: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", _step_script("Validate Inputs")],
        env={
            "SYSTEM": system,
            "RECLAIM": reclaim,
            "RUNNER_OS": runner_os,
            "RUNNER_ARCH": arch,
        },
        capture_output=True,
        text=True,
        check=False,
    )


def test_platforms_cover_every_runner_system() -> None:
    assert set(_PLATFORMS) == set(RUNNERS) == set(RECLAIM_LEVELS)


@pytest.mark.parametrize("system", sorted(RUNNERS))
@pytest.mark.parametrize("level", list(Reclaim))
def test_action_accepts_exactly_the_levels_discovery_emits(
    system: str, level: Reclaim
) -> None:
    runner_os, arch = _PLATFORMS[system]
    proc = _validate(system, runner_os, arch, level.value)
    assert (proc.returncode == 0) == (level in RECLAIM_LEVELS[system]), proc.stdout


@pytest.mark.parametrize("reclaim", ["true", "false", "Rampage", "cleave; id"])
def test_action_rejects_values_outside_the_levels(reclaim: str) -> None:
    proc = _validate("x86_64-linux", "Linux", "X64", reclaim)
    assert proc.returncode == 1
    assert proc.stdout.startswith("::error::Reclaim level ")


@pytest.mark.parametrize("system", sorted(RUNNERS))
def test_action_names_a_missing_reclaim_level(system: str) -> None:
    proc = _validate(system, *_PLATFORMS[system], "")
    assert proc.returncode == 1
    assert proc.stdout.startswith("::error::The reclaim input is required")


@pytest.mark.parametrize(
    ("system", "runner_os", "arch"),
    [
        ("x86_64-linux", "Linux", "ARM64"),
        ("aarch64-linux", "Linux", "X64"),
        ("aarch64-darwin", "Linux", "ARM64"),
        ("x86_64-linux", "macOS", "ARM64"),
        ("", "Linux", "X64"),
    ],
)
def test_action_rejects_a_runner_of_another_platform(
    system: str, runner_os: str, arch: str
) -> None:
    proc = _validate(system, runner_os, arch, "off")
    assert proc.returncode == 1
    assert proc.stdout.startswith("::error::System ")


def test_action_error_cannot_start_a_workflow_command() -> None:
    proc = _validate("x86_64-linux", "Linux", "X64", "off\n::warning::spoofed")
    assert proc.returncode == 1
    assert proc.stdout.count("\n") == 1


def _configure(tmp_path: Path, rules: str | None) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "atelier.toml"
    if rules is not None:
        path.write_text(rules)
    return subprocess.run(
        ["bash", "-c", _step_script("Compute Nix Configuration")],
        env={
            "PATH": os.environ["PATH"],
            "SYSTEM": "x86_64-linux",
            "SANDBOX": "true",
            "EXTRA_CONF": "",
            "RULES": str(path),
            "POST_BUILD_HOOK": "false",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )


def test_action_writes_the_rule_file_caches_into_nix_conf(tmp_path: Path) -> None:
    proc = _configure(
        tmp_path,
        'substituters = ["https://a.example", "s3://b?region=x&profile=y"]\n'
        'trusted-public-keys = ["a.example-1:AbC+/0=="]\n',
    )
    assert proc.returncode == 0, proc.stderr
    conf = (tmp_path / "output").read_text().splitlines()
    assert "extra-substituters = https://a.example s3://b?region=x&profile=y" in conf
    assert "extra-trusted-public-keys = a.example-1:AbC+/0==" in conf


def test_action_without_a_rule_file_adds_no_caches(tmp_path: Path) -> None:
    proc = _configure(tmp_path, None)
    assert proc.returncode == 0, proc.stderr
    assert "extra-substituters" not in (tmp_path / "output").read_text()


@pytest.mark.parametrize(
    "rules",
    [
        'substituters = ["https://a.example\\"; touch pwned; :\\""]\n',
        'substituters = ["https://a.example\\nsandbox = false"]\n',
        'substituters = ["https://a.example/$(touch pwned)"]\n',
        'trusted-public-keys = ["k:v #"]\n',
        'substituters = "https://a.example"\n',
        "substituters = [\n",
    ],
)
def test_action_fails_on_caches_it_cannot_write_safely(
    tmp_path: Path, rules: str
) -> None:
    # these used to reach the installer's script, or vanish without a word
    proc = _configure(tmp_path, rules)
    assert proc.returncode == 1
    assert "::error::Could not read substituters" in proc.stdout
    assert not (tmp_path / "pwned").exists()
    output = tmp_path / "output"
    assert not output.exists() or "substituters" not in output.read_text()
