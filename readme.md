# Atelier

<!-- deno-fmt-ignore -->
> [!Caution]
> Be careful if you want to use Atelier in private repositories (it can get expensive very quickly)!
> See [GitHub Actions pricing page](https://docs.github.com/en/billing/concepts/product-billing/github-actions) for details.

<img width="282" height="272" alt="Image" src="https://github.com/user-attachments/assets/f73ea161-e210-4b5e-9f37-12c03885be39" />

<img width="6144" height="3444" alt="Image" src="https://github.com/user-attachments/assets/e5f3f063-a32f-4b39-a356-098fbf7f1632" />

The real CI for Nix, now on GitHub Actions!

Inspired by [nixpkgs-review-gha](https://github.com/Defelo/nixpkgs-review-gha)
and [garnix](https://github.com/garnix-io/garnix-ci) (RIP).

The `atelier` name is stolen from
[とんがり帽子のアトリエ](https://tongari-anime.com)'s English localization
(great manga/anime btw, I caught up with the manga in a little less than a week,
that's how good it is).

Atelier evaluates a flake and fans out one native build per derivation, each
surfaced as its own check run with live logs, across GitHub Actions runners
(GitHub-hosted unless you authorize others). An optional rule file
`atelier.toml` at the repo root selects what to build with dotted glob patterns
(similar to garnix, rip) matched against the full flake attribute path. With no
rule file, the built-in defaults apply.

See check status in [my config repo](https://github.com/stepbrobd/inc) (push
target is secretless [niks3](https://github.com/Mic92/niks3) with GHA OIDC),
click on the green/yellow/red dot/cross associated with commits.

<img width="625" height="444" alt="Image" src="https://github.com/user-attachments/assets/c516818a-68ad-4b7c-9322-553a5585e6ba" />

Known limitations:

- It is recommended that all users set up a cache endpoint, or all builds will
  be lost
- Matrix jobs are independent, duplicate builds are expected. See more
  [here](https://github.com/stepbrobd/atelier/issues/1)
- PRs opened with a workflow's `GITHUB_TOKEN`, as the `github-actions` bot opens
  them, will not trigger a build. See example
  [here](https://github.com/stepbrobd/inc/pull/200/checks). A GitHub App
  installation token or a personal access token does trigger one. Note that you
  can invoke the action within automated jobs like
  [this](https://github.com/stepbrobd/inc/blob/e4e29f450f9614820aa1ee4cff9e18d1f13e9232/.github/workflows/bump.yaml#L146-L151)
  but the check status will only be associated with the commit, not the PR.
  However dependabot created PRs
  [will work](https://github.com/stepbrobd/inc/pull/201/checks)
- If you have niks3 as cache push target, consider adding
  `https://cache.ysun.co` to the substituters list, see reasonings
  [here](https://github.com/stepbrobd/atelier/issues/3#issuecomment-4591554271)

## Rule file

`atelier.toml` is itself optional, as are all of its keys. A missing rule file
(or an omitted key) falls back to the defaults below, so a repository with no
`atelier.toml` at all builds the defaults. Any other key is an error, which
catches a misspelled one before it silently builds the wrong set.

| key                   | type            | default                                   | meaning                                                  |
| --------------------- | --------------- | ----------------------------------------- | -------------------------------------------------------- |
| `systems`             | list of strings | `["x86_64-linux"]`                        | systems to evaluate and build for                        |
| `include`             | list of globs   | `["packages.*.*", "devShells.*.default"]` | attributes to build                                      |
| `exclude`             | list of globs   | `[]`                                      | attributes to drop (exclude beats include)               |
| `substituters`        | list of strings | `[]`                                      | extra caches checked before building                     |
| `trusted-public-keys` | list of strings | `[]`                                      | public keys for `substituters`                           |
| `root`                | string          | `"."`                                     | directory holding `flake.nix`, relative to the repo root |
| `settings`            | table of globs  | `{}`                                      | runner and disk reclaim per attribute, see below         |

### Flake in a repository subdirectory

If `flake.nix` does not sit at the repository root (say it lives in `nixos/`),
set `root` in an `atelier.toml` at the repository root:

```toml
root = "nixos"
```

Evaluation and every build cell then address the flake through that subdirectory
(installables become `./nixos#<attr>`), while the rule file itself stays at the
repository root. `root` must be a non-empty relative path that stays within the
checkout. A trailing slash and a `./` prefix are normalized away. A flake inside
a Git repository only sees files tracked by Git, so the subdirectory's contents
must be committed.

### Skipping cached builds

Before building, atelier checks each attribute's outputs against `substituters`
(the official cache `https://cache.nixos.org` is always added, deduplicated). An
attribute already present in any of them is reported as a skipped check
`Already in the binary cache` rather than built, so no runner is spun up to
rebuild and re-push a path the cache already holds. Only outputs available from
a shared cache are skipped. A path present solely on the eval runner still
builds, since another runner could not substitute it.

### Supported systems

Only three systems are supported, each mapped to a GitHub-hosted runner and a
default reclaim level. A system listed in `systems` that is not one of these is
skipped with a warning. [Execution settings](#execution-settings) can change
both per attribute.

| system           | runner             | reclaim   |
| ---------------- | ------------------ | --------- |
| `x86_64-linux`   | `ubuntu-24.04`     | `rampage` |
| `aarch64-linux`  | `ubuntu-24.04-arm` | `rampage` |
| `aarch64-darwin` | `macos-latest`     | `purge`   |

### Matching

Matching is dot-segmented with fnmatch per segment. A bare `*` spans exactly one
segment, and a nested scope needs its own segment. Thus `legacyPackages.*.*`
matches `legacyPackages.x86_64-linux.caddy` but not
`legacyPackages.x86_64-linux.ocamlPackages.dune`, which needs the explicit
`legacyPackages.*.ocamlPackages.*`.

A `**` segment spans any number of segments, zero included, e.g.
`legacyPackages.*.**` matches every attribute under a system at any nesting
depth, and `legacyPackages.*.ocamlPackages.**` matches the scope itself and
everything below it. Evaluation stops 12 segments deep, which bounds what `**`
can reach. `**` spans segments only when it is a whole segment. Inside a segment
it degrades to fnmatch's `*` and stops at the next dot, i.e. `foo**` is
equivalent to `foo*`.

`packages`, `legacyPackages`, `checks` and `devShells` are addressed per system
as `<set>.<system>.<rest>`. `nixosConfigurations` and `darwinConfigurations` are
addressed by host as `<set>.<host>` and built through their
`config.system.build.toplevel`. `formatter` is the derivation itself per system,
addressed as `formatter.<system>`.

An attribute name holding a dot is quoted the way Nix quotes it, as in
`nixosConfigurations."web.example.com"`. Patterns use the same form, and so do
check names and installables. A quoted segment can still hold glob characters,
as in `nixosConfigurations."web.*"`. TOML's single quoted strings keep the
double quotes intact, as in
`exclude = ['nixosConfigurations."web.example.com"']`.

An exclude drops the attribute it matches together with everything below it,
which means `legacyPackages.*.rocqPackages` and
`legacyPackages.*.rocqPackages.**` both drop the whole scope. An exclude whose
system segment is `*` or literal and whose remaining segments are literal, with
or without a trailing `**`, is removed from the scope before evaluation. The
attribute is then never evaluated, fetched, or built, and its evaluation error,
if any, never shows up. Every other exclude, including a bare
`<set>.<system>.**`, is applied after evaluation, which drops the attribute from
the build matrix but still evaluates it. Broken and unsupported-platform
attributes are detected from their eval error and reported as a skipped check
rather than a build failure. A NixOS or nix-darwin host is the exception: it
fails whatever its error, since a host that cannot evaluate cannot be deployed.
Exclude a host to stop building it. An attribute set that fails to evaluate as a
whole, such as a broken `packages.<system>`, becomes a failure cell named after
the set whenever an include could select something inside it that no exclude
drops. Each exclude pattern is reported as its own skipped check,
`Excluded by rule`. A pull request from another repository posts no skipped
checks, since its token cannot write them.

### Example

```toml
# caches checked before building; an attr already in one is skipped, not rebuilt
# https://cache.nixos.org is always checked, so listing only your own is enough
substituters = ["https://cache.example.org"]
trusted-public-keys = ["cache.example.org-1:<key-content>"]

# systems to evaluate and build for; omit to default to ["x86_64-linux"]
systems = ["x86_64-linux", "aarch64-linux", "aarch64-darwin"]

# include selects, exclude removes, exclude wins
# omit include to default to ["packages.*.*", "devShells.*.default"]
include = [
  "legacyPackages.*.*",               # top level packages
  "legacyPackages.*.ocamlPackages.*", # a nested scope
  "devShells.*.default",
  "formatter.*",                      # the formatter derivation per system
  "nixosConfigurations.*",            # built via config.system.build.toplevel
  "darwinConfigurations.*",           # built via config.system.build.toplevel
]

exclude = [
  "legacyPackages.*.spotify",          # unfree
  "legacyPackages.*.rocqPackages.**",  # a scope and everything below it
]
```

### Execution settings

The optional `[settings]` table maps attribute globs, matched like `include` and
`exclude` against the full attribute path, to how a build cell runs. Quote every
pattern as one key, since TOML reads unquoted dots as nested tables.

```toml
[settings]
"packages.*.*" = { reclaim = "off" }
"legacyPackages.*-linux.**" = { reclaim = "holster" }
"checks.*-linux.go-test" = { reclaim = "holster" }
"checks.x86_64-linux.integration-*" = { reclaim = "rampage" }
"packages.x86_64-linux.example" = { runner = "blacksmith-4vcpu-ubuntu-2404", reclaim = "off" }
```

| field     | type   | default                                                       |
| --------- | ------ | ------------------------------------------------------------- |
| `runner`  | string | the system's standard runner                                  |
| `reclaim` | level  | the system's level on its standard runner, `off` on any other |

Settings decide where and how a cell runs, never what builds. Inclusion,
exclusion, pruning before evaluation, deduplication, cache skips, the `attr` and
system inputs and skipped checks behave exactly as without them. Settings apply
to attributes that evaluated, were selected and are not cached. A cached
attribute's settings are checked all the same, which reports a bad one in the
change that adds it. An evaluation failure cell only reports the error, on its
system's standard runner, or on `ubuntu-latest` for a host whose evaluation
failed before it named a system.

Each field resolves on its own, which lets one pattern set the runner and
another the reclaim level of the same attribute:

1. A pattern naming the attribute exactly, segment for segment, is literal. A
   field it sets wins over every glob. Quoting a name that needs no quotes, or
   spelling out glob characters the name itself holds, still names it exactly.
2. Otherwise every matching glob that sets the field must set the same value.
   Globs carry no precedence among themselves: make overlapping globs agree, or
   settle the attribute with a literal. A `**` segment also matches zero
   segments, which means `legacyPackages.*.*.**` matches the top level
   `legacyPackages.x86_64-linux.caddy` as well as every nested attribute.
3. A field nothing sets takes its default from the table above.

The order of the table in the file never matters. Discovery fails before
dispatching any build, and Gate with it, when:

- a setting has an unknown field, a wrong type, an unknown level, or a runner
  label that is empty or has surrounding whitespace
- globs, or literals spelled two ways, disagree on a field
- the attribute's system lacks the level
- the runner is not authorized

A malformed setting stops discovery at the first one and names its pattern.
Every other problem is reported in the same run, each as its own error
annotation naming the attribute and the field, plus each pattern and value for a
conflict. An attribute skipped for its evaluation error has no settings to
check.

#### Reclaim levels

| level     | systems | effect                                                                          |
| --------- | ------- | ------------------------------------------------------------------------------- |
| `off`     | all     | no cleanup                                                                      |
| `holster` | Linux   | nothing-but-nix holster, prepares `/nix` from free space without purging        |
| `carve`   | Linux   | nothing-but-nix carve                                                           |
| `cleave`  | Linux   | nothing-but-nix cleave                                                          |
| `rampage` | Linux   | nothing-but-nix rampage, the default on the standard Linux runners              |
| `purge`   | Darwin  | removes Xcode, simulators, toolchains and caches, the default on `macos-latest` |

The Linux levels are
[nothing-but-nix](https://github.com/wimpysworld/nothing-but-nix)'s hatchet
protocols, run to completion before Nix is installed. `purge` is Atelier's own
macOS cleanup, which keeps deleting in the background while the build runs. A
Linux level on Darwin and `purge` on Linux are rejected. Discovery never
reclaims. The composite action checks the level once more and fails the cell on
any other value, which keeps an unknown value from ever reaching
nothing-but-nix. Calling the action directly requires its `reclaim` input set to
one of these levels. The input used to be a boolean: `true` becomes `rampage` on
Linux and `purge` on macOS, and `false` becomes `off`.

#### Custom runners

`runner` names one GitHub Actions runner label, used verbatim as the cell's
`runs-on`. Atelier knows nothing about the provider behind it. Any label other
than the system's standard runner must be authorized for that system by the
`ATELIER_RUNNERS` repository or organization variable (**Settings -> Secrets and
variables -> Actions -> Variables**), a JSON object mapping a system to its
labels:

```json
{ "x86_64-linux": ["blacksmith-4vcpu-ubuntu-2404"] }
```

`atelier.toml` comes from the commit under test, and any pull request can edit
it. A pull request cannot change the variable, which keeps the rule file from
routing a cell to a label nobody authorized. Authorization is per system: once a
label is listed for a system, a pull request's rule file can route any attribute
of that system to it. A label authorized for one system never carries another
system's cells, and the composite action fails a cell whose runner OS and
architecture do not match its system. An `ATELIER_RUNNERS` that is not valid
fails discovery on every run, whether or not a setting names a runner.

The variable limits where Atelier routes cells, not who reaches a runner. A pull
request that edits the calling workflow can name any label in its own `runs-on`.
Guard a runner with its runner group's repository access and with approval for
workflows from fork pull requests.

Atelier builds every cell of a pull request from another repository on its
system's standard runner, ignoring `runner` settings, and prints a notice with
the number of cells moved. So does a pull request whose head repository was
deleted. An explicit `reclaim` still applies there, and an unset one takes the
standard runner's default.

Before authorizing a label, check that its runners meet these requirements:

- One fresh machine per job. Atelier does not support persistent self-hosted
  runners. Setup changes a kernel sysctl, the destructive levels delete
  preinstalled software, `/etc/nix/nix.conf` receives the job's GitHub token,
  cache tools land in the user profile, and a shared Nix store would let a later
  job push paths an earlier job left behind. Every job also needs a Nix daemon
  of its own, since setup resets the one spool where the post-build hook records
  built paths.
- What the GitHub-hosted images provide: passwordless `sudo`, `bash`, `python3`
  3.12 or newer, systemd on Linux, and no preinstalled `/nix`. Every Linux level
  other than `off` runs nothing-but-nix, which fails on an image other than
  Ubuntu and skips itself without loop devices. A custom runner therefore
  defaults to `off`. Set a destructive level only where the image is discarded
  after the job.
- Access from your repository through the runner's group. Atelier cannot check
  this, and a cell whose label no runner serves waits in the queue until
  GitHub's 24 hour limit cancels it.
- Trust in the operator, who sees what the cell sees: the checkout, the job's
  `GITHUB_TOKEN`, the OIDC tokens the cell can mint, and the cache secrets you
  map.

## Binary cache

Builds optionally push their results to a binary cache so later runs (and your
machines) pull instead of rebuild. Configure one under **Settings -> Secrets and
variables -> Actions** with repository **variables** and **secrets**. Atelier
supports Attic, Cachix, and niks3, and pushes to every backend you configure.

Attic:

| name           | kind     | value                 |
| -------------- | -------- | --------------------- |
| `ATTIC_SERVER` | variable | attic server endpoint |
| `ATTIC_CACHE`  | variable | cache name            |
| `ATTIC_TOKEN`  | secret   | push token            |

Cachix:

| name                 | kind     | value                  |
| -------------------- | -------- | ---------------------- |
| `CACHIX_CACHE`       | variable | cache name             |
| `CACHIX_AUTH_TOKEN`  | secret   | auth token             |
| `CACHIX_SIGNING_KEY` | secret   | signing key (optional) |

niks3:

| name           | kind     | value                                       |
| -------------- | -------- | ------------------------------------------- |
| `NIKS3_SERVER` | variable | niks3 server URL                            |
| `NIKS3_TOKEN`  | secret   | bearer token (optional, enables token auth) |

niks3 authenticates with GitHub Actions OIDC by default: set only `NIKS3_SERVER`
to an `https://` URL. For OIDC the niks3 server must have a GitHub OIDC provider
whose bound claims admit your repository. Setting the `NIKS3_TOKEN` secret
instead switches to that static token. Unlike Attic and Cachix, niks3 has no
separate cache name, as the server URL identifies the cache. A runner without
`niks3` installs it from `github:stepbrobd/inc#niks3`.

The calling workflow must grant `id-token: write` whatever backend you use, or
none. Atelier's build jobs request it for niks3, and GitHub rejects a caller
that withholds it (see the example below).

Once a backend is configured, every run pushes, pull request runs included,
unless the caller sets `push: false`. A run for a pull request from another
repository never pushes. Caching is best-effort: a failed or stalled push to any
backend is logged as a warning and never fails the build.

Uploads start while the build runs: a post-build hook records every locally
built store path, and a background uploader pushes them to every configured
backend as they appear. After the build, a final drain re-pushes the full set
plus the finished outputs' closure, so substituted dependencies missing from
your cache still land there. A failed build pushes the paths it built before
failing, and a cancelled or timed-out run keeps whatever was uploaded before the
kill. A newer push to a pull request cancels its run in progress. Other runs on
the same ref wait for the one in progress instead, which lets a default branch
commit finish its builds and its push, and GitHub keeps only the newest waiting
run.

## Use it in your repo

Atelier runs against whatever repository calls it. `actions/checkout` inside the
reusable workflow checks out the **caller**, so `--flake .` evaluates your flake
and every check run lands on your commit. When `root` is set, the same checkout
is addressed through that subdirectory. The atelier tool itself is fetched from
the published flake, so your flake stays entirely your own.

### Call the reusable workflow (recommended)

Add a thin workflow that calls atelier, optionally with an `atelier.toml` at
your repository root to customize what is built. Without one, the built-in
defaults apply:

```yaml
# .github/workflows/ci.yaml
name: CI
on:
  push:
    # what's your branch name?
    branches: [main]
  pull_request:
  workflow_dispatch:

permissions:
  # required:
  contents: read

  # required:
  # so skipped-attribute checks can be posted
  checks: write

  # required:
  # atelier's build jobs request it for niks3 OIDC pushes, and GitHub
  # rejects a caller that does not grant it, whatever backend you use
  id-token: write

jobs:
  Atelier:
    # even though in this example we are using `@master`
    # you should carefully audit this code base and pin the action to a full commit SHA
    uses: stepbrobd/atelier/.github/workflows/discover.yaml@master

    # uncomment the ones your cache backend needs:
    # without a backend nothing is pushed, and only attributes already on
    # the rule file's substituters are skipped, so list your cache there too

    # secrets:
    #   ATTIC_TOKEN: ${{ secrets.ATTIC_TOKEN }}
    #   CACHIX_AUTH_TOKEN: ${{ secrets.CACHIX_AUTH_TOKEN }}
    #   CACHIX_SIGNING_KEY: ${{ secrets.CACHIX_SIGNING_KEY }}
    #   NIKS3_TOKEN: ${{ secrets.NIKS3_TOKEN }}
```

Map only the cache secrets you use. `secrets: inherit` is a tempting shortcut,
but GitHub forwards inherited secrets only when the caller is in the **same
organization or enterprise** as atelier. Across accounts it silently passes
nothing, which makes an explicit map the portable choice. Configuration
**variables** (`vars.ATTIC_CACHE` and friends) need no passing: GitHub resolves
`vars` against _your_ repository automatically, and your cache name and the
pushes stay yours. Pin `@master` to track the latest, or a tag/SHA (support
added by [@JuneStepp](https://github.com/JuneStepp) in
[stepbrobd/atelier#15](https://github.com/stepbrobd/atelier/pull/15)) to pin a
version. By default the workflows run the atelier tool from their own commit.
Pointing `tool`, `repository` or `ref` at a release older than the workflows
fails discovery or every build cell. Make `Gate` the single required status in
branch protection: it stays green whether the matrix is empty, every build
passes, or attributes are skipped.

### Workflow inputs

Besides the installer, hook and push inputs below, `discover.yaml` takes:

| input                                             | type    | default        | meaning                                                                   |
| ------------------------------------------------- | ------- | -------------- | ------------------------------------------------------------------------- |
| `rules`                                           | string  | `atelier.toml` | rule file path                                                            |
| `x86_64-linux`, `aarch64-linux`, `aarch64-darwin` | boolean | `true`         | `false` drops the system from the rule file's `systems`, `true` adds none |
| `attr`                                            | string  | `""`           | build only the attributes matching this glob, empty builds them all       |
| `push`                                            | boolean | `true`         | push build results to the configured caches                               |
| `workers`                                         | number  | `2`            | nix-eval-jobs workers, each of which may use about 4 GiB of memory        |
| `tool`                                            | string  | `""`           | flake reference of the atelier tool, empty runs the workflow's commit     |
| `repository`, `ref`                               | string  | `""`           | run the tool from `github:<repository>/<ref>` instead                     |

`repository` and `ref` default to `stepbrobd/atelier` and `master` once either
is set, and `tool` wins over both.

## Custom Nix installer

By default Atelier installs upstream Nix with `nixos/nix-installer-action`. Two
optional inputs change that without forking:

| input             | type   | default | meaning                                                             |
| ----------------- | ------ | ------- | ------------------------------------------------------------------- |
| `install-command` | string | `""`    | Shell command that installs Nix, when set it replaces the installer |
| `extra-conf`      | string | `""`    | Extra `nix.conf` lines appended after Atelier's required settings   |

Atelier separates installing Nix from configuring it. Whichever installer runs,
Atelier applies its own required `nix.conf` afterwards, then appends your
`extra-conf` last:

- the GitHub access token and `experimental-features = nix-command flakes`
- `accept-flake-config = true`, which applies the flake's own `nixConfig`
- the build directory, the target `system` and the sandbox mode
- `keep-going = true`, `fsync-metadata = false` and `http3 = true`
- the rule file's `substituters` and `trusted-public-keys`
- `post-build-hook`, which records built paths for streaming, when the built-in
  push runs
- the runner user in `extra-trusted-users`, for a custom installer only

A custom installer therefore still ends up with a correctly configured daemon,
and adding settings is independent of the installer choice. Use Nix's `extra-`
prefixes to add to a list setting rather than replace it. A `post-build-hook` of
your own in `extra-conf` wins and replaces streaming.

The inputs apply to every job, so discovery and every build cell use the same
Nix. Install Lix instead of upstream Nix and enable the pipe operator:

```yaml
jobs:
  Atelier:
    uses: stepbrobd/atelier/.github/workflows/discover.yaml@master
    with:
      install-command: curl -sSf -L https://install.lix.systems/lix | sh -s -- install --no-confirm
      extra-conf: |
        extra-experimental-features = pipe-operator
```

Note that Lix names the pipe-operator feature `pipe-operator` (singular),
whereas upstream Nix names it `pipe-operators` (plural). Match your installer!
See more about the discrepancy
[here](https://discourse.nixos.org/t/lix-mismatch-in-feature-name-compared-to-nix/59879).

A custom `install-command` runs on a fresh runner, so it must be non-interactive
and install a working multi-user daemon. Atelier reloads the daemon after
applying its configuration. If your installer does not set one up, the build
settings will not take effect.

### Fork it (alternative)

Prefer a fork if you want to hack on atelier itself or keep a vendored copy.
Fork the repo, enable Actions on the fork, add your cache secrets and variables,
edit `atelier.toml`, and pull upstream improvements with **Sync fork**.

## Hooks and custom push

Beyond a custom installer, Atelier runs four optional shell hooks and accepts a
custom push command. Each is injected the same way as `install-command` using
`with:` inputs.

| input          | type   | default | runs on                   | when                                             |
| -------------- | ------ | ------- | ------------------------- | ------------------------------------------------ |
| `pre-install`  | string | `""`    | discovery and every build | before disk reclaim and before Nix is installed  |
| `post-install` | string | `""`    | discovery and every build | last step, after Nix is installed and configured |
| `pre-push`     | string | `""`    | every build cell          | before the push, see below                       |
| `push-command` | string | `""`    | every build cell          | replaces the built-in cache push when set        |
| `post-push`    | string | `""`    | every build cell          | after the push, see below                        |

### Install hooks

`pre-install` and `post-install` bracket the entire Set Up Nix action, which
runs both in the discovery (matrix generation) job and in every build cell.

`pre-install` runs on a fresh runner before disk reclaim and before any
installer. Two internal steps come first: the input check, which fails the cell
on a bad `reclaim` level or a runner that does not match the cell's system, and
the export of the action's own path.

`post-install` is the last step, when Nix is installed, configured, and ready to
use. Neither is tied to `install-command`, and both fire whether the built-in
installer or a custom one runs.

```yaml
jobs:
  Atelier:
    uses: stepbrobd/atelier/.github/workflows/discover.yaml@master
    with:
      pre-install: echo "about to install nix on $(uname -m)"
      post-install: nix --version
```

### Push hooks and a custom push

`pre-push`, `post-push`, and `push-command` apply only to the build cells (the
discovery job never pushes). They run while `push` is true, except for a pull
request from another repository. `pre-push` and `post-push` run after a passing
build, backend or not, and after a failing build when a built-in backend is
configured. A failing hook or `push-command` fails the cell, unlike the built-in
push.

With built-in backends the push begins during the build, so `pre-push` runs
before the final drain rather than before all push activity. Streamed batches
that need a `pre-push` side effect fail soft and are re-pushed by the final
drain after the hook has run. When a build fails and a built-in backend is
configured, `pre-push` and `post-push` also run around the failure-path drain.
With `push-command` set, hook timing is unchanged.

`push-command` replaces the built-in push exactly like `install-command`
replaces the installer (set it and the native Attic/Cachix/niks3 push is
skipped). The installable being built is exposed as `INSTALLABLE`
(`./<root>#<attr>`, plus `.config.system.build.toplevel` for a host), and its
attribute as `LABEL`, which lets a command resolve its own out-paths.

```yaml
jobs:
  Atelier:
    uses: stepbrobd/atelier/.github/workflows/discover.yaml@master
    with:
      # push the built paths to a store Atelier has no native backend for
      push-command: |
        nix build "$INSTALLABLE^*" --no-link --print-out-paths \
          | xargs nix copy --to "https://my-cache.example.org"
      post-push: echo "pushed $INSTALLABLE"
```

The three push steps run with `INSTALLABLE` plus the Attic/Cachix/niks3
**variables** (always, since `vars` resolve against your repo) and any of those
**secrets** you mapped when calling the workflow, plus GitHub OIDC
(`ACTIONS_ID_TOKEN_REQUEST_*`) when the caller grants `id-token: write`.

Atelier's workflows forward only those four secrets to the build cells.
Authenticate a custom push with one of them, with OIDC, or with a no-auth
endpoint. A brand-new credential (say `AWS_ACCESS_KEY_ID`) needs a fork that
extends the workflows' `secrets:` interface.
