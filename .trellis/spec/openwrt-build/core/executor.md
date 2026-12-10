# Executor

`lib/executor.py` turns a plan into work: it resolves scopes, retries
`recoverable` steps and renders dry runs.

## Order of Operations

`execute_steps` (`lib/executor.py:168-197`) for each step:

1. `_resolve_scope(ctx, step)` (`:27-33`) — call the scope callable with the
   **current** context; join relative results to the current build dir.
2. If a scope exists: `os.makedirs(scope, exist_ok=True)`, log `enter <dir>`,
   then switch to `ctx.scoped(scope)` (`:174-186`).
3. Children run with the scoped context; leaves go through `_run_leaf`.
4. The first non-success result aborts the remaining steps.

**The directory is created before the step runs.** A step cannot detect a
missing directory — by the time it executes, the executor has created it. This
bit the feed-source feature: a missing `feeds/<name>` checkout silently became
an empty directory and the copy "succeeded". The fix is a prerequisite step
without a scope that validates the path first
(`lib/openwrt/feeds.py:179-190`, wired in `:199-205`).

Rule: when a directory must already exist, add a separate unscoped check step
before the scoped actions, and return `BuildResult.fatal` from it.

## Retries

`_run_leaf` (`lib/executor.py:141-165`):

- success → log `… ok (0.1s)`, continue
- `recoverable` and `attempts < ctx.retries` → log warning and rerun the same
  callable
- anything else → log the failure message and return it

Retries are per leaf step, not per target, and the retry counter resets for the
next step. `--retries` (`lib/executor.py:279-284`) sets the budget; `-1` is
clamped to `0` at `callBuildTarget` (`:309-313`).

Do not implement retry loops inside a step (a `while True` around `run()` in
`lib/tools/*`); it hides the attempt count from the executor and ignores the
user's `--retries`.

## Dry Run

- `execute` (`:209-249`) asks for `getDryRunPlan` when available, otherwise
  `getBuildPlan`.
- `getDryRunPlan` (`lib/package.py:474-482`) passes `collect_errors=True`, so a
  failing factory or condition becomes a `BuildPlanError` entry that is printed
  in red while the rest of the plan still renders.
- `_dry_run_steps` / `_dry_run_plan` print `would <description>` plus
  `(cwd: …)` for scoped steps; nothing is created or executed.

Dry-run must stay side-effect free: no `os.makedirs`, no downloads, no shelling
out from a factory. Conditions are evaluated during dry-run, so they must be
cheap and pure.

## CLI Contract

`callBuildTarget(buildable)` (`lib/executor.py:294-315`) reads `sys.argv`:

| Flag | Effect |
|------|--------|
| `--build-dir` | workspace, default `.build` |
| `-t/--target` | one declared target, default = last declared |
| `--dry-run` | print plan, exit 0 |
| `--retries` | recoverable retries, default 3 |
| `-v/--verbose` | `logging.DEBUG` |

Scripts end with:

```python
if __name__ == "__main__":
    raise SystemExit(callBuildTarget(firmware))
```

Exit codes are the `BUILD_*` numbers, so CI can distinguish "recipe bug" (2)
from "environment" (3).

## Anti-Patterns

- Creating scope directories by hand inside a step.
- Catching a `BuildResult` failure and continuing anyway; return it.
- Printing progress with `print()` in a step; use the module logger so
  `--verbose` and the executor's `... ok` lines stay consistent.

## Verification

```bash
python3 -m unittest tests.test_executor -q
python3 build-honk.py --dry-run
```