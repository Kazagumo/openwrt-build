# OpenWrt Domain Spec

`lib/openwrt/` models one OpenWrt tree: its feeds, its packages, its `.config`.
Everything here is driven by declarations in a recipe; nothing in this layer is
allowed to reach into the network or the shell without going through
`lib/tools/`.

## Pre-Development Checklist

- [ ] The behaviour is expressed as a step factory in `OpenWrt` (or a `Feeds`
      method), not as ad-hoc code in a recipe.
- [ ] Feed/package state is derived from OpenWrt's own indexes
      (`feeds/<feed>.index`, `tmp/.packageinfo`), not from directory listings.
- [ ] `openwrt_local` stays reserved; local overrides go through the generated
      `src-link` feed.
- [ ] Failures name the feed, package or symbol involved.

## Quality Check

- [ ] `python3 -m unittest tests.test_feeds tests.test_openwrt tests.test_openwrt_config -q`
- [ ] `python3 airpi_ap3000m.py --dry-run` still renders the full plan.
- [ ] A rerun of the same target does not fail on already-applied work.

## Guidelines

| Guide | Content |
|-------|---------|
| [Feeds](./feeds.md) | `Feed`, `Feeds`, `feeds.conf`, update/verify, feed source modifications, package index |
| [Packages](./packages.md) | `OpenWrtPackage` kinds, feed resolution, overrides |
| [Config and Target](./config-and-target.md) | target composition, `.config` generation/validation/diff |

## Files

- `lib/openwrt/feeds.py` — `Feed`, `Feeds`, `PackageEntry`, `PackageIndex`
- `lib/openwrt/package.py` — `OpenWrtPackage`, `FeedPackages`
- `lib/openwrt/target.py` — `OpenWrt`, `validate_packages`
- `lib/openwrt/config.py` — seed, generate, defconfig, validate, diff