# Preview 8 fixture wiring and verification assertions

Source of truth for numeric expectations is each fixture's `expected.json` / `cases.json`. This file maps each fixture to the contract and the cleanest way to wire it without changing Dot's branch.

## 1. IPv6 default route (`fixtures/ipv6-default-route/`)

Gap in Preview 7: `sample.blood` reads only `/proc/net/route`; `default_route()` accepts IPv4 default rows (`Destination 00000000`, `Mask 00000000`, RTF_UP, decimal metric) and otherwise falls back to the first non-loopback interface in `/proc/net/dev` order. `metrics.blood` already reads `/proc/net/if_inet6` for address display, but default-interface selection never reads `/proc/net/ipv6_route`.

Required behavior (fixtures assert):
- IPv4 usable default wins when present, lowest decimal metric, interface must exist and be non-loopback.
- If no usable IPv4 default, parse `/proc/net/ipv6_route`:
  - fields: `dest(32hex) prefix(2hex) src(32hex) src_prefix(2hex) next_hop(32hex) metric(8hex) refcnt(8hex) use(8hex) flags(8hex) ifname`
  - accept only `dest == 0...0` and `prefix == "00"` (`::/0`), `flags` parsed base-16 with `RTF_UP (0x1)` set, `ifname` present in `/proc/net/dev` and not `lo`.
  - pick lowest hex metric; ignore down routes, non-default prefixes, and unknown interfaces.
- If neither family has a usable default, retain first non-loopback interface fallback (`docker0` in this fixture).
- Aggregate remains explicit opt-in; `selected_interface(now, 0)` returns the default, index `interfaces.len()+1` returns `""` (aggregate), and index `interfaces.len()+2` wraps to the default.

Fixture cases: see `expected.json` `cases[]`; interface order is `docker0, br0, enp5s0, veth1a2b` (loopback excluded). Suggested seam: `default_route_v6(routes6: str, links: Map<str, Traffic>) -> str` or extend `default_route(routes4, routes6, links)`, plus test-only reads of fixture files. Keep existing `sample_tests.blood` IPv4 test green.

## 2. Stacked / Btrfs filesystem totals (`fixtures/disk-fs-totals/`)

Gap in Preview 7: `mountinfo.blood` keeps shared subvolume rows and marks source-only pseudo IDs only when a `disk_ids` mapping exists; it has no multi-device Btrfs membership or filesystem-aware capacity/IO aggregation. Physical aggregate (`Sample.read/written`) sums devices with `/sys/block/<name>/device` only; mount cards/I/O use per-`major:minor` diskstats. This fixture pins the missing dedup/totals contract.

Required behavior:
- Keep usable mount rows in mountinfo order, dedup by mount path (`seen(path)`), unescape `\040`, skip `squashfs`, skip non-`/dev` sources except root overlay (`overlay /`).
- Stable **filesystem identity** for Btrfs pseudo `0:NN` (`btrfs:0:NN`) separate from **I/O device identity** (`major:minor`), resolved by exact source name or `disk_ids` alias (`mapper/root` -> `dm-0` -> `253:0`). Do not confuse filesystem identity with a single member device.
- Capacity from `statvfs` per mount row (synthetic `statvfs.json`): `total = blocks * fragment_size`, `used = (blocks-free) * fragment_size`, `percent = used_blocks * 100 / blocks`; GiB display when total >= 2^30. Shared subvolume aliases retain capacity rows but count **zero additional bytes** in unique filesystem totals.
- Unique filesystem total: 6 filesystems (exclude NFS and non-root overlay), total **77,309,411,328 B (72 GiB)**, used **28,991,029,248 B (27 GiB)**, free **48,318,382,080 B (45 GiB)**. `/home` and `/.snapshots` are aliases of `/` (`btrfs:0:30`) and add nothing.
- Btrfs multi-device (`0:31`, members `sda2` + `sdb2`): one logical filesystem capacity (32 GiB, statvfs once), I/O rate is sum of unique member rates: read **3,072 KiB/s**, write **3,072 KiB/s**. Never double count the same filesystem or each member twice.
- Stacked LVM/RAID/NVMe: mount I/O uses the mount's `major:minor` (`253:1` -> 4096/2048 KiB/s; `9:0` -> 1024/1024 KiB/s; `259:1` -> 2048/4096 KiB/s). Physical aggregate counts only leaf block devices with `/sys/block/<name>/device` (`sda`, `sdb`, `nvme0n1`): **11,264 KiB/s read, 12,288 KiB/s write**; never add `dm-0`/`dm-1`/`md0` on top of their physical members and never add partition entries separately from whole disks. Partitions are slices; stacked devices are presentational/deduped.
- Unresolvable pseudo source (`0:34`, `/dev/mapper/unknown`): show capacity row, mark explicitly source-only (`source_only = true` / `*src`), I/O **unavailable (`None`)** — never fabricated zero or inherited from another device.
- Rate math (t0 -> t1, `elapsed = 1 s = 1_000_000_000 ns`): `delta_sectors * 512 bytes * 1e9 / elapsed_ns / 1024` = `delta_sectors / 2` KiB/s for this fixture.
- Alias display: `shared I/O` marker on repeated id (per Preview 7), no duplicate I/O legend/accumulation.

Suggested seam: pure `filesystem_totals(mountinfo, diskstats_t0, diskstats_t1, statvfs_map, btrfs_members, sys_block_root)` or split into `mounts_with_identity(...)`, `unique_fs_totals(...)`, `physical_device_totals(...)`, `fs_io_rates(...)` for unit tests. Synthetic `statvfs.json` avoids real mounts; no root or containers needed.

