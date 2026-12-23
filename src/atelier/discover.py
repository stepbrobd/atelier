import json
import re
import sys
from collections.abc import Sequence
from dataclasses import asdict
from urllib.parse import parse_qsl, quote, urlsplit

from atelier import nix
from atelier.rules import (
    excluded,
    include_max_depth,
    included,
    matches,
    matches_below,
    prunable_excludes,
    resolve,
    split_path,
    surfaces_below,
)
from atelier.types import (
    CONFIG_SETS,
    DEFAULT_RECLAIM,
    DEFAULT_RUNNER,
    LEAF_SETS,
    MATRIX_CHUNK,
    PER_SYSTEM_SETS,
    RECLAIM_LEVELS,
    RUNNERS,
    Cell,
    Chunk,
    ConfigError,
    Job,
    Reclaim,
    Rules,
    Skipped,
)

_FLAKE_ID = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]*(?:/|$)")


def _warn(message: str) -> None:
    print(f"::warning::{message}", file=sys.stderr)


def _notice(message: str) -> None:
    print(f"::notice::{message}", file=sys.stderr)


def _flake_ref(flake: str, root: str) -> str:
    """Resolve `root` beneath a path, URL, or indirect flake reference."""
    if root == ".":
        return flake

    parsed = urlsplit(flake)
    # like nix, read a schemeless reference that opens with a flake id as
    # indirect, ref and rev included (nixpkgs/nixos-unstable). anything else
    # without a scheme is a path
    if not parsed.scheme and _FLAKE_ID.match(flake):
        flake = f"flake:{flake}"
        parsed = urlsplit(flake)
    if parsed.scheme:
        if any(
            name == "dir"
            for name, _value in parse_qsl(parsed.query, keep_blank_values=True)
        ):
            raise ValueError("Flake reference already contains a dir parameter")
        sep = "&" if "?" in flake else "?"
        return f"{flake}{sep}dir={quote(root, safe='/')}"
    return f"{flake.rstrip('/')}/{root}"


def _effective_systems(rules: Rules, enabled: Sequence[str]) -> list[str]:
    """Rule systems kept by the dispatch toggles and known to have a runner."""
    allowed = set(enabled) if enabled else None
    out: list[str] = []
    for system in rules.systems:
        if system not in RUNNERS:
            _warn(f"No runner mapping for system {system}, skipping")
            continue
        if allowed is None or system in allowed:
            out.append(system)
    return out


def _output_sets(rules: Rules) -> tuple[list[str], list[str], list[str]]:
    """Split the include globs' leading segments into per system, config, and leaf sets."""
    leading = sorted({split_path(pattern)[0] for pattern in rules.include})
    per_system = [s for s in leading if s in PER_SYSTEM_SETS]
    configs = [s for s in leading if s in CONFIG_SETS]
    leaves = [s for s in leading if s in LEAF_SETS]
    for output in leading:
        if (
            output not in PER_SYSTEM_SETS
            and output not in CONFIG_SETS
            and output not in LEAF_SETS
        ):
            _warn(f"Unknown output set {output} in include, skipping")
    return per_system, configs, leaves


def _selected(
    jobs: Sequence[Job], rules: Rules, effective: Sequence[str], only: str | None
) -> list[Job]:
    """Keep jobs on an effective system, included, not excluded, and unique.

    An error at an attribute set, such as a whole ``packages.<system>`` that
    fails to evaluate, hides every attribute below it. It is kept when an
    include could match below it something the excludes leave standing, so the
    failure surfaces instead of the set vanishing from the run.
    """
    allowed = set(effective)
    seen: set[tuple[str, str]] = set()
    out: list[Job] = []
    for job in jobs:
        # a config that fails to evaluate carries no system, keep it so it
        # still surfaces as a failure or skip rather than vanishing
        if job.system and job.system not in allowed:
            continue
        hides = job.error is not None
        if excluded(job.path, rules) or not (
            included(job.path, rules) or (hides and surfaces_below(job.path, rules))
        ):
            continue
        if only is not None and not (
            matches(only, job.path) or (hides and matches_below(only, job.path))
        ):
            continue
        key = (job.system, job.path)
        if key in seen:
            continue
        seen.add(key)
        out.append(job)
    return out


