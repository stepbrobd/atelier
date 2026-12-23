import fnmatch
import json
import posixpath
import tomllib
from collections.abc import Sequence
from operator import itemgetter
from pathlib import Path
from typing import Any

from atelier.types import (
    CONFIG_SETS,
    DEFAULT_INCLUDE,
    DEFAULT_SYSTEMS,
    MAX_RECURSE_DEPTH,
    NIXOS_CACHE,
    PER_SYSTEM_SETS,
    RUNNERS,
    ConfigError,
    Reclaim,
    Rules,
    Settings,
)

_GLOB_CHARS = frozenset("*?[]")
_SETTING_FIELDS = frozenset({"runner", "reclaim"})
_KEYS = frozenset({
    "systems",
    "include",
    "exclude",
    "substituters",
    "trusted-public-keys",
    "root",
    "settings",
})
# characters a cache entry must not hold. the composite action writes these
# entries into nix.conf, where whitespace separates values and # starts a
# comment, through an installer that pastes them into a double quoted script
_CACHE_UNSAFE = frozenset('"\\`$#')


def _normalize_root(root: object) -> str:
    """Normalize a validated repository-relative flake directory."""
    if not isinstance(root, str):
        raise ConfigError("Rule file key root must be a string")
    if not root:
        raise ConfigError("Rule file key root must not be empty")
    if posixpath.isabs(root):
        raise ConfigError("Rule file key root must be relative to the repository")

    normalized = posixpath.normpath(root)
    if normalized == ".." or normalized.startswith("../"):
        raise ConfigError("Rule file key root must stay within the repository")
    return normalized


