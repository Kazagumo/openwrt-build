# Core Framework Spec

`lib/build.py`, `lib/executor.py` and `lib/arguments.py` define the primitives every
recipe builds on. Everything else in this repo is either a domain module
(`lib/openwrt/`), an adapter (`lib/tools/`) or a recipe that uses them.

## Pre-Development Checklist

- [ ] New behaviour fits an existing primitive (`Step`, `BuildTarget`,
      `ConditionalSteps`, `PackageSourceCode`) before adding a new type.
- [ ] Failures are returned as `BuildResult`, not raised.
- [ ] The change keeps dry-run free of side effects.
- [ ] Step factories do not need a `BuildCtx` at plan time; defer to `scope`.

## Quality Check

- [ ] `python3 -m unittest discover -s tests -q` passes.
- [ ] `python3 examples/x86_64_generic.py --dry-run` still prints a plan.
- [ ] No new module talks to `subprocess` directly (see `tooling/`).

## Guidelines

| Guide | Content |
|-------|---------|
| [Build Model](./build-model.md) | `BuildResult` states, `Step`, `BuildTarget`, `@build_step`, plan expansion |
| [Executor](./executor.md) | retries, scope creation order, dry-run rendering, CLI |
| [Package Source](./package-source.md) | `PackageSourceCode` actions, path rules, idempotency |

## Files

- `lib/build.py` — result codes, plan types, `BuildCtx`
- `lib/executor.py` — sequential execution, retries, argparse entry point
- `lib/arguments.py` — `ArgumentValidator`
- `lib/package.py` — `Package`, `PackageSourceCode`, target registry