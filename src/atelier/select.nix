# roots requested outputs for nix-eval-jobs
# quoted placeholders keep this template parseable before substitution
# generated literals contain only allowlisted or escaped values
flake:
let
  o = flake.outputs;
  systems = [ "@SYSTEMS@" ];
  perSystemSets = [ "@PER_SYSTEM@" ];
  configSets = [ "@CONFIG@" ];
  leafSets = [ "@LEAF@" ];
  # system entries contain concrete trees after "*" folding
  # configuration entries contain flat host trees
  excludes = "@EXCLUDES@";
  # recursion below the deepest include path cannot produce a selected job
  maxDepth = "@MAXDEPTH@";
  startDepth = if maxDepth > 3 then maxDepth - 3 else 0;
  # attrset scope plumbing that cannot contain buildable leaves
  denylist = [ "@DENYLIST@" ];
  dropped = excl: builtins.filter (n: excl.${n} == true) (builtins.attrNames excl);
  # remove excludes before probing values so excluded thunks are never forced
  # mapAttrs keeps every name without forcing any value, so a child failing in
  # a way tryEval cannot catch (a missing attribute, a type error, an abort)
  # fails only its own attribute, which nix-eval-jobs reports on its own
  # failed probes stay as leaves for nix-eval-jobs to report
  # null marks a value that is neither built nor recursed into, nix-eval-jobs
  # ignores it
  # attrsets recurse only within the include depth budget
  # deny is the denylist for this level, empty at the root of a set whose
  # members the flake author names (packages, checks, devShells)
  sanitize = remaining: deny: excl: set:
    builtins.mapAttrs
      (name: raw:
        let
          probe = builtins.tryEval (
            if builtins.isFunction raw then "fn"
            else if (raw.type or null) == "derivation" then "drv"
            else if builtins.isAttrs raw then
              (if (raw.recurseForDerivations or true) == false then "norec" else "attrs")
            else "other"
          );
          kind = if probe.success then probe.value else "throws";
        in
        if kind == "drv" || kind == "throws" then raw
        else if kind == "attrs" && remaining > 0
        then sanitize (remaining - 1) denylist (excl.${name} or { }) raw
        else null
      )
      # a set holding __functor counts as callable and nix-eval-jobs calls it,
      # so the name goes before its value could turn into a null to call
      (builtins.removeAttrs set (deny ++ dropped excl ++ [ "__functor" ]));
  ps = builtins.foldl'
    (acc: set:
      builtins.foldl'
        (a: sys:
          if (o ? ${set}) && (o.${set} ? ${sys})
          then a // {
            # legacyPackages commonly re-exports nixpkgs, whose plumbing sits
            # at the root of the set
            "${set}.${sys}" = sanitize startDepth
              (if set == "legacyPackages" then denylist else [ ])
              (excludes.${set}.${sys} or { })
              o.${set}.${sys};
          }
          else a
        )
        acc
        systems
    )
    { }
    perSystemSets;
  # remove excluded hosts before mapAttrs can force their configurations
  cs = builtins.foldl'
    (acc: set:
      if o ? ${set}
      then acc // {
        "${set}" = builtins.mapAttrs (_: c: c.config.system.build.toplevel)
          (builtins.removeAttrs o.${set} (dropped (excludes.${set} or { })));
      }
      else acc
    )
    { }
    configSets;
  # leaf set values must be derivations and cannot be recursively sanitized
  ls = builtins.foldl'
    (acc: set:
      builtins.foldl'
        (a: sys:
          if (o ? ${set}) && (o.${set} ? ${sys})
          then a // {
            "${set}.${sys}" =
              let v = o.${set}.${sys}; in
              if (v.type or null) == "derivation" then v
              else throw "Flake output ${set}.${sys} is not a derivation";
          }
          else a
        )
        acc
        systems
    )
    { }
    leafSets;
in
ps // cs // ls
