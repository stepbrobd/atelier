import json
from typing import Any

import pytest

from atelier import nix
from atelier.discover import (
    _cached_skip,
    _chunks,
    _effective_systems,
    _failure_cell,
    _flake_ref,
    _log_name,
    _output_sets,
    _selected,
    discover,
)
from atelier.types import MATRIX_CHUNK, Cell, ConfigError, Job, Reclaim, Rules, Settings

_ALL = Rules(
    systems=("x86_64-linux", "aarch64-linux", "aarch64-darwin"), include=(), exclude=()
)


def test_no_toggle_keeps_all_known() -> None:
    assert _effective_systems(_ALL, []) == [
        "x86_64-linux",
        "aarch64-linux",
        "aarch64-darwin",
    ]


def test_toggle_intersects() -> None:
    assert _effective_systems(_ALL, ["aarch64-darwin"]) == ["aarch64-darwin"]


def test_unknown_system_dropped() -> None:
    rules = Rules(systems=("x86_64-linux", "riscv64-linux"), include=(), exclude=())
    assert _effective_systems(rules, []) == ["x86_64-linux"]


def test_output_sets_split() -> None:
    rules = Rules(
        systems=(),
        include=(
            "legacyPackages.*.*",
            "nixosConfigurations.*",
            "devShells.*.default",
            "formatter.*",
        ),
        exclude=(),
    )
    per_system, configs, leaves = _output_sets(rules)
    assert per_system == ["devShells", "legacyPackages"]
    assert configs == ["nixosConfigurations"]
    assert leaves == ["formatter"]


def test_selected_filters_excludes_systems_and_dedups() -> None:
    rules = Rules(
        systems=(),
        include=("legacyPackages.*.*",),
        exclude=("legacyPackages.*.spotify",),
    )
    jobs = [
        Job("legacyPackages.x86_64-linux.caddy", "x86_64-linux", ".#a", None),
        Job("legacyPackages.x86_64-linux.spotify", "x86_64-linux", ".#b", None),
        Job("legacyPackages.x86_64-linux.caddy", "x86_64-linux", ".#a", None),
        Job("legacyPackages.aarch64-linux.caddy", "aarch64-linux", ".#c", None),
        Job("devShells.x86_64-linux.default", "x86_64-linux", ".#d", None),
    ]
    kept = _selected(jobs, rules, ["x86_64-linux"], None)
    assert [job.path for job in kept] == ["legacyPackages.x86_64-linux.caddy"]


def test_config_eval_failure_without_system_is_kept() -> None:
    rules = Rules(systems=(), include=("nixosConfigurations.*",), exclude=())
    jobs = [Job("nixosConfigurations.baldy", "", "", "error: is marked as broken")]
    kept = _selected(jobs, rules, ["x86_64-linux"], None)
    assert [job.path for job in kept] == ["nixosConfigurations.baldy"]


def test_cell_uses_default_runner_when_system_unknown() -> None:
    cell = _failure_cell(Job("nixosConfigurations.baldy", "", "", "boom"))
    assert cell.runner == "ubuntu-latest"
    assert cell.reclaim == Reclaim.OFF
    assert cell.installable == ""
    assert cell.error


def _cells(count: int) -> list[Cell]:
    return [
        Cell(
            "x86_64-linux",
            "ubuntu-latest",
            Reclaim.RAMPAGE,
            f"p{i}",
            f".#p{i}",
            "",
            f"log-p{i}",
        )
        for i in range(count)
    ]


def test_log_name_is_artifact_safe() -> None:
    # ordinary names pass through unchanged (dots and dashes are valid)
    assert (
        _log_name("legacyPackages.x86_64-linux.python3.11")
        == "log-legacyPackages.x86_64-linux.python3.11"
    )
    # a slash in a quoted attribute name is encoded, never left in the artifact name
    assert _log_name("checks.x86_64-linux.a/b/c") == "log-checks.x86_64-linux.a%2Fb%2Fc"
    assert all(c not in _log_name("checks.x86_64-linux.a/b/c") for c in '/":<>|*?\\')
    # unicode (e.g. a freeform attr) encodes to an ascii-only name
    encoded = _log_name("out.x86_64-linux.the.best.とんがり帽子のアトリエ")
    assert encoded.isascii()
    # distinct labels never collide: a quoted slash stays distinct from a dot/underscore
    assert _log_name("a/b") != _log_name("a.b") != _log_name("a_b")
    assert _log_name("a/b") != _log_name("a_b")


