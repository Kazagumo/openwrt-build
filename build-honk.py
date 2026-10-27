#!/usr/bin/env python3
"""Build honk-core only.

Standalone entry point for ``.github/workflows/honk-core.yml``.  It fetches
``kenzok8/openwrt-honk`` and ``daeuniverse/honk``, builds the eBPF object and
``honk-core``, then installs the binary into the prepared openwrt-honk tree.
No OpenWrt firmware is built and no GitHub Release is created.

Set ``HONK_ARCH`` to choose the target architecture (``aarch64`` by default,
``x86_64`` is also supported).  The finished binary is left at::

    .build/src/openwrt-honk/honk/files/honk-core
"""

from __future__ import annotations

import os
import sys

from honk.honk import HonkBuilder
from lib.executor import callBuildTarget
from lib.package import PackageSourceCode

DEFAULT_ARCH = "aarch64"


def main() -> int:

    honk = HonkBuilder(
        src=PackageSourceCode()
        .fetchFromGithub(
            owner="kenzok8",
            repo="openwrt-honk",
            dest="openwrt-honk",
        )
        .fetchFromGithub(
            owner="daeuniverse",
            repo="honk",
            dest="honk-src",
        ),
        openwrt_honk_dir="openwrt-honk",
        honk_src_dir="honk-src",
        output=None,
        arch="aarch64",
    )
    return callBuildTarget(honk)


if __name__ == "__main__":
    raise SystemExit(main())
