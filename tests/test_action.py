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


def _validate_script() -> str:
    """The run body of the action's Validate Inputs step."""
    if not _ACTION.exists():
        # the flake's package fileset carries no action.yaml
        pytest.skip("action.yaml is not in this source tree")
    lines = _ACTION.read_text().splitlines()
    start = lines.index("    - name: Validate Inputs")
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
        ["bash", "-c", _validate_script()],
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


@pytest.mark.parametrize("reclaim", ["", "true", "false", "Rampage", "cleave; id"])
def test_action_rejects_values_outside_the_levels(reclaim: str) -> None:
    proc = _validate("x86_64-linux", "Linux", "X64", reclaim)
    assert proc.returncode == 1
    assert proc.stdout.startswith("::error::Reclaim level ")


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