def test_cached_skip_reason_is_sentence_cased() -> None:
    skip = _cached_skip(
        Job("packages.x86_64-linux.hello", "x86_64-linux", ".#x", None, cached=True)
    )
    assert skip.label == "packages.x86_64-linux.hello"
    assert skip.system == "x86_64-linux"
    assert "cache" in skip.reason.lower()
    assert skip.reason[:1].isupper()


def test_cached_attr_is_skipped_not_built(monkeypatch) -> None:
    # a cached attribute carries no build cell (no runner, no build, no push) and
    # instead surfaces as a skipped check, like a broken or excluded attribute
    objects = [
        {
            "attrPath": ["packages.x86_64-linux", "fresh"],
            "drvPath": "/nix/store/a.drv",
            "system": "x86_64-linux",
            "cacheStatus": "notBuilt",
        },
        {
            "attrPath": ["packages.x86_64-linux", "done"],
            "drvPath": "/nix/store/b.drv",
            "system": "x86_64-linux",
            "cacheStatus": "cached",
        },
    ]
    monkeypatch.setattr(nix, "evaluate", lambda *args, **kwargs: objects)
    rules = Rules(
        systems=("x86_64-linux",),
        include=("packages.*.*",),
        exclude=(),
        substituters=frozenset({"https://cache.nixos.org"}),
    )
    chunks, skipped = discover(rules, [], None, 2)
    built = [c["label"] for chunk in chunks for c in json.loads(chunk.cells)["include"]]
    assert built == ["packages.x86_64-linux.fresh"]
    assert any(skip.label == "packages.x86_64-linux.done" for skip in skipped)


def test_formatter_is_discovered_and_built(monkeypatch) -> None:
    # the schema's formatter is a derivation directly under <set>.<system>, so
    # it must surface as a build cell like any package, not be dropped as an
    # unknown output set
    objects = [
        {
            "attrPath": ["formatter.x86_64-linux"],
            "drvPath": "/nix/store/f.drv",
            "system": "x86_64-linux",
            "cacheStatus": "notBuilt",
        },
    ]
    seen: dict[str, object] = {}

    def fake_evaluate(flake, systems, per_system_sets, config_sets, leaf_sets, *a, **kw):
        # pin the discover -> evaluate threading: a stub that ignored its
        # arguments would stay green even if discover stopped passing leaves
        seen["leaf_sets"] = leaf_sets
        return objects

    monkeypatch.setattr(nix, "evaluate", fake_evaluate)
    rules = Rules(systems=("x86_64-linux",), include=("formatter.*",), exclude=())
    chunks, _skipped = discover(rules, [], None, 2)
    assert seen["leaf_sets"] == ["formatter"]
    built = [c for chunk in chunks for c in json.loads(chunk.cells)["include"]]
    assert [c["label"] for c in built] == ["formatter.x86_64-linux"]
    assert built[0]["installable"] == ".#formatter.x86_64-linux"
    assert built[0]["system"] == "x86_64-linux"


def test_flake_ref_joins_root() -> None:
    assert _flake_ref(".", ".") == "."
    assert _flake_ref(".", "nixos") == "./nixos"
    assert _flake_ref("/abs/checkout", "nixos") == "/abs/checkout/nixos"
    assert _flake_ref("github:o/r", "nixos") == "github:o/r?dir=nixos"
    assert _flake_ref("git+https://x/y?ref=main", "nixos") == (
        "git+https://x/y?ref=main&dir=nixos"
    )
    assert _flake_ref("nixpkgs", "nixos") == "flake:nixpkgs?dir=nixos"
    assert _flake_ref("github:o/r", "nix&os") == "github:o/r?dir=nix%26os"


