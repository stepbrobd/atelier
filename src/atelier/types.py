from dataclasses import dataclass
from enum import StrEnum
from typing import Final

# nix system to github hosted runner label
RUNNERS: Final[dict[str, str]] = {
    # pinned since ubuntu-latest moved to ubuntu-26.04, where apt's solver
    # times out on the purge list nothing-but-nix's rampage protocol removes
    "x86_64-linux": "ubuntu-24.04",
    "aarch64-linux": "ubuntu-24.04-arm",  # no ubuntu-latest-arm label exists
    "aarch64-darwin": "macos-latest",
}


class Reclaim(StrEnum):
    """How much disk space a build cell frees before Nix is installed."""

    OFF = "off"
    # nothing-but-nix hatchet protocols, linux only
    HOLSTER = "holster"
    CARVE = "carve"
    CLEAVE = "cleave"
    RAMPAGE = "rampage"
    # the composite action's own macos cleanup, darwin only
    PURGE = "purge"


_LINUX_RECLAIM: Final[frozenset[Reclaim]] = frozenset({
    Reclaim.OFF,
    Reclaim.HOLSTER,
    Reclaim.CARVE,
    Reclaim.CLEAVE,
    Reclaim.RAMPAGE,
})

# reclaim levels a system's runners support, keyed like RUNNERS
RECLAIM_LEVELS: Final[dict[str, frozenset[Reclaim]]] = {
    "x86_64-linux": _LINUX_RECLAIM,
    "aarch64-linux": _LINUX_RECLAIM,
    "aarch64-darwin": frozenset({Reclaim.OFF, Reclaim.PURGE}),
}

# reclaim level of a cell on its system's standard runner when no setting
# names one. a custom runner defaults to Reclaim.OFF instead, since the
# destructive levels assume a disposable github hosted image
DEFAULT_RECLAIM: Final[dict[str, Reclaim]] = {
    "x86_64-linux": Reclaim.RAMPAGE,
    "aarch64-linux": Reclaim.RAMPAGE,
    "aarch64-darwin": Reclaim.PURGE,
}

# runner for a cell whose system is unknown, e.g. a config that failed to
# evaluate so nix-eval-jobs produced no derivation and thus no system
# such a cell only prints the eval error, so any runner works
DEFAULT_RUNNER: Final[str] = "ubuntu-latest"

# applied when the rule file omits the corresponding key
DEFAULT_SYSTEMS: Final[tuple[str, ...]] = ("x86_64-linux",)
DEFAULT_INCLUDE: Final[tuple[str, ...]] = ("packages.*.*", "devShells.*.default")

# always queried for cache status, even when the rule file names no substituter,
# so a path already on the official cache is skipped without configuration
NIXOS_CACHE: Final[str] = "https://cache.nixos.org"

# output sets enumerated per system, addressed as <set>.<system>.<rest>
PER_SYSTEM_SETS: Final[frozenset[str]] = frozenset(
    {"packages", "legacyPackages", "checks", "devShells"}
)
# output sets addressed by host whose buildable derivation is a sub attribute
CONFIG_SETS: Final[frozenset[str]] = frozenset(
    {"nixosConfigurations", "darwinConfigurations"}
)
# output sets whose per system attribute is itself the derivation, addressed as
# <set>.<system> with nothing below it (the flake schema's formatter)
LEAF_SETS: Final[frozenset[str]] = frozenset({"formatter"})

# github caps a single matrix at 256 jobs, the matrix is chunked to stay under it
MATRIX_CHUNK: Final[int] = 256

# scope-internal attribute names that are never buildable derivations. the select
# expression drops these before recursing, so a re-exported nixpkgs package set
# (e.g. legacyPackages.<sys>.rocqPackages_9_2) does not drag nix-eval-jobs into
# the whole `lib`, the spliced package sets, or the scope's `pkgs`. function
# valued plumbing (callPackage, newScope, overrideScope, ...) and self
# referential aliases (marked recurseForDerivations = false) are dropped
# structurally by the select itself, so only the attrset valued plumbing that
# carries no such marker needs naming here. these names never collide with a real
# nixpkgs package. the root of packages, checks and devShells holds names the
# flake author chose, where a check called lib is plausible, and is exempt
SCOPE_DENYLIST: Final[tuple[str, ...]] = (
    "lib",
    "pkgs",
    "buildPackages",
    "targetPackages",
    "__splicedPackages",
    "__attrsFailEvaluation",
)

