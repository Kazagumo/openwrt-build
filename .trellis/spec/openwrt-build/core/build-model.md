# Build Model

## Result States

`lib/build.py:10-13` defines four outcomes:

| Constant | Meaning | Executor behaviour |
|----------|---------|--------------------|
| `BUILD_SUCCESS` | step done | continue |
| `BUILD_FAIL_RECOVERABLE` | transient (network, lock) | retried up to `ctx.retries` |
| `BUILD_FAIL_UNRECOVERABLE` | recipe bug | stops, no retry |
| `BUILD_FATAL` | environment/config | stops, no retry |

Rules:

- Build steps return `BuildResult`; raising is reserved for programming errors.
  `lib/executor.py:146-149` converts exceptions into `fatal`, but it logs a full
  traceback, which turns a normal failure into noise.
- Use `BuildResult.success()`, `.recoverable(msg)`, `.unrecoverable(msg)`,
  `.fatal(msg)` (`lib/build.py:29-43`). The message is the only diagnostic the
  user sees, so it must name the command, the path, or the symbol.
- Retry only when a repeat can plausibly succeed. Network fetches and
  `feeds update` do (`lib/openwrt/feeds.py:579`); validation failures do not.

## Steps

`Step(description, run, scope=None, children=())` (`lib/build.py:160-190`) is the
only executable unit. A step either has `run` or `children`, never neither
(enforced in `__init__`).

```python
@build_step("写入Feeds配置")
def _write_conf_steps(self) -> list[Step]:
    def write(ctx: BuildCtx) -> BuildResult:
        ...
    return [Step("write feeds.conf", write)]
```

Conventions found across `lib/openwrt/target.py`:

- Factories are named `<thing>_steps` and are decorated with
  `@build_step("<Chinese step name>")`.
- A factory returning `[]` means "nothing to do"; the plan omits the group
  entirely (`lib/package.py:426-429`).
- `description` is what the user reads during a run, so prefer the concrete
  operation (`"feeds update -a"`, `"cargo build honk-core"`).

### Scopes

`scope` is a callable taking the **parent** `BuildCtx` and returning a directory
(`lib/executor.py:27-33`). Relative results are joined to the parent build
directory; absolute results are kept.

Point steps at the directory they operate on instead of calling `os.chdir`:

- local package staging: `lib/openwrt/target.py:604-614`
- override package staging: `lib/openwrt/target.py:693-701`
- feed checkouts: `lib/openwrt/feeds.py:193-196`

## Targets and Conditions

`BuildTarget(target_name, target_steps)` (`lib/build.py:101-134`) holds plain
names and `ConditionalSteps`. `ConditionalSteps(when=..., steps=[...])`
(`lib/build.py:52-94`) is evaluated at plan time and **must return a bool**;
anything else raises `TypeError` with the surrounding step names in the message.

Conditions belong in the target declaration, not inside step bodies:

```python
BuildTarget(
    target_name="更新/安装Feeds",
    target_steps=[
        ConditionalSteps(when=self.needs_feeds, steps=["写入Feeds配置", "更新Feeds"]),
        ConditionalSteps(when=self.has_feed_sources, steps=["修改Feeds源码"]),
    ],
)
```

`lib/openwrt/target.py:298-332` keeps every condition beside the target that uses
it; predicates are plain methods (`has_feeds`, `needs_feeds`, `has_feed_sources`).

## Registration and Validation

- `@build_step("name")` (`lib/build.py:140-157`) stores the name in
  `__build_step_name__`; re-decorating with a different name raises.
- `Package._step_registry` (`lib/package.py:497-508`) scans the class, so a
  subclass method is a step without extra wiring. Duplicate names raise here.
- `Package._validate_buildtargets` (`lib/package.py:537-578`) rejects duplicate
  target names, a target that shadows a step name, self-reference, and
  **forward references to targets declared later**.
- Cycles are detected during expansion (`lib/package.py:422-424`).
- Step factories may return `Step`, `list[Step]`, `tuple[Step, ...]` or `None`
  (`lib/package.py:510-535`); anything else raises `TypeError` naming the step.

Anti-patterns:

- Building `Step` objects at import time in a module-level mutable list.
- Putting real work in a step factory (it runs during `--dry-run` planning too).
- A condition that opens files or shells out; `dry_run` calls it.

## Verification

```bash
python3 examples/x86_64_generic.py --dry-run     # plan renders
python3 -m unittest tests.test_build tests.test_executor -q
```