def test_flake_ref_reads_an_id_with_a_ref_as_indirect() -> None:
    # nix reads nixpkgs/nixos-unstable, like sub/dir, as an indirect reference
    # rather than a relative path, and the root must become its dir parameter
    assert _flake_ref("nixpkgs/nixos-unstable", "nixos") == (
        "flake:nixpkgs/nixos-unstable?dir=nixos"
    )
    assert _flake_ref("./sub/dir", "nixos") == "./sub/dir/nixos"
    assert _flake_ref("../up", "nixos") == "../up/nixos"
    assert _flake_ref("..", "nixos") == "../nixos"
    assert _flake_ref("~/flake", "nixos") == "~/flake/nixos"


def test_flake_ref_rejects_existing_dir() -> None:
    with pytest.raises(ValueError, match="already contains a dir"):
        _flake_ref("github:o/r?dir=nixos", "nested")


def test_root_threads_into_eval_and_installables(monkeypatch) -> None:
    objects = [
        {
            "attrPath": ["packages.x86_64-linux", "hello"],
            "drvPath": "/nix/store/x.drv",
            "system": "x86_64-linux",
            "cacheStatus": "notBuilt",
        },
        {
            "attrPath": ["nixosConfigurations", "baldy"],
            "drvPath": "/nix/store/z.drv",
            "system": "x86_64-linux",
            "cacheStatus": "notBuilt",
        },
    ]
    seen: dict[str, object] = {}

    def fake_evaluate(flake, *args, **kwargs):
        seen["flake"] = flake
        return objects

    monkeypatch.setattr(nix, "evaluate", fake_evaluate)
    rules = Rules(
        systems=("x86_64-linux",),
        include=("packages.*.*", "nixosConfigurations.*"),
        exclude=(),
        root="nixos",
    )
    chunks, _skipped = discover(rules, [], None, 2)
    assert seen["flake"] == "./nixos#"
    built = [c for chunk in chunks for c in json.loads(chunk.cells)["include"]]
    # cells come in label order, whatever order evaluation reported them in
    assert [c["installable"] for c in built] == [
        "./nixos#nixosConfigurations.baldy.config.system.build.toplevel",
        "./nixos#packages.x86_64-linux.hello",
    ]


def test_nondefault_eval_flake_keeps_local_installables(monkeypatch) -> None:
    objects = [
        {
            "attrPath": ["packages.x86_64-linux", "hello"],
            "drvPath": "/nix/store/x.drv",
            "system": "x86_64-linux",
            "cacheStatus": "notBuilt",
        }
    ]
    seen: dict[str, object] = {}

    def fake_evaluate(flake, *args, **kwargs):
        seen["flake"] = flake
        return objects

    monkeypatch.setattr(nix, "evaluate", fake_evaluate)
    rules = Rules(
        systems=("x86_64-linux",),
        include=("packages.*.*",),
        exclude=(),
    )
    chunks, _skipped = discover(rules, [], None, 2, flake="github:o/r")
    assert seen["flake"] == "github:o/r#"
    built = json.loads(chunks[0].cells)["include"]
    assert built[0]["installable"] == ".#packages.x86_64-linux.hello"


def test_single_chunk_named_build() -> None:
    chunks = _chunks(_cells(5))
    assert len(chunks) == 1
    assert chunks[0].name == "Build"
    assert len(json.loads(chunks[0].cells)["include"]) == 5


def test_chunks_split_at_256() -> None:
    chunks = _chunks(_cells(257))
    assert [chunk.name for chunk in chunks] == ["Build 1", "Build 2"]
    assert len(json.loads(chunks[0].cells)["include"]) == 256
    assert len(json.loads(chunks[1].cells)["include"]) == 1


def _obj(
    path: str, *, status: str = "notBuilt", error: str | None = None
) -> dict[str, Any]:
    """A nix-eval-jobs object for a per system attribute ``<set>.<sys>.<rest>``."""
    set_name, system, *rest = path.split(".")
    obj: dict[str, Any] = {"attrPath": [f"{set_name}.{system}", *rest]}
    if error is None:
        obj |= {
            "drvPath": f"/nix/store/{rest[-1]}.drv",
            "system": system,
            "cacheStatus": status,
        }
    else:
        obj["error"] = error
    return obj


_SYSTEMS = ("x86_64-linux", "aarch64-linux", "aarch64-darwin")