# hard ceiling on select-expression recursion depth. a `**` include glob is
# unbounded by design and recurses to this cap, which is also a backstop against
# a self-referential scope the recurseForDerivations = false check fails to catch
MAX_RECURSE_DEPTH: Final[int] = 12

# an eval error matching this denotes an expected unbuildable attribute
# (wrong platform, broken, unfree, insecure) which becomes a skipped check
# rather than a failure. a host in CONFIG_SETS fails regardless
# the phrases are the canonical nixpkgs check-meta rejections, not bare words,
# so an ordinary error that merely contains "broken" or "unsupported" is not
# misread as a skip and silently passed
SKIP_PATTERN: Final[str] = (
    r"refusing to evaluate"
    r"|is marked as broken"
    r"|is marked as insecure"
    r"|has an unfree license"
    r"|not available on the requested hostplatform"
    r"|is not supported on system"
    r"|known ?vulnerabilit"
    r"|may not be built"
)


class ConfigError(ValueError):
    """An invalid setting or runner authorization, one problem per line."""


@dataclass(frozen=True)
class Settings:
    """
    Execution settings of a build cell, ``None`` where nothing sets a field.

    One instance holds what a single ``[settings]`` pattern configures, another
    what every pattern matching an attribute resolves to. Settings choose where
    and how a cell runs, never whether an attribute is built.
    """

    # one opaque github actions runner label
    runner: str | None = None
    reclaim: Reclaim | None = None


@dataclass(frozen=True)
class Rules:
    """A parsed atelier rule file."""

    systems: tuple[str, ...]
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    # binary caches checked for an attribute's outputs before building it, a set
    # to collapse duplicates. `load` always folds in the official cache. an
    # attribute already in any of these is skipped rather than built and pushed
    substituters: frozenset[str] = frozenset()
    # substituter public keys
    trusted_public_keys: frozenset[str] = frozenset()
    # directory holding flake.nix relative to the evaluated checkout, "." when
    # the flake sits at the repository root. evaluation and every build cell's
    # installable are addressed through it, e.g. `./nixos#<attr>`
    root: str = "."
    # glob pattern and the settings it configures, sorted by pattern to make
    # rule files that differ only in table order compare equal
    settings: tuple[tuple[str, Settings], ...] = ()


@dataclass(frozen=True)
class Job:
    """
    One attribute surfaced by nix-eval-jobs.

    `path` is the full flake attribute, e.g. ``legacyPackages.x86_64-linux.caddy``,
    with a name holding a dot quoted, e.g. ``nixosConfigurations."web.example.com"``.
    `installable` is the buildable flake reference, empty when evaluation failed.
    `error` carries the eval error text, ``None`` on success.
    `cached` is true when every output is already in a queried binary cache, so a
    build runner would only substitute it; such an attribute is skipped.
    """

    path: str
    system: str
    installable: str
    error: str | None
    cached: bool = False


@dataclass(frozen=True)
class Cell:
    """
    A single build matrix cell, rendered as its own check run.

    `reclaim` is the level the composite action applies before installing Nix,
    ``off`` for an evaluation failure cell, which never sets Nix up.
    """

    system: str
    runner: str
    reclaim: Reclaim
    label: str
    installable: str
    error: str
    log: str


@dataclass(frozen=True)
class Skipped:
    """
    An attribute reported as a skipped check instead of being built.
    """

    system: str
    label: str
    reason: str


@dataclass(frozen=True)
class Chunk:
    """
    A slice of at most ``MATRIX_CHUNK`` cells for one reusable build call.

    `cells` is the json encoded ``{"include": [...]}`` consumed verbatim as the
    reusable workflow matrix.
    """

    name: str
    cells: str
