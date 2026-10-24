"""Low level, mostly side-effect free helpers used by the build steps."""

from lib.tools.archive import archive_kind, extract_archive
from lib.tools.copy import copy_tree_overlay, remove_path
from lib.tools.download import download_file, filename_from_url
from lib.tools.git import (
    current_branch,
    fetch_repo,
    git_error_detail,
    head_commit,
    is_tracked,
    run_git,
    switch_branch,
)
from lib.tools.make import find_make, gnu_make_env, run_make
from lib.tools.patch import apply_patch_file, is_applied, list_patch_files
from lib.tools.run import (
    RETURNCODE_MISSING,
    RETURNCODE_TIMEOUT,
    error_detail,
    failure_reason,
    find_program,
    missing_result,
)

__all__ = [
    "RETURNCODE_MISSING",
    "RETURNCODE_TIMEOUT",
    "apply_patch_file",
    "archive_kind",
    "copy_tree_overlay",
    "current_branch",
    "download_file",
    "error_detail",
    "extract_archive",
    "failure_reason",
    "fetch_repo",
    "filename_from_url",
    "find_make",
    "find_program",
    "git_error_detail",
    "gnu_make_env",
    "head_commit",
    "is_applied",
    "is_tracked",
    "list_patch_files",
    "missing_result",
    "remove_path",
    "run_git",
    "run_make",
    "switch_branch",
]