def _settings(*pairs: tuple[str, Settings]) -> tuple[tuple[str, Settings], ...]:
    return tuple(sorted(pairs, key=lambda pair: pair[0]))


def _rules(
    *pairs: tuple[str, Settings],
    include: tuple[str, ...] = ("packages.*.*", "checks.*.*"),
    exclude: tuple[str, ...] = (),
) -> Rules:
    return Rules(
        systems=_SYSTEMS, include=include, exclude=exclude, settings=_settings(*pairs)
    )


def _discover(
    monkeypatch: pytest.MonkeyPatch,
    objects: list[dict[str, Any]],
    rules: Rules,
    **kwargs: Any,
) -> tuple[list[dict[str, str]], list[str]]:
    """Run discovery over canned objects, returning matrix cells and skip labels."""
    monkeypatch.setattr(nix, "evaluate", lambda *_args, **_kwargs: objects)
    chunks, skipped = discover(rules, [], None, 2, **kwargs)
    cells: list[dict[str, str]] = [
        c for chunk in chunks for c in json.loads(chunk.cells)["include"]
    ]
    return cells, [skip.label for skip in skipped]


def _by_label(cells: list[dict[str, str]]) -> dict[str, tuple[str, str]]:
    return {c["label"]: (c["runner"], c["reclaim"]) for c in cells}


def test_unconfigured_cells_keep_standard_runner_and_reclaim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # no settings table must reproduce the historical matrix: the per system
    # runner map, rampage on linux and the darwin cleanup on darwin
    objects = [_obj(f"packages.{system}.hello") for system in _SYSTEMS]
    cells, _skipped = _discover(monkeypatch, objects, _rules())
    assert _by_label(cells) == {
        "packages.x86_64-linux.hello": ("ubuntu-24.04", "rampage"),
        "packages.aarch64-linux.hello": ("ubuntu-24.04-arm", "rampage"),
        "packages.aarch64-darwin.hello": ("macos-latest", "purge"),
    }


def test_settings_choose_reclaim_on_standard_runners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        _obj("packages.x86_64-linux.a"),
        _obj("packages.aarch64-linux.b"),
        _obj("packages.aarch64-darwin.c"),
        _obj("checks.x86_64-linux.integration-net"),
        _obj("checks.x86_64-linux.unit"),
    ]
    rules = _rules(
        ("packages.*-linux.*", Settings(reclaim=Reclaim.HOLSTER)),
        ("packages.aarch64-darwin.*", Settings(reclaim=Reclaim.OFF)),
        ("checks.x86_64-linux.integration-*", Settings(reclaim=Reclaim.CLEAVE)),
    )
    cells, _skipped = _discover(monkeypatch, objects, rules)
    assert _by_label(cells) == {
        "packages.x86_64-linux.a": ("ubuntu-24.04", "holster"),
        "packages.aarch64-linux.b": ("ubuntu-24.04-arm", "holster"),
        "packages.aarch64-darwin.c": ("macos-latest", "off"),
        "checks.x86_64-linux.integration-net": ("ubuntu-24.04", "cleave"),
        "checks.x86_64-linux.unit": ("ubuntu-24.04", "rampage"),
    }


def test_nested_attributes_resolve_against_the_full_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        _obj("legacyPackages.x86_64-linux.caddy"),
        _obj("legacyPackages.x86_64-linux.ocamlPackages.dune"),
        _obj("legacyPackages.aarch64-linux.rocqPackages.iris.core"),
    ]
    rules = _rules(
        # a bare * spans one segment, so only the top level package matches
        ("legacyPackages.*.*", Settings(reclaim=Reclaim.CARVE)),
        # ** spans the nested scopes on every linux system. it also matches zero
        # segments, and the scope and member segments keep it off top level
        # packages, where it would conflict with the glob above
        ("legacyPackages.*-linux.*.*.**", Settings(reclaim=Reclaim.HOLSTER)),
        include=("legacyPackages.*.**",),
    )
    cells, _skipped = _discover(monkeypatch, objects, rules)
    assert _by_label(cells) == {
        "legacyPackages.x86_64-linux.caddy": ("ubuntu-24.04", "carve"),
        "legacyPackages.x86_64-linux.ocamlPackages.dune": ("ubuntu-24.04", "holster"),
        "legacyPackages.aarch64-linux.rocqPackages.iris.core": (
            "ubuntu-24.04-arm",
            "holster",
        ),
    }


