import json
import re
from itertools import permutations
from pathlib import Path

import pytest

from atelier.rules import (
    authorized_runners,
    defaults,
    excluded,
    include_max_depth,
    included,
    join_path,
    load,
    matches,
    matches_below,
    prunable_excludes,
    resolve,
    split_path,
    surfaces_below,
)
from atelier.types import (
    DEFAULT_INCLUDE,
    DEFAULT_SYSTEMS,
    MAX_RECURSE_DEPTH,
    NIXOS_CACHE,
    ConfigError,
    Reclaim,
    Rules,
    Settings,
)


def test_single_level_star_stops_at_dot() -> None:
    assert matches("legacyPackages.*.*", "legacyPackages.x86_64-linux.caddy")
    assert not matches(
        "legacyPackages.*.*", "legacyPackages.x86_64-linux.ocamlPackages.dune"
    )


def test_nested_scope_needs_its_own_segment() -> None:
    assert matches(
        "legacyPackages.*.ocamlPackages.*",
        "legacyPackages.x86_64-linux.ocamlPackages.dune",
    )
    assert not matches(
        "legacyPackages.*.ocamlPackages.*", "legacyPackages.x86_64-linux.caddy"
    )


def test_within_segment_glob() -> None:
    assert matches(
        "legacyPackages.*.ripe-atlas-*",
        "legacyPackages.x86_64-linux.ripe-atlas-software-probe",
    )


def test_exact_and_segment_count() -> None:
    assert matches("nixosConfigurations.baldy", "nixosConfigurations.baldy")
    assert not matches("nixosConfigurations.baldy", "nixosConfigurations.butte")
    assert not matches("a.b", "a.b.c")


def test_globstar_spans_any_depth() -> None:
    # ** matches a package at any nesting under a system, so a single rule covers
    # a re-exported scope's members however deeply they sit
    assert matches(
        "legacyPackages.*.**", "legacyPackages.x86_64-linux.rocqPackages_9_2.iris"
    )
    assert matches("legacyPackages.*.**", "legacyPackages.x86_64-linux.caddy")
    assert matches(
        "legacyPackages.*.**",
        "legacyPackages.x86_64-linux.a.b.c.d.e",
    )


def test_globstar_matches_zero_segments() -> None:
    # ** absorbs zero segments too, so a.** matches the bare prefix
    assert matches("a.**", "a")
    assert matches("a.**", "a.b")


def test_globstar_in_the_middle() -> None:
    assert matches("a.**.z", "a.z")
    assert matches("a.**.z", "a.b.c.z")
    assert not matches("a.**.z", "a.b.c")


def test_include_max_depth_counts_segments() -> None:
    rules = Rules(
        systems=(),
        include=("legacyPackages.*.*", "legacyPackages.*.rocqPackages_9_2.*"),
        exclude=(),
    )
    assert include_max_depth(rules) == 4


def test_include_max_depth_globstar_hits_cap() -> None:
    rules = Rules(systems=(), include=("legacyPackages.*.**",), exclude=())
    assert include_max_depth(rules) == MAX_RECURSE_DEPTH


_RULES = Rules(
    systems=("x86_64-linux",),
    include=("legacyPackages.*.*", "legacyPackages.*.ocamlPackages.*"),
    exclude=("legacyPackages.*.spotify",),
)


def test_included() -> None:
    assert included("legacyPackages.x86_64-linux.caddy", _RULES)
    assert included("legacyPackages.x86_64-linux.ocamlPackages.dune", _RULES)
    assert not included("devShells.x86_64-linux.default", _RULES)


def test_excluded() -> None:
    assert excluded("legacyPackages.x86_64-linux.spotify", _RULES)
    assert not excluded("legacyPackages.x86_64-linux.caddy", _RULES)


_NIXOS_CACHE = "https://cache.nixos.org"


def test_defaults_equal_an_empty_rule_file(tmp_path: Path) -> None:
    # the no-file fallback must be identical to loading a rule file that sets no
    # keys, so "no atelier.toml" and "empty atelier.toml" evaluate the same flake
    assert defaults() == load(_write(tmp_path, ""))


def test_defaults_carry_every_built_in() -> None:
    rules = defaults()
    assert rules.systems == DEFAULT_SYSTEMS
    assert rules.include == DEFAULT_INCLUDE
    assert rules.exclude == ()
    assert rules.substituters == frozenset({NIXOS_CACHE})
    assert rules.root == "."