def _log_name(label: str) -> str:
    r"""
    An artifact safe upload name for build cell's log.

    A flake attribute can hold any character: quoted names carry slashes, dots, or
    unicode (e.g. ``checks.<sys>."a/b.c"`` or a freeform ``out.<sys>.a."b.c"``), and
    nested sets like ``legacyPackages`` go arbitrarily deep.

    GitHub artifact name forbids ``/ " : < > | * ? \`` and newlines.
    """
    return f"log-{quote(label, safe='')}"


def _cell(job: Job, runner: str, reclaim: Reclaim) -> Cell:
    return Cell(
        system=job.system,
        runner=runner,
        reclaim=reclaim,
        label=job.path,
        installable=job.installable,
        error=nix.clean_error(job.error or ""),
        log=_log_name(job.path),
    )


def _failure_cell(job: Job) -> Cell:
    # an eval failure cell only prints its error and never sets nix up. it
    # keeps the standard runner and reclaims nothing whatever settings match
    return _cell(job, RUNNERS.get(job.system, DEFAULT_RUNNER), Reclaim.OFF)


def _execution(
    job: Job,
    runner: str | None,
    reclaim: Reclaim | None,
    allowed: frozenset[tuple[str, str]],
) -> tuple[str, Reclaim]:
    """The runner and reclaim level of a buildable job from its resolved fields.

    An unset runner is the system's standard runner. Any other label must be
    authorized for the job's system. An unset reclaim is the system default on
    the standard runner and off on a custom one. Raises ``ConfigError`` naming
    every problem.
    """
    # a buildable job carries its derivation's system, which selection checked
    # against the effective systems, all of which have a runner. a missing
    # mapping is therefore a bug rather than a rule file mistake
    standard = RUNNERS[job.system]
    chosen = standard if runner is None else runner
    custom = chosen != standard
    problems: list[str] = []
    if custom and (job.system, chosen) not in allowed:
        problems.append(
            f"Runner {chosen} for {job.path} is not authorized for {job.system}, "
            f"list it under {job.system} in ATELIER_RUNNERS"
        )
    if reclaim is None:
        reclaim = Reclaim.OFF if custom else DEFAULT_RECLAIM[job.system]
    supported = RECLAIM_LEVELS[job.system]
    if reclaim not in supported:
        levels = ", ".join(sorted(level.value for level in supported))
        problems.append(
            f"Reclaim {reclaim} for {job.path} is not supported on {job.system}, "
            f"which supports {levels}"
        )
    if problems:
        raise ConfigError("\n".join(problems))
    return chosen, reclaim


def _build_cells(
    jobs: Sequence[Job],
    rules: Rules,
    allowed: frozenset[tuple[str, str]],
    standard_runners: bool,
    cached: Sequence[Job] = (),
) -> list[Cell]:
    """Build cells for buildable jobs, failing on any settings problem.

    Every job is checked before raising, and one run reports every problem. A
    conflicting field counts as unset while the job's other field is checked.
    `cached` jobs are checked the same way and build no cell, which reports a
    bad setting in the run that adds it rather than in whichever later run
    first needs to build the attribute.
    `standard_runners` drops resolved runners in favor of each system's
    standard runner, which keeps reclaim settings but changes the default of an
    unset reclaim to the standard runner's.
    """
    cells: list[Cell] = []
    problems: list[str] = []
    replaced = 0
    for job, builds in [*((j, True) for j in jobs), *((j, False) for j in cached)]:
        resolved, conflicts = resolve(job.path, rules)
        problems.extend(conflicts)
        runner = resolved.runner
        if standard_runners and runner is not None:
            if builds and runner != RUNNERS[job.system]:
                replaced += 1
            runner = None
        try:
            cell = _cell(job, *_execution(job, runner, resolved.reclaim, allowed))
        except ConfigError as err:
            problems.extend(str(err).splitlines())
            continue
        if builds:
            cells.append(cell)
    if problems:
        raise ConfigError("\n".join(sorted(problems)))
    if replaced:
        _notice(
            f"Custom runners are disabled for this run, {replaced} cell(s) "
            "build on their system's standard runner instead"
        )
    return cells