def test_unauthorized_custom_runner_fails_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [_obj("packages.x86_64-linux.example")]
    rules = _rules(("packages.x86_64-linux.example", Settings(runner="big-x64")))
    with pytest.raises(ConfigError) as err:
        _discover(monkeypatch, objects, rules)
    assert str(err.value) == (
        "Runner big-x64 for packages.x86_64-linux.example is not authorized for "
        "x86_64-linux, list it under x86_64-linux in ATELIER_RUNNERS"
    )


def test_authorized_custom_runner_defaults_reclaim_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        _obj("packages.x86_64-linux.example"),
        _obj("packages.x86_64-linux.other"),
    ]
    rules = _rules(
        ("packages.x86_64-linux.example", Settings(runner="big-x64")),
        ("packages.x86_64-linux.other", Settings(runner="big-x64", reclaim=Reclaim.CARVE)),
    )
    allowed = frozenset({("x86_64-linux", "big-x64")})
    cells, _skipped = _discover(monkeypatch, objects, rules, allowed=allowed)
    assert _by_label(cells) == {
        "packages.x86_64-linux.example": ("big-x64", "off"),
        "packages.x86_64-linux.other": ("big-x64", "carve"),
    }


def test_custom_runner_is_authorized_per_system(monkeypatch: pytest.MonkeyPatch) -> None:
    # a label allowed for x86_64-linux must not carry aarch64-linux cells, since
    # the runner's architecture would not match the cell's nix system
    objects = [_obj("packages.x86_64-linux.a"), _obj("packages.aarch64-linux.a")]
    rules = _rules(("packages.*-linux.a", Settings(runner="big-x64")))
    allowed = frozenset({("x86_64-linux", "big-x64")})
    with pytest.raises(ConfigError, match=r"^Runner big-x64 for packages\.aarch64"):
        _discover(monkeypatch, objects, rules, allowed=allowed)


def test_standard_runner_label_needs_no_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # naming the system's own standard runner is not a custom runner, so it
    # keeps the standard reclaim default
    objects = [_obj("packages.x86_64-linux.a")]
    rules = _rules(("packages.*.*", Settings(runner="ubuntu-24.04")))
    cells, _skipped = _discover(monkeypatch, objects, rules)
    assert _by_label(cells) == {"packages.x86_64-linux.a": ("ubuntu-24.04", "rampage")}


@pytest.mark.parametrize(
    ("path", "level"),
    [
        ("packages.aarch64-darwin.a", Reclaim.RAMPAGE),
        ("packages.aarch64-darwin.a", Reclaim.HOLSTER),
        ("packages.x86_64-linux.a", Reclaim.PURGE),
    ],
)
def test_reclaim_level_must_exist_on_the_system(
    monkeypatch: pytest.MonkeyPatch, path: str, level: Reclaim
) -> None:
    rules = _rules(("packages.*.*", Settings(reclaim=level)))
    with pytest.raises(ConfigError, match=f"^Reclaim {level} for {path} is not supported"):
        _discover(monkeypatch, [_obj(path)], rules)


def test_every_settings_problem_is_reported_in_one_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        _obj("packages.x86_64-linux.b"),
        _obj("packages.aarch64-darwin.a"),
        _obj("packages.x86_64-linux.a"),
    ]
    rules = _rules(
        ("packages.*.*", Settings(reclaim=Reclaim.RAMPAGE)),
        ("packages.*.b", Settings(reclaim=Reclaim.OFF)),
        ("packages.x86_64-linux.a", Settings(runner="big-x64")),
    )
    with pytest.raises(ConfigError) as err:
        _discover(monkeypatch, objects, rules)
    assert str(err.value).splitlines() == [
        (
            "Conflicting reclaim for packages.x86_64-linux.b: "
            "packages.*.* sets rampage, packages.*.b sets off"
        ),
        (
            "Reclaim rampage for packages.aarch64-darwin.a is not supported on "
            "aarch64-darwin, which supports off, purge"
        ),
        (
            "Runner big-x64 for packages.x86_64-linux.a is not authorized for "
            "x86_64-linux, list it under x86_64-linux in ATELIER_RUNNERS"
        ),
    ]


