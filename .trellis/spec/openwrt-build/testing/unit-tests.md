# Unit Tests

## Naming and Structure

- One test module per source module or behaviour cluster (`tests/test_feeds.py`,
  `tests/test_tools_git.py`).
- Test classes name the unit (`FeedTests`, `FeedsConfigTests`, `FeedsCommandTests`,
  `FeedSourceTests`); methods describe the rule
  (`test_source_steps_are_scoped_to_the_checkout`).
- Set up state in `setUp` with `tempfile.mkdtemp()` and
  `self.addCleanup(shutil.rmtree, self.tmp, True)`; never write into the
  repository.

## Fixtures

`tests/helpers.py`:

- `make_repo(path)` creates a repo with two commits and a `v1` tag and returns
  `{"first", "second", "tag"}`. Use it for fetch/checkout/branch tests.
- `write_packageinfo(path, blocks)` writes the minimal
  `Source-Makefile:` / `Package:` / `@@` format the index parser expects:

  ```python
  write_packageinfo(path, [("package/feeds/luci/luci/Makefile", ["luci"])])
  ```

- `git(cwd, *args)` / `git_ok(cwd, *args)` wrap `git -C` without raising.

For OpenWrt targets, build a fake tree instead of cloning:
`os.makedirs(root/"target"/"linux"/"x86"/"64")` plus a `target.mk` is enough for
`校验目标` (`lib/openwrt/target.py:335-358`).

## Mocking

Mock at the narrowest seam, which in this repo is `subprocess.run` inside
`lib.tools.run`:

```python
from lib.tools import run as run_module

with mock.patch.object(run_module.subprocess, "run", fake_run):
    result = self.feeds.update()
```

Do not patch the module under test's own functions; a test that replaces
`Feeds.update` cannot observe the behaviour it claims to verify.

Scenarios needing real git semantics (origin mismatch, shallow fetch, branch
switch) use `make_repo` and real subprocess calls — `tests/test_tools_git.py`
is the reference.

## Assertions

- Assert on `BuildResult`, not on log text:
  `self.assertEqual(result.result, BUILD_FATAL)` plus a substring of
  `result.fail_msg` for the diagnostic.
- Use `BUILD_SUCCESS`/`BUILD_FATAL` constants from `lib.build`, never bare `0`/`3`.
- For filesystem effects, assert on the concrete path
  (`os.path.isfile(os.path.join(checkout, "added.conf"))`), and assert that the
  unwanted effect did **not** happen (`self.assertFalse(os.path.exists(...))`).

## Anti-Patterns

- Tests that hit the network or `github.com`; CI has no credentials.
- Depending on the developer's git config (always set `user.name`/`user.email`
  in the fixture, as `make_repo` does).
- Asserting the exact wording of a whole multi-line message; assert the stable
  part.
- Leaving `__pycache__` noise in assertions about directory contents.

## Verification

```bash
python3 -m unittest discover -s tests -q
python3 -m unittest tests.test_feeds -v     # single module
```