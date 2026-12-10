# Testing Spec

Tests are plain `unittest` (no pytest, no plugins) and must run without network
access. `python3 -m unittest discover -s tests -q` is the gate.

## Pre-Development Checklist

- [ ] The new behaviour has a test in the module that owns it
      (`lib/tools/x.py` → `tests/test_tools_x.py`).
- [ ] The test uses a temporary directory (`tempfile.mkdtemp` +
      `self.addCleanup(shutil.rmtree, ...)`), never the repository tree.
- [ ] Git behaviour is verified against a real repository built by
      `tests/helpers.make_repo`, not a mock of git.
- [ ] External commands are mocked only at `run_module.subprocess.run`.

## Quality Check

- [ ] `python3 -m unittest discover -s tests -q` passes; the only tolerated
      failure is `test_examples.test_airpi_example` when
      `examples/airpi_ap3000m.py` is absent.
- [ ] New tests fail for the right reason when the behaviour is reverted.

## Guidelines

| Guide | Content |
|-------|---------|
| [Unit Tests](./unit-tests.md) | layout, fixtures, mocking, assertions on `BuildResult` |

## Layout

```text
tests/
  helpers.py                 # git fixture + .packageinfo writer
  test_build.py              # model: results, conditions, plans
  test_executor.py           # retries, scopes, dry-run, CLI
  test_arguments.py          # ArgumentValidator
  test_package.py            # PackageSourceCode actions
  test_tools_*.py            # one file per lib/tools module
  test_feeds.py              # Feed / Feeds / PackageIndex
  test_openwrt.py            # target composition, validate_packages
  test_openwrt_config.py     # .config generation and validation
  test_openwrt_package.py    # OpenWrtPackage resolution
  test_honk.py               # HonkBuilder SDK wiring
  test_examples.py           # recipes importable and dry-runnable
```