def test_standard_runners_override_runner_settings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # a fork pull request gets no ATELIER_RUNNERS and its cells build on the
    # standard runners. an unset reclaim takes the standard runner's default,
    # an explicit one is kept
    objects = [
        _obj("packages.x86_64-linux.a"),
        _obj("packages.x86_64-linux.b"),
        _obj("packages.x86_64-linux.c"),
    ]
    rules = _rules(
        ("packages.x86_64-linux.a", Settings(runner="big-x64")),
        ("packages.x86_64-linux.b", Settings(runner="big-x64", reclaim=Reclaim.OFF)),
    )
    cells, _skipped = _discover(monkeypatch, objects, rules, standard_runners=True)
    assert _by_label(cells) == {
        "packages.x86_64-linux.a": ("ubuntu-24.04", "rampage"),
        "packages.x86_64-linux.b": ("ubuntu-24.04", "off"),
        "packages.x86_64-linux.c": ("ubuntu-24.04", "rampage"),
    }
    assert "2 cell(s) build on their system's standard runner" in capsys.readouterr().err


def test_standard_runners_still_reject_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    objects = [_obj("packages.x86_64-linux.a")]
    rules = _rules(
        ("packages.*.*", Settings(runner="one")),
        ("packages.*.a", Settings(runner="two")),
    )
    with pytest.raises(ConfigError, match=r"^Conflicting runner"):
        _discover(monkeypatch, objects, rules, standard_runners=True)


def test_a_conflict_does_not_hide_the_other_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the reclaim conflict used to stop resolution before the runner was checked
    objects = [_obj("packages.aarch64-darwin.a")]
    rules = _rules(
        ("packages.*.*", Settings(reclaim=Reclaim.OFF)),
        ("packages.*.a", Settings(reclaim=Reclaim.PURGE)),
        ("packages.aarch64-darwin.a", Settings(runner="mac-xl")),
    )
    with pytest.raises(ConfigError) as err:
        _discover(monkeypatch, objects, rules)
    assert [line.split(" for ")[0] for line in str(err.value).splitlines()] == [
        "Conflicting reclaim",
        "Runner mac-xl",
    ]


def test_settings_leave_cached_jobs_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    # a valid setting never turns a cached attr into a build
    objects = [_obj("packages.x86_64-linux.done", status="cached")]
    rules = _rules(("packages.*.*", Settings(reclaim=Reclaim.OFF)))
    cells, skipped = _discover(monkeypatch, objects, rules)
    assert cells == []
    assert skipped == ["packages.x86_64-linux.done"]


def test_settings_of_cached_jobs_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    # a bad setting used to pass while its attr stayed cached, then fail an
    # unrelated later run once a dependency bump made the attr build
    objects = [
        _obj("packages.x86_64-linux.done", status="cached"),
        _obj("packages.x86_64-linux.new"),
    ]
    rules = _rules(("packages.*.done", Settings(runner="unauthorized")))
    with pytest.raises(ConfigError, match=r"^Runner unauthorized for packages\.x86_64-linux\.done"):
        _discover(monkeypatch, objects, rules)
    allowed = frozenset({("x86_64-linux", "unauthorized")})
    cells, skipped = _discover(monkeypatch, objects, rules, allowed=allowed)
    assert [c["label"] for c in cells] == ["packages.x86_64-linux.new"]
    assert skipped == ["packages.x86_64-linux.done"]


def test_standard_runners_count_only_moved_builds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    objects = [
        _obj("packages.x86_64-linux.done", status="cached"),
        _obj("packages.x86_64-linux.new"),
    ]
    rules = _rules(("packages.*.*", Settings(runner="big-x64")))
    _discover(monkeypatch, objects, rules, standard_runners=True)
    assert "1 cell(s) build on their system's standard runner" in capsys.readouterr().err