def test_load_root_names_the_flake_subdirectory(tmp_path: Path) -> None:
    rules = load(_write(tmp_path, 'root = "nixos"\n'))
    assert rules.root == "nixos"


def test_load_root_normalizes_relative_path(tmp_path: Path) -> None:
    assert load(_write(tmp_path, 'root = "./nixos/"\n')).root == "nixos"
    assert load(_write(tmp_path, 'root = "nix/os"\n')).root == "nix/os"
    assert load(_write(tmp_path, 'root = "./"\n')).root == "."


@pytest.mark.parametrize("value", ["7", '["nixos"]'])
def test_load_rejects_nonstring_root(tmp_path: Path, value: str) -> None:
    with pytest.raises(ConfigError, match="must be a string"):
        load(_write(tmp_path, f"root = {value}\n"))


@pytest.mark.parametrize(
    "key", ["systems", "include", "exclude", "substituters", "trusted-public-keys"]
)
@pytest.mark.parametrize("value", ['"x86_64-linux"', "[1]", "{ a = 1 }"])
def test_load_rejects_a_list_key_that_is_not_a_list_of_strings(
    tmp_path: Path, key: str, value: str
) -> None:
    # a bare string used to iterate as its characters, one system per letter
    with pytest.raises(ConfigError, match=f"key {key} must be a list of strings"):
        load(_write(tmp_path, f"{key} = {value}\n"))


@pytest.mark.parametrize(
    ("body", "unknown"),
    [
        ('exlude = ["packages.*.foo"]\n', "exlude"),
        ('inlcude = ["packages.*.*"]\nsystem = ["x86_64-linux"]\n', "inlcude, system"),
        ('"packages.*.*" = { reclaim = "off" }\n', "packages.*.*"),
    ],
)
def test_load_rejects_unknown_keys(tmp_path: Path, body: str, unknown: str) -> None:
    # a misspelled exclude used to build what it meant to drop, and a
    # misspelled include fell back to the defaults
    with pytest.raises(ConfigError, match=f"^Rule file has unknown key {re.escape(unknown)}, "):
        load(_write(tmp_path, body))


def test_load_rejects_invalid_toml(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="is not valid TOML"):
        load(_write(tmp_path, "include = [\n"))


def test_load_rejects_a_rule_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "atelier.toml"
    path.write_bytes(b'include = ["\xff\xfe"]\n')
    with pytest.raises(ConfigError, match="is not valid UTF-8"):
        load(path)


def test_load_keeps_a_repeated_system_once(tmp_path: Path) -> None:
    # a repeated system rendered its exclude tree twice into the select
    body = 'systems = ["aarch64-linux", "x86_64-linux", "aarch64-linux"]\n'
    assert load(_write(tmp_path, body)).systems == ("aarch64-linux", "x86_64-linux")


@pytest.mark.parametrize("key", ["substituters", "trusted-public-keys"])
@pytest.mark.parametrize(
    "entry",
    [
        "",
        "https://a.example https://b.example",
        "https://a.example\\nsandbox = false",
        'https://a.example\\"; touch pwned; :\\"',
        "https://a.example/$(id)",
        "https://a.example/`id`",
        "https://a.example#frag",
        "https://a.example\\\\",
    ],
)
def test_load_rejects_a_cache_entry_unsafe_for_nix_conf(
    tmp_path: Path, key: str, entry: str
) -> None:
    # the action writes these into nix.conf through a double quoted script, and
    # an entry must not split, comment out, or break out of its line
    with pytest.raises(ConfigError, match=f"Rule file {key} entry"):
        load(_write(tmp_path, f'{key} = ["{entry}"]\n'))