def _expected(job: Job) -> bool:
    """True when an eval error marks an attribute that is fine to skip.

    A host never is. It has one platform and exists to be deployed, so a host
    whose configuration fails to evaluate, on a broken or insecure dependency
    too, is a failure.
    """
    return split_path(job.path)[0] not in CONFIG_SETS and nix.is_skippable(
        job.error or ""
    )


def _skip(job: Job) -> Skipped:
    return Skipped(system=job.system, label=job.path, reason=nix.clean_error(job.error or ""))


def _cached_skip(job: Job) -> Skipped:
    return Skipped(
        system=job.system, label=job.path, reason="Already in the binary cache"
    )


def _chunks(cells: Sequence[Cell]) -> list[Chunk]:
    """Slice cells into <=256 groups, one reusable build call each."""
    groups = [cells[i : i + MATRIX_CHUNK] for i in range(0, len(cells), MATRIX_CHUNK)]
    return [
        Chunk(
            name="Build" if len(groups) == 1 else f"Build {index + 1}",
            cells=json.dumps({"include": [asdict(cell) for cell in group]}),
        )
        for index, group in enumerate(groups)
    ]


def discover(
    rules: Rules,
    enabled_systems: Sequence[str],
    only: str | None,
    workers: int,
    flake: str = ".",
    allowed: frozenset[tuple[str, str]] = frozenset(),
    standard_runners: bool = False,
) -> tuple[list[Chunk], list[Skipped]]:
    """Evaluate the flake and split discovered attrs into build chunks and skips.

    Successful and genuinely failing attrs become build cells (a failing cell
    reports the eval error). Attrs whose error denotes an expected unbuildable
    state become skipped checks. An attr already in a queried binary cache is
    skipped too, so no runner builds or re-pushes it. Manual excludes are dropped
    before either. ``rules.root`` points evaluation and every installable at the
    subdirectory holding flake.nix, so the flake need not sit at the checkout root.

    ``rules.settings`` apply to the buildable attrs alone, after selection.
    They choose a cell's runner and reclaim level, never which attrs build.
    `allowed` holds the ``(system, label)`` pairs a custom runner must match.
    Raises ``ConfigError`` when a buildable or cached attr's settings
    conflict, name an unauthorized runner, or name a reclaim level its system
    lacks.
    """
    effective = _effective_systems(rules, enabled_systems)
    per_system, configs, leaves = _output_sets(rules)
    if not effective or (not per_system and not configs and not leaves):
        return [], []

    eval_ref = _flake_ref(flake, rules.root)
    build_ref = _flake_ref(".", rules.root)
    objects = nix.evaluate(
        f"{eval_ref}#",
        effective,
        per_system,
        configs,
        leaves,
        workers,
        prunable_excludes(rules),
        rules.substituters,
        include_max_depth(rules),
    )
    jobs = [nix.to_job(obj, build_ref) for obj in objects]
    selected = _selected(jobs, rules, effective, only)

    failed = [job for job in selected if job.error is not None]
    # a cached attr evaluated fine. split it off the buildable ones so its outputs
    # are not rebuilt and re-pushed when a runner could only substitute them
    buildable = [job for job in selected if job.error is None and not job.cached]
    cached = [job for job in selected if job.error is None and job.cached]
    skipped = [job for job in failed if _expected(job)]
    genuine = [job for job in failed if not _expected(job)]

    # surface manual excludes as skipped checks, so the rule file's exclusions
    # are visible rather than silently dropped (one entry per exclude rule)
    excluded_skips = [
        Skipped(system="", label=pattern, reason="Excluded by rule")
        for pattern in rules.exclude
    ]

    # nix-eval-jobs workers report in completion order. sorting keeps each cell
    # in the same chunk, and its check under the same name, from run to run
    cells = sorted(
        [
            *_build_cells(buildable, rules, allowed, standard_runners, cached),
            *(_failure_cell(job) for job in genuine),
        ],
        key=lambda cell: (cell.label, cell.system),
    )
    skips = sorted(
        [
            *(_skip(job) for job in skipped),
            *(_cached_skip(job) for job in cached),
            *excluded_skips,
        ],
        key=lambda skip: (skip.label, skip.system),
    )
    return _chunks(cells), skips