def test_settings_leave_evaluation_failures_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # a genuine eval failure keeps its error cell on the standard runner with
    # nothing to reclaim, and an expected failure stays a skipped check
    objects = [
        _obj("packages.x86_64-linux.bad", error="error: syntax error, unexpected"),
        _obj("packages.aarch64-linux.old", error="error: Package is marked as broken"),
    ]
    rules = _rules(
        ("packages.*.*", Settings(runner="unauthorized", reclaim=Reclaim.PURGE)),
    )
    cells, skipped = _discover(monkeypatch, objects, rules)
    assert len(cells) == 1
    assert (cells[0]["label"], cells[0]["runner"], cells[0]["reclaim"]) == (
        "packages.x86_64-linux.bad",
        "ubuntu-24.04",
        "off",
    )
    assert cells[0]["installable"] == ""
    assert "syntax error" in cells[0]["error"]
    assert skipped == ["packages.aarch64-linux.old"]


def test_settings_never_change_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    # settings that match excluded, unincluded, cached and broken attrs, plus
    # every buildable one, must leave the built and skipped sets unchanged
    objects = [
        _obj("packages.x86_64-linux.a"),
        _obj("packages.x86_64-linux.a"),  # duplicate, deduplicated
        _obj("packages.x86_64-linux.spotify"),  # excluded
        _obj("packages.x86_64-linux.done", status="cached"),
        _obj("packages.aarch64-linux.old", error="error: Package is marked as broken"),
        _obj("devShells.x86_64-linux.default"),  # not included
        _obj("packages.riscv64-linux.a"),  # not an effective system
    ]
    plain = _rules(exclude=("packages.*.spotify",))
    configured = _rules(
        ("**", Settings(reclaim=Reclaim.OFF)),
        ("packages.*.spotify", Settings(reclaim=Reclaim.HOLSTER)),
        ("devShells.*.*", Settings(reclaim=Reclaim.CARVE)),
        exclude=("packages.*.spotify",),
    )
    base_cells, base_skipped = _discover(monkeypatch, objects, plain)
    cells, skipped = _discover(monkeypatch, objects, configured)
    assert [c["label"] for c in cells] == [c["label"] for c in base_cells]
    assert [c["label"] for c in cells] == ["packages.x86_64-linux.a"]
    assert skipped == base_skipped
    assert cells[0]["reclaim"] == "off"


def test_chunked_matrix_carries_runner_and_reclaim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [_obj(f"packages.x86_64-linux.p{i:03}") for i in range(MATRIX_CHUNK + 1)]
    rules = _rules(
        ("packages.*.*", Settings(reclaim=Reclaim.CLEAVE)),
        (f"packages.x86_64-linux.p{MATRIX_CHUNK:03}", Settings(runner="big-x64")),
    )
    monkeypatch.setattr(nix, "evaluate", lambda *_args, **_kwargs: objects)
    allowed = frozenset({("x86_64-linux", "big-x64")})
    chunks, _skipped = discover(rules, [], None, 2, allowed=allowed)
    assert [chunk.name for chunk in chunks] == ["Build 1", "Build 2"]
    first, second = (json.loads(chunk.cells)["include"] for chunk in chunks)
    assert len(first) == MATRIX_CHUNK
    assert {(c["runner"], c["reclaim"]) for c in first} == {("ubuntu-24.04", "cleave")}
    # the literal overrides the runner only, the glob still sets reclaim
    assert second == [
        {
            "system": "x86_64-linux",
            "runner": "big-x64",
            "reclaim": "cleave",
            "label": f"packages.x86_64-linux.p{MATRIX_CHUNK:03}",
            "installable": f".#packages.x86_64-linux.p{MATRIX_CHUNK:03}",
            "error": "",
            "log": f"log-packages.x86_64-linux.p{MATRIX_CHUNK:03}",
        }
    ]


def test_error_at_a_set_root_surfaces_as_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # nix-eval-jobs reports a set that fails to evaluate at the set's own path,
    # which no include matches. dropping it would turn a broken flake green
    objects = [
        {"attrPath": ["packages.x86_64-linux"], "error": "error: perSystem broke"},
        {"attrPath": ["checks.aarch64-linux"], "error": "error: checks broke"},
        {"attrPath": ["devShells.x86_64-linux"], "error": "error: not included"},
    ]
    cells, _skipped = _discover(monkeypatch, objects, _rules())
    assert sorted((c["label"], c["error"]) for c in cells) == [
        ("checks.aarch64-linux", "error: checks broke"),
        ("packages.x86_64-linux", "error: perSystem broke"),
    ]


