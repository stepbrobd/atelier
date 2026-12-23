from pathlib import Path

import pytest

_WORKFLOWS = Path(__file__).parent.parent / ".github" / "workflows"
# true on any run except a pull request from another repository, and false
# when the head repository is gone, since a null full name never matches
_SAME_REPO = (
    "(!github.event.pull_request || "
    "github.event.pull_request.head.repo.full_name == github.repository)"
)


def _workflow(name: str) -> str:
    path = _WORKFLOWS / name
    if not path.is_file():
        # the flake's package fileset carries no workflows
        pytest.skip(f"{name} is not in this source tree")
    return path.read_text()


def _conditions(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip().startswith("if:")]


def test_build_cells_pass_their_reclaim_level_to_the_action() -> None:
    assert "reclaim: ${{ matrix.reclaim }}" in _workflow("build.yaml")


def test_discover_authorizes_runners_from_the_variable() -> None:
    text = _workflow("discover.yaml")
    assert "RUNNERS: ${{ vars.ATELIER_RUNNERS }}" in text
    assert '--runners "$RUNNERS" "${standard[@]}"' in text


def test_fork_detection_compares_the_head_repository() -> None:
    # head.repo.fork is true for every pull request inside a fork, its own
    # branches included, and false once the head repository is deleted
    for name in ("build.yaml", "discover.yaml"):
        assert "head.repo.fork" not in _workflow(name)
    assert (
        "github.event.pull_request.head.repo.full_name != github.repository"
        in _workflow("discover.yaml")
    )


def test_every_push_and_skip_step_is_guarded_against_other_repositories() -> None:
    guarded = [
        c for c in _conditions(_workflow("build.yaml")) if "inputs.push" in c
    ] + [c for c in _conditions(_workflow("discover.yaml")) if "skipped" in c]
    # the streamer, pre-push, both pushes, post-push, and the skip checks
    assert len(guarded) == 6
    build = _workflow("build.yaml")
    assert f"post-build-hook: ${{{{ inputs.push && inputs.push-command == '' && {_SAME_REPO}" in build
    for condition in guarded:
        assert _SAME_REPO in condition, condition


def test_only_pull_request_runs_cancel_the_run_in_progress() -> None:
    # a default branch run cancelled mid-push loses its closure sweep
    text = _workflow("discover.yaml")
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in text
