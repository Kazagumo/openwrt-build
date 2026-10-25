"""Airpi AP3000M (mediatek/filogic).

别逼我但是感觉不如原神
嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡嘟⚡
"""

import os
import sys

from lib.executor import callBuildTarget
from lib.openwrt import Feed, OpenWrt, OpenWrtPackage
from lib.package import PackageSourceCode
from honk.honk import HonkBuilder

# build honk seperately hence it requires external rust/bpf toolchain.
honk = HonkBuilder(
    src=PackageSourceCode()
        .fetchFromGithub (
            owner="kenzok8",
            repo="openwrt-honk",
            dest="openwrt-honk"
        )
        .fetchFromGithub (
            owner="daeuniverse",
            repo="honk",
            dest="honk-src"
        ),
    openwrt_honk_dir = "openwrt-honk",
    honk_src_dir = "honk-src",
    output = "./",
    arch="aarch64"
)

callBuildTarget(honk)


kernel_config = """
# language
CONFIG_LUCI_LANG_ja=y
CONFIG_LUCI_LANG_zh_Hans=y
# ebpf related config for honk/dae
CONFIG_DEVEL=y
CONFIG_KERNEL_DEBUG_INFO=y
CONFIG_KERNEL_DEBUG_INFO_REDUCED=n
CONFIG_KERNEL_CGROUPS=y
CONFIG_KERNEL_CGROUP_BPF=y
CONFIG_KERNEL_BPF_EVENTS=y
CONFIG_BPF_TOOLCHAIN_HOST=y
CONFIG_KERNEL_XDP_SOCKETS=y
"""

firmware = OpenWrt(
    src=PackageSourceCode()
        .fetchFromGithub(
            owner = "chasey-dev",
            repo = "immortalwrt-mt798x-rebase",
            dest = "op",
        )
        .copyFiles (
            source = "./support-files/patches",
            dest = "op"
        )
        .copyFiles (
            source = "./support-files/files",
            dest = "op/files"
        )
        ,
    target = "mediatek",
    subtarget = "filogic",
    profile = "Airpi AP3000M",
    output = "./",
    config = PackageSourceCode().fetchUrl(
        url = "https://raw.githubusercontent.com/chasey-dev/immortalwrt-mt798x-rebase/refs/heads/25.12/defconfig/mt7981-ax3000.config"
    ),
    extraConfig = kernel_config,
    feeds = (
        Feed(
            name = "packages",
            url = "https://github.com/immortalwrt/packages.git",
            branch="openwrt-25.12",
        ),
        Feed(
            name = "luci",
            url = "https://github.com/immortalwrt/luci.git",
            branch="openwrt-25.12",
        ),
        Feed(
            name = "routing",
            url = "https://github.com/openwrt/routing.git",
            branch="openwrt-25.12",
        ),
        Feed(
            name = "telephony",
            url = "https://github.com/openwrt/telephony.git",
            branch="openwrt-25.12",
        ),
        Feed.local(
            name = "vendor",
            path = "./support-files/vendor"
        ),
        Feed.local(
            name = "honk",
            path = "./openwrt-honk"
        )
    ),
    packages=(
        # manually import packages
        OpenWrtPackage(
            name = "luci-theme-alpha",
            src = PackageSourceCode()
                .fetchFromGithub(
                    owner = "Kazagumo",
                    repo = "luci-theme-alpha",
                    dest = ""
                ),
        ),
        OpenWrtPackage(
            name = "luci-app-alpha-config",
            src = PackageSourceCode()
                .fetchFromGithub(
                    owner = "animegasan",
                    repo = "luci-app-alpha-config",
                    dest = ""
                ),
        ),
        OpenWrtPackage(
            name = "luci-theme-graphite",
            src = PackageSourceCode()
                .fetchFromGithub(
                    owner = "Kazagumo",
                    repo = "luci-theme-graphite",
                    dest = ""
                ),
        ),
        OpenWrtPackage(
            name = "luci-app-graphite",
            src = PackageSourceCode()
                .fetchFromGithub(
                    owner = "Kazagumo",
                    repo = "luci-app-graphite",
                    dest = ""
                ),
        ),
        # core packages
        "mii_mgr",
        "switch",
        "regs",
        # kernel module packages
        "kmod-sched-core",
        "kmod-sched-bpf",
        "kmod-veth",
        "kmod-xdp-sockets-diag",
        "kmod-nft-tproxy",
        # applications from mtksdk
        "luci-app-mtwifi-cfg",
        "mtwifi-cfg-ucode",
        "luci-app-eqos-mtk",
        "luci-app-turboacc-mtk",
        "mtkhqos_util",
        "mtk-smp",
        # honk proxy package
        OpenWrtPackage.from_feed(
            feed = "honk",
            packages = [
                "luci-app-honk"
            ]
        ),
        # vendor packages(fanctrl,huawei modem,personal adjustment)
        OpenWrtPackage.from_feed (
            feed = "vendor",
            packages = [
                "mt5700-support-files",
                "oh-my-zsh",
                "luci-app-Airpifanctrl",
                "kmod-Airpi-gpio-fan"
            ]
        ),
        # packages
        OpenWrtPackage.from_feed (
            feed = "packages",
            packages = [
                "wget",
                "btop",
                "curl",
                "vim-fuller",
                "lua-cjson"
            ]
        ),
        # luci
        OpenWrtPackage.from_feed (
            feed = "luci",
            packages = [
                "luci",
                "luci-base",
                "luci-compat",
                "luci-app-firewall",
                "luci-app-autoreboot",
                "luci-app-openlist",
                "luci-app-samba4",
                "luci-app-diskman",
                "luci-app-filemanager",
                "luci-app-irqbalance",
                "luci-app-package-manager",
                "luci-app-ttyd",
                "luci-app-upnp",
                "luci-app-xfrpc",
                "luci-theme-bootstrap",
            ]
        ),
    ),
)

callBuildTarget(firmware)