def test_error_at_a_set_root_respects_excludes_and_attr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        {"attrPath": ["packages.x86_64-linux"], "error": "error: perSystem broke"},
        {"attrPath": ["checks.aarch64-linux"], "error": "error: checks broke"},
    ]
    monkeypatch.setattr(nix, "evaluate", lambda *_args, **_kwargs: objects)
    # an exclude covering the whole subtree drops the error with it, however
    # it is spelled
    for exclude in ("packages.*.**", "packages.x86_64-linux.*", "packages.*"):
        chunks, _skipped = discover(_rules(exclude=(exclude,)), [], None, 2)
        cells = [c for chunk in chunks for c in json.loads(chunk.cells)["include"]]
        assert [c["label"] for c in cells] == ["checks.aarch64-linux"], exclude
    # an --attr glob that could select below the failed set keeps it
    chunks, _skipped = discover(_rules(), [], "packages.*.hello", 2)
    labels = [c["label"] for chunk in chunks for c in json.loads(chunk.cells)["include"]]
    assert labels == ["packages.x86_64-linux"]


def test_names_holding_dots_are_selected_and_quoted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    objects = [
        {
            "attrPath": ["nixosConfigurations", "web.example.com"],
            "drvPath": "/nix/store/host.drv",
            "system": "x86_64-linux",
        },
        {"attrPath": ["packages.x86_64-linux", "foo.bar"], "drvPath": "/nix/store/f.drv"},
    ]
    rules = _rules(include=("packages.*.*", "nixosConfigurations.*"))
    cells, _skipped = _discover(monkeypatch, objects, rules)
    assert sorted((c["label"], c["installable"]) for c in cells) == [
        (
            'nixosConfigurations."web.example.com"',
            '.#nixosConfigurations."web.example.com".config.system.build.toplevel',
        ),
        ('packages.x86_64-linux."foo.bar"', '.#packages.x86_64-linux."foo.bar"'),
    ]


def test_cells_and_skips_do_not_depend_on_evaluation_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # workers finish in any order, and a cell must keep its chunk and check name
    objects = [
        *(_obj(f"packages.x86_64-linux.p{i:03}") for i in range(MATRIX_CHUNK + 4)),
        _obj("packages.x86_64-linux.broken", error="error: boom"),
        _obj("packages.x86_64-linux.done", status="cached"),
        _obj("packages.x86_64-linux.arm", error="is marked as broken"),
    ]
    rules = _rules(exclude=("checks.*.*",))
    runs = set()
    for order in (objects, objects[::-1], objects[1::2] + objects[::2]):
        monkeypatch.setattr(nix, "evaluate", lambda *_a, _o=order, **_k: _o)
        chunks, skipped = discover(rules, [], None, 2)
        runs.add((tuple(chunks), tuple(skipped)))
    assert len(runs) == 1
    (chunks, skipped), = runs
    first = [c["label"] for c in json.loads(chunks[0].cells)["include"]]
    assert first == sorted(first)
    assert [s.label for s in skipped] == [
        "checks.*.*",
        "packages.x86_64-linux.arm",
        "packages.x86_64-linux.done",
    ]


def test_a_host_that_fails_to_evaluate_always_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a package marked insecure is expected to be skipped, but a host built on
    # it cannot be deployed, and a skip would leave the run green
    insecure = "error: Package 'olm-3.2.16' is marked as insecure, refusing to evaluate."
    objects = [
        _obj("packages.x86_64-linux.olm", error=insecure),
        {"attrPath": ["nixosConfigurations", "web"], "error": insecure},
        {"attrPath": ["darwinConfigurations", "mac"], "error": "is not supported on system"},
    ]
    rules = _rules(include=("packages.*.*", "nixosConfigurations.*", "darwinConfigurations.*"))
    cells, skipped = _discover(monkeypatch, objects, rules)
    assert sorted(c["label"] for c in cells) == [
        "darwinConfigurations.mac",
        "nixosConfigurations.web",
    ]
    assert all(c["installable"] == "" for c in cells)
    assert skipped == ["packages.x86_64-linux.olm"]
