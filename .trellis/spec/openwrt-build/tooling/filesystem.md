# Filesystem Safety

Every write in this framework is designed to be repeatable and to stay inside a
declared directory. Two failure classes dominate: escaping the build tree, and
leaving half-written state behind when a run is interrupted.

## Relative Destinations

`_relative_dest` (`lib/package.py:32-60`) is the gate for every `dest=` in
`PackageSourceCode`:

- empty → `"."` (current build directory)
- absolute path → `ValueError`
- `..` escape → `ValueError`
- leading `-` → `ValueError` (git would parse it as an option)

Apply the same rule to any new API that takes a destination.

## Atomic Writes

When a file is generated, write `<path>.tmp` and `os.replace` it:

- `lib/openwrt/config.py:30-44` (`_write_atomic`)
- `lib/openwrt/feeds.py:473-530` (`feeds.conf`)
- `lib/tools/download.py:103-152` (`<dest>.partial`, then replace)

A `.tmp`/`.partial` file left behind after a crash is expected; callers clean it
in their error path.

## Overlay Copy

`copy_tree_overlay` (`lib/tools/copy.py:17-40`) copies **contents** of `source`
onto `dest` and replaces conflicts, including a symlink replaced by a file or a
file replaced by a directory. Plain `shutil.copytree(dirs_exist_ok=True)` does
not handle a type change, so do not substitute it.

`remove_path` (`:9-14`) handles file, symlink and directory uniformly; use it
instead of `os.unlink`/`rmtree` branching at call sites.

## Archive Extraction

`extract_archive` (`lib/tools/archive.py:254-294`) merges into `dest` and
rejects unsafe members before writing:

- absolute paths, drive letters and `..` components (`_member_parts`, `:50-82`)
- symlink/hardlink targets that resolve outside `dest` (`_link_target`, `:85`)
- special files (devices, fifos)

Callers download into a temporary directory and overlay the result
(`lib/package.py:232-256`), which keeps a corrupt archive from polluting the
build tree.

## Paths in Messages

Report the path that failed, not only the operation:

```python
return BuildResult.fatal(f"cannot write {target}: {exc}")
```

`lib/executor.py:_relative_path` is used only for the dry-run display; never
shorten a path inside an error message.

## Anti-Patterns

- `shutil.rmtree(path)` without checking it is the intended directory.
- `os.makedirs(..., exist_ok=True)` on a path that must be a file.
- Writing through a symlink that points outside the workspace.
- Treating "directory now exists" as success (the executor creates scopes
  before the step runs — see `core/executor.md`).

## Verification

```bash
python3 -m unittest tests.test_tools_archive tests.test_tools_copy tests.test_tools_download -q
```