def test_load_accepts_ordinary_cache_entries(tmp_path: Path) -> None:
    body = (
        'substituters = ["s3://bucket?region=eu-west-1&profile=ci",'
        ' "https://cache.example.org/sub"]\n'
        'trusted-public-keys = ["cache.example.org-1:AbC+/0=="]\n'
    )
    rules = load(_write(tmp_path, body))
    assert "s3://bucket?region=eu-west-1&profile=ci" in rules.substituters
    assert rules.trusted_public_keys == frozenset({"cache.example.org-1:AbC+/0=="})


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ('""', "must not be empty"),
        ('"/nixos"', "must be relative"),
        ('"nixos/../../flake"', "must stay within"),
    ],
)
def test_load_rejects_invalid_root(
    tmp_path: Path, value: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        load(_write(tmp_path, f"root = {value}\n"))


def test_load_substituters_default_to_nixos_cache(tmp_path: Path) -> None:
    # an omitted key still queries the official cache, so a path already on
    # cache.nixos.org is skipped without any rule file configuration
    rules = load(_write(tmp_path, ""))
    assert rules.substituters == frozenset({_NIXOS_CACHE})


def test_load_substituters_union_keeps_nixos_cache(tmp_path: Path) -> None:
    rules = load(_write(tmp_path, 'substituters = ["https://cache.ysun.co"]\n'))
    assert rules.substituters == frozenset({"https://cache.ysun.co", _NIXOS_CACHE})


def test_load_substituters_dedups_explicit_nixos_cache(tmp_path: Path) -> None:
    rules = load(
        _write(
            tmp_path,
            'substituters = ["https://cache.nixos.org", "https://cache.ysun.co"]\n',
        )
    )
    assert rules.substituters == frozenset({_NIXOS_CACHE, "https://cache.ysun.co"})


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "atelier.toml"
    path.write_text(body)
    return path


def test_prunable_excludes_groups_by_set_and_system() -> None:
    rules = Rules(
        systems=(),
        include=(),
        exclude=(
            "legacyPackages.*.verus",
            "legacyPackages.*.spotify",
            "legacyPackages.aarch64-darwin.bird3",  # specific system, prunable
            "legacyPackages.*.ripe-atlas-*",  # glob leaf, stays a post filter
            "legacyPackages.*.ocamlPackages.*",  # glob descendant, stays a post filter
            "nixosConfigurations.host",  # config set, hosts collect under "*"
        ),
    )
    assert prunable_excludes(rules) == {
        "legacyPackages": {
            "*": {"spotify": True, "verus": True},
            "aarch64-darwin": {"bird3": True},
        },
        "nixosConfigurations": {"*": {"host": True}},
    }


def test_prunable_excludes_config_hosts() -> None:
    rules = Rules(
        systems=(),
        include=(),
        exclude=(
            "nixosConfigurations.iso",
            "darwinConfigurations.laptop.**",
            "nixosConfigurations.cloud-*",  # glob host, stays a post filter
            "nixosConfigurations.iso.config",  # deeper than a host, prunes nothing
            "nixosConfigurations.**",  # whole set root, stays a post filter
        ),
    )
    assert prunable_excludes(rules) == {
        "nixosConfigurations": {"*": {"iso": True}},
        "darwinConfigurations": {"*": {"laptop": True}},
    }


def test_prunable_excludes_handles_nested_literals_and_trailing_globstar() -> None:
    rules = Rules(
        systems=(),
        include=(),
        exclude=(
            "legacyPackages.*.ocamlPackages.yocaml_unix",  # nested literal, prunable
            "legacyPackages.*.rocqPackages.**",  # drop the whole scope pre eval
            "legacyPackages.*.**",  # whole system root, stays a post filter
            "legacyPackages.**.x",  # mid path globstar, stays a post filter
        ),
    )
    assert prunable_excludes(rules) == {
        "legacyPackages": {
            "*": {"ocamlPackages": {"yocaml_unix": True}, "rocqPackages": True}
        }
    }


def test_prunable_excludes_parent_drop_beats_subtree() -> None:
    # dropping the parent already drops every descendant, so the parent rule
    # must win regardless of the order the two rules appear in
    deep = "legacyPackages.*.ocamlPackages.yocaml_unix"
    whole = "legacyPackages.*.ocamlPackages.**"
    want = {"legacyPackages": {"*": {"ocamlPackages": True}}}
    for exclude in ((deep, whole), (whole, deep)):
        rules = Rules(systems=(), include=(), exclude=exclude)
        assert prunable_excludes(rules) == want


def test_settings_default_to_empty() -> None:
    assert defaults().settings == ()


def test_load_settings_keeps_unset_fields_unset(tmp_path: Path) -> None:
    rules = load(
        _write(
            tmp_path,
            "[settings]\n"
            '"packages.*.*" = { reclaim = "off" }\n'
            '"packages.x86_64-linux.example" = { runner = "big-x64", reclaim = "holster" }\n'
            '"checks.*.*" = {}\n',
        )
    )
    assert rules.settings == (
        ("checks.*.*", Settings()),
        ("packages.*.*", Settings(reclaim=Reclaim.OFF)),
        (
            "packages.x86_64-linux.example",
            Settings(runner="big-x64", reclaim=Reclaim.HOLSTER),
        ),
    )


def test_load_settings_ignores_table_order(tmp_path: Path) -> None:
    lines = [
        '"packages.*.*" = { reclaim = "off" }\n',
        '"checks.*-linux.go-test" = { reclaim = "holster" }\n',
        '"checks.x86_64-linux.netlink" = { reclaim = "rampage" }\n',
    ]
    loaded = {
        load(_write(tmp_path, "[settings]\n" + "".join(order)))
        for order in permutations(lines)
    }
    assert len(loaded) == 1


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ('"a.*" = { reclaim = "nuke" }', "Setting a.* reclaim must be one of off, "),
        ('"a.*" = { reclaim = "Rampage" }', "reclaim must be one of"),
        ('"a.*" = { reclaim = 3 }', "reclaim must be one of"),
        ('"a.*" = { reclaim = false }', "reclaim must be one of"),
        ('"a.*" = { runner = "" }', "Setting a.* runner must not be empty"),
        ('"a.*" = { runner = "  " }', "runner must not be empty"),
        ('"a.*" = { runner = ["x", "y"] }', "Setting a.* runner must be a string"),
        ('"a.*" = { runners = "x" }', "Setting a.* has unknown field runners$"),
        ('"a.*" = { reclaim = "off", os = "linux", cpu = 4 }', "unknown field cpu, os"),
        ('"a.*" = "off"', "Setting a.* must be a table"),
        # unquoted, the dots nest tables instead of forming one pattern
        ('packages.x86_64-linux.a = { reclaim = "off" }', "quote the whole pattern"),
    ],
)
def test_load_rejects_invalid_settings(tmp_path: Path, entry: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load(_write(tmp_path, f"[settings]\n{entry}\n"))


def test_load_rejects_settings_that_are_not_a_table(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Settings must be a table"):
        load(_write(tmp_path, 'settings = ["packages.*.*"]\n'))


def _with(*pairs: tuple[str, Settings]) -> Rules:
    # deliberately unsorted, resolve must not depend on the order it is given
    return Rules(systems=(), include=(), exclude=(), settings=pairs)


_HELLO = "packages.x86_64-linux.hello"


def _settled(path: str, rules: Rules) -> Settings:
    settings, conflicts = resolve(path, rules)
    assert conflicts == ()
    return settings


def _conflicts(path: str, rules: Rules) -> tuple[str, ...]:
    _settings, conflicts = resolve(path, rules)
    assert conflicts
    return conflicts


def test_resolve_without_a_match_is_unset() -> None:
    rules = _with(("packages.aarch64-linux.*", Settings(reclaim=Reclaim.OFF)))
    assert _settled(_HELLO, rules) == Settings()


def test_resolve_star_spans_one_segment() -> None:
    rules = _with(("legacyPackages.*.*", Settings(reclaim=Reclaim.OFF)))
    assert _settled("legacyPackages.x86_64-linux.caddy", rules).reclaim == Reclaim.OFF
    assert _settled("legacyPackages.x86_64-linux.ocamlPackages.dune", rules) == Settings()


def test_resolve_globstar_spans_any_depth() -> None:
    rules = _with(("legacyPackages.*-linux.**", Settings(reclaim=Reclaim.HOLSTER)))
    for path in (
        "legacyPackages.x86_64-linux.caddy",
        "legacyPackages.aarch64-linux.rocqPackages_9_2.iris",
        "legacyPackages.x86_64-linux.a.b.c.d",
    ):
        assert _settled(path, rules).reclaim == Reclaim.HOLSTER
    assert _settled("legacyPackages.aarch64-darwin.caddy", rules) == Settings()


def test_resolve_overlapping_globs_may_agree() -> None:
    rules = _with(
        ("packages.*.*", Settings(reclaim=Reclaim.OFF)),
        ("packages.x86_64-linux.*", Settings(reclaim=Reclaim.OFF)),
        ("**", Settings(reclaim=Reclaim.OFF)),
    )
    assert _settled(_HELLO, rules) == Settings(reclaim=Reclaim.OFF)


def test_resolve_fields_independently_across_globs() -> None:
    rules = _with(
        ("packages.*.*", Settings(reclaim=Reclaim.CARVE)),
        ("packages.x86_64-linux.*", Settings(runner="big-x64")),
    )
    assert _settled(_HELLO, rules) == Settings(runner="big-x64", reclaim=Reclaim.CARVE)


def test_resolve_literal_overrides_globs_for_the_fields_it_sets() -> None:
    rules = _with(
        ("packages.*.*", Settings(runner="glob-runner", reclaim=Reclaim.CARVE)),
        ("packages.*.hello", Settings(reclaim=Reclaim.CLEAVE)),
        (_HELLO, Settings(reclaim=Reclaim.RAMPAGE)),
    )
    # the literal settles reclaim despite the disagreeing globs, and the runner
    # it leaves unset still comes from the glob
    assert _settled(_HELLO, rules) == Settings(
        runner="glob-runner", reclaim=Reclaim.RAMPAGE
    )


def test_resolve_literal_applies_to_its_exact_path_only() -> None:
    rules = _with((_HELLO, Settings(reclaim=Reclaim.OFF)))
    assert _settled(f"{_HELLO}2", rules) == Settings()
    assert _settled(f"{_HELLO}.nested", rules) == Settings()


def test_resolve_literal_does_not_settle_another_field() -> None:
    rules = _with(
        ("packages.*.*", Settings(runner="one")),
        ("packages.x86_64-linux.*", Settings(runner="two")),
        (_HELLO, Settings(reclaim=Reclaim.OFF)),
    )
    settings, conflicts = resolve(_HELLO, rules)
    assert [c.split(":")[0] for c in conflicts] == [f"Conflicting runner for {_HELLO}"]
    # the conflicting field stays unset, the literal's field still applies
    assert settings == Settings(reclaim=Reclaim.OFF)


def test_resolve_conflict_names_attribute_field_patterns_and_values() -> None:
    rules = _with(
        ("packages.x86_64-linux.*", Settings(reclaim=Reclaim.RAMPAGE)),
        ("packages.*.hello", Settings(reclaim=Reclaim.HOLSTER)),
        ("packages.*.*", Settings(reclaim=Reclaim.HOLSTER)),
    )
    expected = (
        "Conflicting reclaim for packages.x86_64-linux.hello: "
        "packages.*.* sets holster, packages.*.hello sets holster, "
        "packages.x86_64-linux.* sets rampage"
    )
    assert _conflicts(_HELLO, rules) == (expected,)


def test_resolve_reports_every_conflicting_field() -> None:
    rules = _with(
        ("packages.*.*", Settings(runner="one", reclaim=Reclaim.OFF)),
        ("packages.*.hello", Settings(runner="two", reclaim=Reclaim.CARVE)),
    )
    assert [line.split(":")[0] for line in _conflicts(_HELLO, rules)] == [
        f"Conflicting runner for {_HELLO}",
        f"Conflicting reclaim for {_HELLO}",
    ]


def test_resolve_is_independent_of_rule_order() -> None:
    agreeing = [
        ("packages.*.*", Settings(reclaim=Reclaim.CARVE)),
        ("packages.x86_64-linux.*", Settings(runner="big-x64")),
        (_HELLO, Settings(reclaim=Reclaim.OFF)),
        ("**", Settings(runner="big-x64")),
    ]
    assert {_settled(_HELLO, _with(*order)) for order in permutations(agreeing)} == {
        Settings(runner="big-x64", reclaim=Reclaim.OFF)
    }
    conflicting = [
        ("packages.*.*", Settings(reclaim=Reclaim.CARVE)),
        ("packages.*.hello", Settings(reclaim=Reclaim.OFF)),
        ("**", Settings(reclaim=Reclaim.RAMPAGE)),
    ]
    messages = {_conflicts(_HELLO, _with(*order)) for order in permutations(conflicting)}
    assert len(messages) == 1


def test_resolve_reads_a_quoted_or_glob_lookalike_literal() -> None:
    # a literal is the pattern naming the path segment for segment, which
    # covers quoting a name without a dot and a name holding glob characters
    star = "checks.x86_64-linux.integration-*"
    rules = _with(
        ("checks.*.*", Settings(reclaim=Reclaim.CARVE)),
        ("checks.*.integration-*", Settings(reclaim=Reclaim.CLEAVE)),
        (star, Settings(reclaim=Reclaim.RAMPAGE)),
        ('packages.x86_64-linux."hello"', Settings(reclaim=Reclaim.OFF)),
        ("packages.*.*", Settings(reclaim=Reclaim.HOLSTER)),
    )
    assert _settled(star, rules) == Settings(reclaim=Reclaim.RAMPAGE)
    assert _settled(_HELLO, rules) == Settings(reclaim=Reclaim.OFF)
    # the lookalike still acts as a glob for the attributes it matches
    expected = (
        "Conflicting reclaim for checks.x86_64-linux.integration-db: "
        "checks.*.* sets carve, checks.*.integration-* sets cleave, "
        "checks.x86_64-linux.integration-* sets rampage"
    )
    assert _conflicts("checks.x86_64-linux.integration-db", rules) == (expected,)


def test_resolve_literals_that_disagree_conflict() -> None:
    rules = _with(
        (_HELLO, Settings(reclaim=Reclaim.OFF)),
        ('packages.x86_64-linux."hello"', Settings(reclaim=Reclaim.CARVE)),
    )
    settings, conflicts = resolve(_HELLO, rules)
    assert settings == Settings()
    expected = (
        f"Conflicting reclaim for {_HELLO}: "
        'packages.x86_64-linux."hello" sets carve, '
        f"{_HELLO} sets off"
    )
    assert conflicts == (expected,)


def test_authorized_runners_empty_allows_nothing() -> None:
    assert authorized_runners("") == frozenset()
    assert authorized_runners("  \n") == frozenset()
    assert authorized_runners("{}") == frozenset()


def test_authorized_runners_pairs_each_label_with_its_system() -> None:
    allowed = authorized_runners(
        '{"x86_64-linux": ["big-x64", "huge-x64"], "aarch64-darwin": ["mac-xl"]}'
    )
    assert allowed == frozenset({
        ("x86_64-linux", "big-x64"),
        ("x86_64-linux", "huge-x64"),
        ("aarch64-darwin", "mac-xl"),
    })


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("x86_64-linux=big", "is not valid JSON"),
        ('["big-x64"]', "must be a JSON object"),
        ('{"riscv64-linux": ["big"]}', "unsupported system riscv64-linux"),
        ('{"x86_64-linux": "big-x64"}', "entry x86_64-linux must be a list"),
        ('{"x86_64-linux": [""]}', "label for x86_64-linux must not be empty"),
        ('{"x86_64-linux": [7]}', "label for x86_64-linux must be a string"),
    ],
)
def test_authorized_runners_rejects_malformed_values(text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        authorized_runners(text)


@pytest.mark.parametrize(
    ("pattern", "path", "below"),
    [
        ("packages.*.*", "packages.x86_64-linux", True),
        ("packages.*.*", "packages", True),
        ("packages.*.*", "packages.x86_64-linux.hello", False),
        ("legacyPackages.*.scope.*", "legacyPackages.x86_64-linux.scope", True),
        ("legacyPackages.*.scope.*", "legacyPackages.x86_64-linux.other", False),
        ("legacyPackages.*.**", "legacyPackages.x86_64-linux.a.b", True),
        ("checks.*.*", "packages.x86_64-linux", False),
        ("nixosConfigurations.*", "nixosConfigurations", True),
        ("formatter.*", "formatter.x86_64-linux", False),
    ],
)
def test_matches_below_finds_hidden_descendants(
    pattern: str, path: str, below: bool
) -> None:
    assert matches_below(pattern, path) is below


def test_exclude_drops_the_named_attribute_and_its_subtree() -> None:
    # a literal exclude is pruned before evaluation together with its subtree,
    # so the post filter must drop the same subtree whether or not it is pruned
    rules = Rules(
        systems=(),
        include=(),
        exclude=("legacyPackages.*.scope", "legacyPackages.*-linux.other"),
    )
    assert excluded("legacyPackages.x86_64-linux.scope", rules)
    assert excluded("legacyPackages.x86_64-linux.scope.member", rules)
    assert excluded("legacyPackages.aarch64-linux.other.deep.member", rules)
    assert not excluded("legacyPackages.x86_64-linux.scoped", rules)
    assert not excluded("legacyPackages.x86_64-linux", rules)
    assert not excluded("legacyPackages.aarch64-darwin.other.member", rules)


def test_pruned_and_filtered_excludes_agree() -> None:
    # every subtree pruning drops before evaluation is one the post filter
    # drops too, for each pattern shape prunable_excludes accepts
    excludes = (
        "legacyPackages.*.scope",
        "legacyPackages.x86_64-linux.pin.**",
        "legacyPackages.*.nested.leaf",
    )
    rules = Rules(systems=(), include=(), exclude=excludes)
    assert prunable_excludes(rules) == {
        "legacyPackages": {
            "*": {"scope": True, "nested": {"leaf": True}},
            "x86_64-linux": {"pin": True},
        }
    }
    for path in (
        "legacyPackages.x86_64-linux.scope.a",
        "legacyPackages.x86_64-linux.pin.a.b",
        "legacyPackages.aarch64-linux.nested.leaf.a",
    ):
        assert excluded(path, rules)
    assert not excluded("legacyPackages.x86_64-linux.nested.other", rules)


@pytest.mark.parametrize(
    ("path", "segments"),
    [
        ("packages.x86_64-linux.hello", ["packages", "x86_64-linux", "hello"]),
        ('nixosConfigurations."web.example.com"', ["nixosConfigurations", "web.example.com"]),
        ('a."b.c".d', ["a", "b.c", "d"]),
        ('a."b', ["a", "b"]),
        ("a..b", ["a", "", "b"]),
    ],
)
def test_split_path_reads_quoted_names_as_nix_does(
    path: str, segments: list[str]
) -> None:
    assert split_path(path) == segments


def test_join_path_round_trips_names_holding_dots() -> None:
    names = ["nixosConfigurations", "web.example.com"]
    assert join_path(names) == 'nixosConfigurations."web.example.com"'
    assert split_path(join_path(names)) == names
    assert join_path(["packages", "x86_64-linux", "hello"]) == "packages.x86_64-linux.hello"


def test_patterns_match_names_holding_dots() -> None:
    host = 'nixosConfigurations."web.example.com"'
    assert matches("nixosConfigurations.*", host)
    assert matches(host, host)
    assert matches('nixosConfigurations."web.*"', host)
    assert not matches("nixosConfigurations.web.*", host)
    rules = Rules(systems=(), include=(), exclude=(host,))
    assert excluded(host, rules)
    assert not excluded('nixosConfigurations."web.example.org"', rules)
    assert prunable_excludes(rules) == {
        "nixosConfigurations": {"*": {"web.example.com": True}}
    }


@pytest.mark.parametrize("label", [" big-x64", "big-x64\n", "big\tx64", "big\x00x64"])
def test_runner_labels_reject_whitespace_and_control_characters(
    tmp_path: Path, label: str
) -> None:
    with pytest.raises(ConfigError, match="surrounding whitespace or control"):
        authorized_runners(json.dumps({"x86_64-linux": [label]}))
    toml = json.dumps(label)
    with pytest.raises(ConfigError, match="surrounding whitespace or control"):
        load(_write(tmp_path, f'[settings]\n"packages.*.*" = {{ runner = {toml} }}\n'))


@pytest.mark.parametrize(
    ("path", "include", "exclude", "surfaces"),
    [
        # every spelling that drops all of a set's children drops its error
        ("checks.aarch64-linux", "checks.*.*", "checks.aarch64-linux.*", False),
        ("checks.aarch64-linux", "checks.*.*", "checks.*-linux.*", False),
        ("checks.aarch64-linux", "checks.*.*", "checks.aarch64-linux.**", False),
        ("checks.aarch64-linux", "checks.*.*", "checks.aarch64-linux.foo", True),
        # a literal tail the excludes drop leaves nothing hidden
        ("packages.aarch64-linux", "packages.*.hello", "packages.aarch64-linux.hello", False),
        ("packages.aarch64-linux", "packages.*.hello", "packages.x86_64-linux.hello", True),
        ("legacyPackages.aarch64-linux", "legacyPackages.*.scope.a", "legacyPackages.*.scope", False),
        ("legacyPackages.aarch64-linux.scope", "legacyPackages.*.**", "legacyPackages.*.scope.a", True),
        ("devShells.aarch64-linux", "packages.*.*", "devShells.*.*", False),
    ],
)
def test_surfaces_below_weighs_includes_against_excludes(
    path: str, include: str, exclude: str, surfaces: bool
) -> None:
    rules = Rules(systems=(), include=(include,), exclude=(exclude,))
    assert surfaces_below(path, rules) is surfaces


def test_surfaces_below_needs_every_include_covered() -> None:
    rules = Rules(
        systems=(),
        include=("packages.*.hello", "packages.*.other"),
        exclude=("packages.aarch64-linux.hello",),
    )
    assert surfaces_below("packages.aarch64-linux", rules)
