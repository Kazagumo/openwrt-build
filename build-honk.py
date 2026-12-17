#!/usr/bin/env python3
"""Build honk-core only.

Standalone entry point for ``.github/workflows/honk-core.yml``.  It fetches
``kenzok8/openwrt-honk`` and ``daeuniverse/honk``, builds the eBPF object and
``honk-core`` with the pinned OpenWrt SDK toolchain, then installs the binary
into the prepared openwrt-honk tree.  No OpenWrt firmware is built, no GitHub
Release is created, and no container runtime is required.

The target architecture is fixed to aarch64 (the Airpi AP3000M firmware), which
is also the architecture the pinned SDK provides.  The finished binary is left
at::

    .build/src/openwrt-honk/honk/files/honk-core
"""

from __future__ import annotations

from honk.honk import HonkBuilder
from lib.executor import callBuildTarget
from lib.package import PackageSourceCode

ARCH = "aarch64"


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
        arch=ARCH,
        features="clash-api,ebpf,rprx,native-ui,jemalloc",
    )
    return callBuildTarget(honk)


if __name__ == "__main__":
    raise SystemExit(main())
