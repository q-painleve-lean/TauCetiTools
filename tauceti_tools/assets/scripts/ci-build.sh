#!/usr/bin/env bash
# Main runs this script directly. The trusted PR and merge sandbox sources it
# with its own phase logger and run_lake_build (sets build_status on each attempt).
# Nightly always runs plain lake build in a fresh checkout.

use_con_ron() {
  [ "${TAUCETI_CI_CON_RON:-}" = 1 ] && [ "${CI_STANDARD_KERNEL:-}" != true ] &&
    [ "${TAUCETI_CACHE_ENABLED:-}" != 1 ] && [ "${STAGE_LAKE_CACHE:-}" != 1 ] &&
    [ "${ATTESTED_BUILD:-}" != 1 ]
}

ci_build() {
  # The compiler wrapper records only actual project compilations. Keep one list
  # across cache repairs, even when the first build fails part way through.
  local build_status check_round check_status
  local replay_list=
  if use_con_ron; then
    test -x "$WATCHDOG_TOOLCHAIN/bin/con-ron"
    # Preserve pending targets if the build is retried in this job's private tree.
    replay_list="$PWD/.lake/con-ron.pending"
    touch "$replay_list"
  elif [ -e .lake/con-ron.pending ]; then
    echo '::error::this workspace contains a pending kernel check; use a fresh build tree'
    exit 1
  fi
  TAUCETI_REPLAY_LIST="$replay_list" run_lake_build
  # Publication and kernel replay both require intact inputs. Lake trusts outputs with matching traces
  # without reading them, so an interrupted write or a corrupt cached archive (a truncated
  # .olean.private, an empty .ir.sig) would otherwise crash the audits and reach the public cache.
  # Check every output against the content hash its trace names; compile the damaged modules from
  # source instead of trusting them. This also runs after a failed build, which such a module can
  # cause.
  if [ "${STAGE_LAKE_CACHE:-}" = "1" ] || [ -n "$replay_list" ]; then
    # A failed build can hide further damaged modules it never reached, so recheck after each
    # rebuild, up to two rebuilds.
    for check_round in 1 2 3; do
      phase output-check
      check_status=0
      python3 "$TRUSTED_SCRIPTS/lake_output_check.py" discard . || check_status=$?
      case "$check_status" in
        0) break ;;
        3)
          if [ "$check_round" = 3 ]; then
            echo '::error::outputs still differ from their traces after rebuilding them twice'
            exit 1
          fi
          echo '::warning::some outputs differed from their traces; rebuilding those modules from source'
          phase build
          TAUCETI_REPLAY_LIST="$replay_list" run_lake_build
          ;;
        *)
          if [ "$build_status" = 0 ]; then
            echo '::error::the built outputs could not be checked against their traces, so they cannot be used'
            exit 1
          fi
          break
          ;;
      esac
    done
  fi
  if [ "$build_status" != 0 ]; then exit "$build_status"; fi
  if [ -n "$replay_list" ]; then
    phase con-ron
    lake env python3 -I "$TRUSTED_SCRIPTS/con_ron.py" "$replay_list"
    rm -f -- "$replay_list"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  # Match the sandbox stack limit when leantar restores large modules.
  ulimit -s unlimited 2>/dev/null || ulimit -s "$(ulimit -H -s)" 2>/dev/null || true
  TRUSTED_SCRIPTS=$(cd "$(dirname "$0")" && pwd)
  if use_con_ron; then
    # PRs receive this toolchain as a read-only mount. On main prepare it
    # just for this step, leaving audits, lint and cache packaging on stock Lean.
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    export WATCHDOG_TOOLCHAIN="$work/watchdog" TAUCETI_PROJECT_ROOT="$PWD"
    bash "$TRUSTED_SCRIPTS/perf/prepare-watchdog-toolchain.sh" "$WATCHDOG_TOOLCHAIN" "$(elan which lean)"
    export LAKE_OVERRIDE_LEAN=true LEAN="$WATCHDOG_TOOLCHAIN/bin/lean"
    mkdir -p .lake
  fi
  phase() { echo "CI build phase: $1"; }
  run_lake_build() {
    build_status=0
    if [ -n "$TAUCETI_REPLAY_LIST" ]; then
      RAYON_NUM_THREADS=4 python3 "$TRUSTED_SCRIPTS/thread_exhaustion.py" lake build || build_status=$?
    else
      lake build || build_status=$?
    fi
  }
  ci_build
fi
