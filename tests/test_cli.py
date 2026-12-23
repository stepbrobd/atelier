from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner

from atelier.cli import _FALLBACK_WORKERS, _default_workers, _workers_for_memory, cli
from atelier.rules import defaults
from atelier.types import ConfigError

GIB = 1024**3


def test_one_worker_per_four_gib_minus_headroom() -> None:
    # 16 GiB -> 16/4 - 1 = 3
    assert _workers_for_memory(16 * GIB) == 3


def test_rounds_partial_gib_down() -> None:
    # a "16 GB" runner reports ~15.6 GiB; flooring it gives the safe CI value of 2
    assert _workers_for_memory(15 * GIB + GIB // 2) == 2


def test_floors_at_one_on_small_hosts() -> None:
    # 4 GiB -> 4/4 - 1 = 0, clamped up so eval still runs (without parallelism)
    assert _workers_for_memory(4 * GIB) == 1
    assert _workers_for_memory(2 * GIB) == 1


def test_scales_with_large_memory() -> None:
    # 64 GiB -> 64/4 - 1 = 15
    assert _workers_for_memory(64 * GIB) == 15


def test_default_reads_detected_memory() -> None:
    pages, page_size = 8 * GIB // 4096, 4096
    sysconf = {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": page_size}
    with mock.patch("os.sysconf", side_effect=sysconf.__getitem__):
        assert _default_workers() == 1  # 8 GiB -> 8/4 - 1 = 1


def test_default_falls_back_when_memory_undetectable() -> None:
    # os.sysconf raises on platforms/keys it does not support (e.g. Windows)
    with mock.patch("os.sysconf", side_effect=ValueError):
        assert _default_workers() == _FALLBACK_WORKERS


def test_discover_uses_defaults_when_rule_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a repo with no atelier.toml must still evaluate, with the built-in defaults,
    # rather than erroring on the missing file
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 0
    assert disc.call_args.args[0] == defaults()
    assert "No rule file at atelier.toml" in result.stderr


def test_discover_uses_defaults_when_explicit_rules_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the reusable workflow always passes --rules atelier.toml explicitly (it
    # defaults inputs.rules to that literal), so the fallback must key off the
    # file being absent, not off whether --rules was given on the command line
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(
            cli, ["discover", "--rules", "atelier.toml"], catch_exceptions=False
        )
    assert result.exit_code == 0
    assert disc.call_args.args[0] == defaults()
    assert "No rule file at atelier.toml" in result.stderr


def test_discover_loads_an_existing_rule_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "atelier.toml").write_text('systems = ["aarch64-darwin"]\n')
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 0
    assert disc.call_args.args[0].systems == ("aarch64-darwin",)
    assert "No rule file" not in result.stderr


def test_discover_passes_runner_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(
            cli,
            [
                "discover",
                "--runners",
                '{"x86_64-linux": ["big-x64"]}',
                "--standard-runners",
            ],
            catch_exceptions=False,
        )
    assert result.exit_code == 0
    assert disc.call_args.args[5:] == (frozenset({("x86_64-linux", "big-x64")}), True)


def test_discover_defaults_to_no_custom_runners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ATELIER_RUNNERS", raising=False)
    monkeypatch.delenv("ATELIER_STANDARD_RUNNERS", raising=False)
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 0
    assert disc.call_args.args[5:] == (frozenset(), False)


def test_discover_reads_runner_authorization_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    env = {
        "ATELIER_RUNNERS": '{"aarch64-linux": ["big-arm"]}',
        "ATELIER_STANDARD_RUNNERS": "false",
    }
    with mock.patch("atelier.cli._discover.discover", return_value=([], [])) as disc:
        result = runner.invoke(cli, ["discover"], env=env, catch_exceptions=False)
    assert result.exit_code == 0
    assert disc.call_args.args[5:] == (frozenset({("aarch64-linux", "big-arm")}), False)


def test_discover_annotates_invalid_settings_and_emits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    (tmp_path / "atelier.toml").write_text(
        '[settings]\n"packages.*.*" = { reclaim = "nuke" }\n'
    )
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover") as disc:
        result = runner.invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 1
    assert result.stderr.startswith("::error::Setting packages.*.* reclaim must be one of")
    disc.assert_not_called()
    assert not output.exists()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ('root = "/abs"\n', "::error::Rule file key root must be relative"),
        ("root = 7\n", "::error::Rule file key root must be a string"),
        ('systems = "x86_64-linux"\n', "::error::Rule file key systems must be a list"),
        ("include = [\n", "::error::Rule file atelier.toml is not valid TOML"),
    ],
)
def test_discover_annotates_an_invalid_rule_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str, message: str
) -> None:
    # these used to escape as tracebacks instead of annotations
    monkeypatch.chdir(tmp_path)
    (tmp_path / "atelier.toml").write_text(body)
    with mock.patch("atelier.cli._discover.discover") as disc:
        result = CliRunner().invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 1
    assert result.stderr.startswith(message)
    disc.assert_not_called()


def test_discover_annotates_unauthorized_runner_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()
    with mock.patch("atelier.cli._discover.discover") as disc:
        result = runner.invoke(
            cli, ["discover", "--runners", '["big-x64"]'], catch_exceptions=False
        )
    assert result.exit_code == 1
    assert "::error::ATELIER_RUNNERS must be a JSON object" in result.stderr
    disc.assert_not_called()


def test_discover_prefixes_every_problem_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a pattern carrying a newline must not start a workflow command of its own
    monkeypatch.chdir(tmp_path)
    problem = "Conflicting runner for a\n::warning::spoofed: x sets y"
    runner = CliRunner()
    with mock.patch(
        "atelier.cli._discover.discover", side_effect=ConfigError(problem)
    ):
        result = runner.invoke(cli, ["discover"], catch_exceptions=False)
    assert result.exit_code == 1
    lines = [line for line in result.stderr.splitlines() if not line.startswith("::notice::")]
    assert lines == [
        "::error::Conflicting runner for a",
        "::error::::warning::spoofed: x sets y",
    ]