def _strings(data: dict[str, Any], key: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """A list of strings under `key`, or `default` when the key is absent."""
    if key not in data:
        return default
    value: object = data[key]
    message = f"Rule file key {key} must be a list of strings"
    # a bare string would otherwise iterate as its characters
    if not isinstance(value, list):
        raise ConfigError(message)
    strings: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ConfigError(message)
        strings.append(item)
    return tuple(strings)


def _caches(data: dict[str, Any], key: str) -> frozenset[str]:
    """Cache URLs or public keys under `key`, each safe to write into nix.conf."""
    entries = _strings(data, key, ())
    for entry in entries:
        if not entry or not entry.isprintable() or any(c.isspace() for c in entry):
            raise ConfigError(
                f"Rule file {key} entry {entry!r} must be non-empty and hold no "
                "whitespace or control characters"
            )
        if not _CACHE_UNSAFE.isdisjoint(entry):
            raise ConfigError(
                f"Rule file {key} entry {entry!r} must not contain any of "
                + " ".join(sorted(_CACHE_UNSAFE))
            )
    return frozenset(entries)


def _label(value: object, where: str) -> str:
    """Validate one opaque runner label."""
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a string")
    if not value.strip():
        raise ConfigError(f"{where} must not be empty")
    # an exact comparison authorizes a label, so stray whitespace would only
    # surface as a cell that never finds its runner
    if value != value.strip() or not value.isprintable():
        raise ConfigError(
            f"{where} must not have surrounding whitespace or control characters"
        )
    return value


def _reclaim(value: object, where: str) -> Reclaim:
    """Validate a reclaim level, compared case sensitively."""
    if isinstance(value, str) and value in Reclaim:
        return Reclaim(value)
    levels = ", ".join(level.value for level in Reclaim)
    raise ConfigError(f"{where} must be one of {levels}")


def _setting(pattern: str, entry: object) -> Settings:
    """Validate the settings one pattern configures.

    TOML has no null. An absent key is the only way to leave a field
    unspecified, and ``None`` never stands for an explicit value.
    """
    where = f"Setting {pattern}"
    if not isinstance(entry, dict):
        raise ConfigError(f"{where} must be a table")
    unknown = sorted(set(entry) - _SETTING_FIELDS)
    if unknown:
        # an unquoted dotted pattern parses as nested tables, which puts its
        # first segment here with the next segment as a field
        nested = any(isinstance(entry[name], dict) for name in unknown)
        hint = ", quote the whole pattern as one key" if nested else ""
        raise ConfigError(f"{where} has unknown field {', '.join(unknown)}{hint}")
    runner = entry.get("runner")
    reclaim = entry.get("reclaim")
    return Settings(
        runner=None if runner is None else _label(runner, f"{where} runner"),
        reclaim=None if reclaim is None else _reclaim(reclaim, f"{where} reclaim"),
    )


def _settings(table: object) -> tuple[tuple[str, Settings], ...]:
    """Validate the ``[settings]`` table into pattern and settings pairs."""
    if not isinstance(table, dict):
        raise ConfigError("Settings must be a table mapping a pattern to its settings")
    pairs = [(pattern, _setting(pattern, entry)) for pattern, entry in table.items()]
    return tuple(sorted(pairs, key=itemgetter(0)))


def _build(data: dict[str, Any]) -> Rules:
    """Build ``Rules`` from parsed toml, falling back to defaults for omitted keys.

    The official cache is always folded into ``substituters`` (a set, so a user
    who also lists it does not duplicate it), so cache-status checks work even
    when the rule file names no cache of its own. A system listed twice is
    kept once. Raises ``ConfigError`` on an unknown key, which is most often a
    misspelled one, and on a key of the wrong type or value.
    """
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise ConfigError(
            f"Rule file has unknown key {', '.join(unknown)}, "
            f"the keys are {', '.join(sorted(_KEYS))}"
        )
    return Rules(
        systems=tuple(dict.fromkeys(_strings(data, "systems", DEFAULT_SYSTEMS))),
        include=_strings(data, "include", DEFAULT_INCLUDE),
        exclude=_strings(data, "exclude", ()),
        substituters=_caches(data, "substituters") | {NIXOS_CACHE},
        trusted_public_keys=_caches(data, "trusted-public-keys"),
        root=_normalize_root(data.get("root", ".")),
        settings=_settings(data.get("settings", {})),
    )


def load(path: Path) -> Rules:
    """Read a rule file, falling back to defaults for any omitted key."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as err:
        raise ConfigError(f"Rule file {path} is not valid UTF-8: {err}") from None
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"Rule file {path} is not valid TOML: {err}") from None
    return _build(data)


def defaults() -> Rules:
    """The rules used when no rule file exists, every key at its built-in default.

    Identical to loading an empty rule file, so a missing ``atelier.toml`` and an
    empty one evaluate the same flake.
    """
    return _build({})


def split_path(path: str) -> list[str]:
    """Split a dotted attribute path or glob into its segments, as Nix does.

    A double quoted run belongs to one segment, which lets ``a."b.c"`` name the
    two segments ``a`` and ``b.c``. An unclosed quote runs to the end. Without
    quotes this is a plain split on dots.
    """
    segments: list[str] = []
    current: list[str] = []
    quoted = False
    for char in path:
        if char == '"':
            quoted = not quoted
        elif char == "." and not quoted:
            segments.append("".join(current))
            current = []
        else:
            current.append(char)
    segments.append("".join(current))
    return segments


def join_path(segments: Sequence[str]) -> str:
    """Join attribute names into a path, quoting each name that holds a dot.

    The result is the attribute's label and its installable fragment, which
    Nix and `split_path` both read back into the same names. A name holding a
    double quote has no such form.
    """
    return ".".join(f'"{name}"' if "." in name else name for name in segments)


def _match_segments(pat: list[str], seg: list[str]) -> bool:
    """Match a list of glob segments against a list of path segments.

    A bare ``*`` spans exactly one segment; a ``**`` spans zero or more whole
    segments (so the match backtracks over how many it absorbs). Within a single
    segment ``fnmatch`` metacharacters apply as usual.
    """
    if not pat:
        return not seg
    head, *rest = pat
    if head == "**":
        # ``**`` consumes zero segments here, or one and stays to absorb more
        return _match_segments(rest, seg) or (
            bool(seg) and _match_segments(pat, seg[1:])
        )
    return (
        bool(seg)
        and fnmatch.fnmatchcase(seg[0], head)
        and _match_segments(rest, seg[1:])
    )


def matches(pattern: str, path: str) -> bool:
    """Match a dotted glob against a flake attribute path.

    Matching is segment wise, so a bare ``*`` spans exactly one segment and a
    nested scope needs its own segment. Thus ``legacyPackages.*.*`` matches
    ``legacyPackages.x86_64-linux.caddy`` but not
    ``legacyPackages.x86_64-linux.ocamlPackages.dune``, which needs the explicit
    ``legacyPackages.*.ocamlPackages.*``. A ``**`` segment spans any depth, so
    ``legacyPackages.*.**`` matches a package at any nesting under a system.
    """
    return _match_segments(split_path(pattern), split_path(path))


def _tails(pat: list[str], seg: list[str]) -> list[list[str]]:
    """The pattern tails left once `pat` has matched every segment of `seg`.

    A tail is what the pattern still asks of the segments past `seg`. An empty
    tail means the pattern matches `seg` itself, and no tail at all means it
    matches neither `seg` nor anything below it. A ``**`` can stop at any
    point, which can leave several tails.
    """

    def skip(positions: set[int]) -> set[int]:
        # a ** may also match zero segments, so each one can be stepped over
        out: set[int] = set()
        stack = list(positions)
        while stack:
            pos = stack.pop()
            if pos not in out:
                out.add(pos)
                if pos < len(pat) and pat[pos] == "**":
                    stack.append(pos + 1)
        return out

    current = skip({0})
    for name in seg:
        advanced: set[int] = set()
        for pos in current:
            if pos < len(pat) and pat[pos] == "**":
                advanced.add(pos)
            elif pos < len(pat) and fnmatch.fnmatchcase(name, pat[pos]):
                advanced.add(pos + 1)
        current = skip(advanced)
    return [pat[pos:] for pos in sorted(current)]


def _spans_any_name(tail: list[str]) -> bool:
    """True when the tail matches every one-segment path."""
    names = [segment for segment in tail if segment != "**"]
    if not names:
        return bool(tail)
    return len(names) == 1 and set(names[0]) == {"*"}


def _literal(tail: list[str]) -> bool:
    return all(segment != "**" and _GLOB_CHARS.isdisjoint(segment) for segment in tail)


def matches_below(pattern: str, path: str) -> bool:
    """True when the glob can match some attribute path strictly below `path`."""
    return any(_tails(split_path(pattern), split_path(path)))


def surfaces_below(path: str, rules: Rules) -> bool:
    """True when an error at `path` hides an attribute the rules would build.

    An evaluation error at an attribute set hides every attribute under it. The
    error matters when an include can match below `path` by a tail the
    excludes leave standing. Excludes drop every child of `path` when one of
    them spans any single name past it, and they drop a literal tail they
    match. A tail they drop only together, spread over several globs, still
    counts as standing.
    """
    segments = split_path(path)
    if any(
        _spans_any_name(tail)
        for pattern in rules.exclude
        for tail in _tails(split_path(pattern), segments)
    ):
        return False
    return any(
        tail and not (_literal(tail) and excluded(join_path([*segments, *tail]), rules))
        for pattern in rules.include
        for tail in _tails(split_path(pattern), segments)
    )


def include_max_depth(rules: Rules) -> int:
    """Deepest attribute path the include globs can match, for the eval recursion.

    A ``**`` segment matches arbitrarily deep, so a pattern containing one raises
    the depth to the hard cap. Returns at least 1 so an empty include never asks
    for a zero or negative recursion budget.
    """
    best = 1
    for pattern in rules.include:
        segments = split_path(pattern)
        depth = MAX_RECURSE_DEPTH if "**" in segments else len(segments)
        best = max(best, depth)
    return min(best, MAX_RECURSE_DEPTH)


def included(path: str, rules: Rules) -> bool:
    """True when `path` matches any include glob."""
    return any(matches(pattern, path) for pattern in rules.include)


def excluded(path: str, rules: Rules) -> bool:
    """True when an exclude glob matches `path` or one of its ancestors.

    An exclude drops the attribute it names and everything below it, the same
    subtree pruning removes before evaluation for a literal exclude.
    """
    segments = split_path(path)
    return any(
        _match_segments(pattern, segments[:end])
        for pattern in map(split_path, rules.exclude)
        for end in range(1, len(segments) + 1)
    )


def _agree[T](
    path: str, name: str, ranks: Sequence[Sequence[tuple[str, T | None]]]
) -> tuple[T | None, str | None]:
    """One field's value for `path` and the conflict that blocks it, if any.

    `ranks` holds the matching patterns' values, literals before globs. The
    first rank that sets the field decides it, and every pattern in that rank
    must set the same value, as no pattern outranks another of its rank.
    """
    for rank in ranks:
        found = sorted(
            ((pattern, value) for pattern, value in rank if value is not None),
            key=itemgetter(0),
        )
        if len({value for _pattern, value in found}) > 1:
            detail = ", ".join(f"{pattern} sets {value}" for pattern, value in found)
            return None, f"Conflicting {name} for {path}: {detail}"
        if found:
            return found[0][1], None
    return None, None


def resolve(path: str, rules: Rules) -> tuple[Settings, tuple[str, ...]]:
    """Resolve the settings of a full attribute path, one field at a time.

    A pattern naming exactly `path`, segment for segment, is literal. Its
    fields override the globs that match, and a field it leaves unset falls to
    those globs, which must agree. The result depends on the set of matching
    patterns only, never on their order in the rule file. Returns the settings
    with every conflicting field unset, and one message per conflict.
    """
    segments = split_path(path)
    literals: list[tuple[str, Settings]] = []
    globs: list[tuple[str, Settings]] = []
    for pattern, setting in rules.settings:
        if split_path(pattern) == segments:
            literals.append((pattern, setting))
        elif matches(pattern, path):
            globs.append((pattern, setting))
    runner, runner_conflict = _agree(
        path,
        "runner",
        [[(p, s.runner) for p, s in rank] for rank in (literals, globs)],
    )
    reclaim, reclaim_conflict = _agree(
        path,
        "reclaim",
        [[(p, s.reclaim) for p, s in rank] for rank in (literals, globs)],
    )
    conflicts = tuple(
        c for c in (runner_conflict, reclaim_conflict) if c is not None
    )
    return Settings(runner=runner, reclaim=reclaim), conflicts


def authorized_runners(text: str) -> frozenset[tuple[str, str]]:
    """Parse the custom runner labels trusted configuration allows per system.

    `text` is a JSON object mapping a system to a list of runner labels, as
    held by the ``ATELIER_RUNNERS`` repository variable. Empty text authorizes
    nothing. The result holds one ``(system, label)`` pair per allowed label,
    which keeps a label allowed for one system off every other system.
    """
    if not text.strip():
        return frozenset()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise ConfigError(f"ATELIER_RUNNERS is not valid JSON: {err}") from None
    if not isinstance(data, dict):
        raise ConfigError(
            "ATELIER_RUNNERS must be a JSON object mapping a system to a list of labels"
        )
    pairs: set[tuple[str, str]] = set()
    for system, labels in data.items():
        if system not in RUNNERS:
            raise ConfigError(f"ATELIER_RUNNERS names unsupported system {system}")
        if not isinstance(labels, list):
            raise ConfigError(f"ATELIER_RUNNERS entry {system} must be a list of labels")
        where = f"ATELIER_RUNNERS label for {system}"
        pairs.update((system, _label(label, where)) for label in labels)
    return frozenset(pairs)


def prunable_excludes(rules: Rules) -> dict[str, dict[str, dict[str, Any]]]:
    """Exclude trees droppable before evaluation, grouped by set then system.

    Handles ``<set>.<sys>.<path...>`` excludes where ``<sys>`` is ``*`` (all
    systems) or a literal system and every path segment is literal (no glob
    metacharacters), at any depth, with or without a trailing ``**``. Dropping
    the named attribute removes exactly the subtree ``excluded`` drops after
    evaluation, which covers the attribute and everything below it. The select
    expression ``removeAttrs`` the marked names while it recurses, and
    nix-eval-jobs never forces, fetches, or builds an excluded attribute. Any
    other glob stays a post-eval filter.

    A literal config host (``<set>.<host>``), optionally followed by ``**``,
    is stored in the ``"*"`` tree because hosts have no system dimension. Other
    config patterns remain filters applied after evaluation.

    Shape: ``{set: {("*" | system): tree}}`` where a tree maps an attribute name
    to ``True`` (drop it and everything below) or to a subtree to descend into.
    ``True`` wins over a subtree when rules overlap, since dropping the parent
    already drops every descendant.
    """
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for pattern in rules.exclude:
        parts = split_path(pattern)
        if parts[0] in CONFIG_SETS:
            path = parts[1:]
            if path and path[-1] == "**":
                path = path[:-1]
            if len(path) == 1 and _GLOB_CHARS.isdisjoint(path[0]):
                out.setdefault(parts[0], {}).setdefault("*", {})[path[0]] = True
            continue
        if len(parts) < 3 or parts[0] not in PER_SYSTEM_SETS:
            continue
        system = parts[1]
        if system != "*" and not _GLOB_CHARS.isdisjoint(system):
            continue
        path = parts[2:]
        # a trailing ** means drop the parent attrset wholesale
        # a bare "<set>.<sys>.**" is left to the post filter, dropping the whole
        # system root would mean not rooting it at all
        if path[-1] == "**":
            path = path[:-1]
        if not path or any(not _GLOB_CHARS.isdisjoint(seg) for seg in path):
            continue
        node = out.setdefault(parts[0], {}).setdefault(system, {})
        for seg in path[:-1]:
            nxt = node.get(seg)
            if nxt is True:
                # an ancestor is already dropped, the deeper rule is redundant
                break
            if not isinstance(nxt, dict):
                nxt = node[seg] = {}
            node = nxt
        else:
            node[path[-1]] = True
    return out