## 3. Per-core sensor mapping (`fixtures/per-core-sensors/`)

Gap in Preview 7: `cpu_thermal.blood` shows package/CCD aggregates only; per-core temps/freq mapping is missing. Do not fabricate per-core values by reusing `Package id P`, `Tctl`, `Tdie`, or `Tccd*`.

Required behavior:
- Physical topology comes from `root/sys/devices/system/cpu/cpuN/topology/{physical_package_id,core_id,thread_siblings_list}`; only logical CPUs present in `proc/stat` are candidates (sparse IDs `0..10,12,13,14`; `11`/`15` absent).
- For each `coretemp` hwmon chip, parse `Package id P` label to learn its physical package, then map `Core N` label to physical core `N` in package `P` only. Both SMT siblings (`0/4`, `1/5`, `2/6`, `3/7`, `8/12`, `9/13`, `10/14`) inherit their physical core's sensor; duplicate `Core 0` labels on package 0 (51 C) and package 1 (49 C) must not collide.
- `k10temp`/`zenpower` (`Tctl`, `Tdie`, `Tccd1`) and all `Package id` labels remain aggregate sensors only; never map them to logical cores.
- Missing/unreadable `Core 2` sensor on package 1 (`hwmon3/temp4_input` absent): logical CPUs `10` and `14` map to **unavailable/null**, not package temp 46 C, not Tdie/Tccd, not socket 0 Core 2.
- Exact expected map: see `expected.json` `per_core`; package/aggregate rows in `package_aggregates_must_not_map_to_cores`; unavailable list `["cpu10","cpu14"]`; delta/temp values are millidegrees Celsius (`temp_mc / 1000` in UI).

Suggested seam: path-injectable `core_sensor_map(root: str) -> Map<str, Option<CoreSensor>>` (or parse functions taking hwmon text + topology text) so `std.sys.MemFs` tests can mount the fixture files. Keep existing `cpu_thermal` SoC/System aggregate behavior intact.

## 4. Unicode grapheme width rendering (`fixtures/unicode-grapheme-width/cases.json`)

Gap in Preview 7: `layout.blood` `cell_count(text)` counts scalars (`for _ in text.chars()`) and `fit_cells` counts one cell per scalar while using UTF-8 byte widths for slicing; hitboxes (`input.blood`) and padding/rule calculations use `cell_count`. That breaks combining marks, CJK width 2, ZWJ emoji, flags, keycaps, VS16, and can split grapheme clusters — causing layout border/padding overflow and mid-cluster truncation.

Required contract:
- Compute display width per extended grapheme cluster (Unicode 16 UAX #29), not per scalar:
  - combining marks (`Mn`/`Me`), variation selectors (FE00-FE0F), ZWJ (200D), emoji skin-tone modifiers (1F3FB-1F3FF), tag chars are zero width additions;
  - ZWJ emoji families/sequences, regional-indicator flag pairs, keycaps, VS16 emoji presentation sequences, East Asian Wide/Fullwidth scalars, and emoji blocks take **2 cells**;
  - box-drawing / braille / powerline glyphs and ambiguous symbols used by the UI stay **1 cell** (`─┤│╭╮╰╯▌·`).
- `fit(text, width)` returns the longest prefix of **complete grapheme clusters** with total width <= width; never emits partial UTF-8, dangling combining mark, ZWJ, VS16, or half a wide/emoji cluster; if the next cluster doesn't fit, stop before it (no padding/ellipsis).
- Width must be consistent across `cell_count`, `fit_cells`, `outline` rule calculation, footer padding, chart labels, process columns, mouse hitboxes and `input.blood` text position (`x + cell_count(prefix)`).
- Exact widths/fits for all curated strings (including `"C11 漢字 👨‍👩‍👧‍👦 100%"`, `"Cafe\u0301 ok"`, `"🇺🇸🇨🇦"`, `"1️⃣"`, `"❤️"`, `"✈️"`, `"👍🏽"`, `"Ａ"`) are in `cases.json` `cases[]`.
- Rendering assertions in `cases.json` `rendering_assertions[]`:
  - `outline` with width 30 and label `" 漢字 👨‍👩‍👧‍👦 "` (9 cells): top border exactly 30 display cells, rule 15 dashes, 1-cell box glyphs.
  - footer at width 20 with `"漢字 👨‍👩‍👧‍👦 100%"` (12 cells) + 8 trailing spaces = 20 cells.
  - process row at width 100 with name `"漢字"` and CPU `"100%"` aligns at exact columns without splitting a grapheme.
  - frames at 120x50, 88x25, 150x45 keep all cursor columns within width and no line exceeds terminal cells.

Suggested seam: one shared `display_width` + grapheme iterator in Blood (e.g. in `layout.blood` or a new `width.blood`) used by `cell_count`, `fit_cells`, `input.blood`, process columns, and `outline`; unit-test the table via the fixture `cases[]`, then add a PTY visual case that injects a synthetic process name/mount label containing these graphemes (owned fixture process only, never real user processes) and asserts rasterized columns never overflow.

## Non-collision note

All fixtures are standalone data + one Python oracle under `/mnt/data/cache/agent-ws/blood-dogfood-qa-20261230/bloodtop-parity-fixtures/`. No commit, branch, worktree, or file in `~/repos/bloodtop` was created or modified. Preview 8 can copy `fixtures/` into its branch (or invoke `run_fixtures.py` from this path) and implement the seams above independently of Dot's preview branch.
