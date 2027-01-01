# Parity fixture suite

Synthetic, deterministic fixtures for four open gaps in `docs/BTOP-PARITY-REVIEW.md`: IPv6 default-route fallback, stacked/Btrfs filesystem totals, per-core sensor mapping and Unicode grapheme width. The suite is opt-in: it is not part of `just check`, CI or the shipped binary, and it never reads live `/proc`, `/sys`, mounts, processes or user configuration.

```sh
just parity              # self-check the fixtures, then run them against the current sources
just parity --strict     # exit 1 unless every contract check passes
just parity -v           # list every check with expected, actual and source location
just parity --json out.json --markdown out.md
just parity --work /path/to/new-scratch-dir
```

`just parity` exits 0 when the result matches `known-gaps.json`, 1 on a new or changed failure and 2 when the harness itself cannot run. Strict mode also fails if any check is skipped.

## Layout

```text
tests/parity/
├── README.md
├── SPEC.md                  # the contract per fixture area, with suggested seams
├── test_harness.py          # compiler-free regression tests for the harness
├── run_fixtures.py          # stdlib-only oracle: checks the fixtures against an independent reference model
├── run_candidate.py         # runs the fixtures against the current sources and compares
├── known-gaps.json          # contract checks the candidate does not meet yet
├── probe/
│   ├── parity_probe.blood   # test-only entry that calls candidate functions and prints JSON
│   └── statvfs_shim.c       # LD_PRELOAD table for statvfs(3), probe only
└── fixtures/
    ├── ipv6-default-route/      # expected.json, root/proc/net/{dev,route,ipv6_route}, variants/
    ├── disk-fs-totals/          # expected.json, statvfs.json, btrfs-multidevice.json, root/{proc,sys}
    ├── per-core-sensors/        # expected.json, root/sys/class/hwmon, root/sys/devices/system/cpu, root/proc
    └── unicode-grapheme-width/  # cases.json
```

`fixtures/`, `SPEC.md` and `run_fixtures.py` originate from the standalone suite prepared on 2026-12-30 against `9fd76a3` (Preview 7).

## How the candidate run works

1. `run_candidate.py` copies `package.blood` and `src/*.blood`, without the file that defines the package entry and without `*_tests.blood`, into a scratch directory under `$TMPDIR`. It adds `probe/parity_probe.blood` as the entry and builds that with the pinned toolchain. Nothing is written inside the repository. For retained artifacts, pass `--work` with a new, nonexistent directory outside the repository whose parent already exists. Existing directories (even empty ones) and symlinks are refused; each run uses a fresh directory and never deletes a prior source tree.
2. The probe loads fixture files into `std.sys.MemFs` and calls the real functions: `sample()`, `selected_interface()`, `disk_mounts()`, `update_disk_tracks()`, `metric_lines()`, `capacity()`, `cpu()`, `update_cores()`, `cpu_thermal_text()`, `cpu_box()`, `cell_count()`, `fit_cells()`, `outline()`, `process_lines()` and `frame()`. It prints what they return and computes nothing itself.
3. `capacity()` reaches `statvfs(3)` through an extern service, which Blood cannot replace. For the disk fixture only, the probe runs with `probe/statvfs_shim.c` preloaded. The shim answers from `fixtures/disk-fs-totals/statvfs.json` and fails every other path, so no host filesystem is read. Without a C compiler the capacity checks are reported as `SKIP`.
4. The runner compares the probe output with `expected.json` / `cases.json`. Terminal output is replayed on a cell grid that uses the oracle's grapheme width table.

Each check has one status:

| Status | Meaning |
| --- | --- |
| `PASS` | The candidate's output equals the fixture expectation. |
| `FAIL` | The candidate produced a different value. |
| `MISSING` | The candidate has no code path that produces this value. |
| `SKIP` | The check could not be evaluated here; the note says why. |

Source locations in the output are looked up in the checked-out sources at run time.

## Known gaps

`known-gaps.json` lists the check ids that are `FAIL` or `MISSING` today. It records current behaviour only; the expectations stay in `fixtures/`. A run fails when a check outside that list stops passing, or when a listed check changes between `FAIL` and `MISSING`.

When you close a gap:

1. Implement the behaviour in `src/`. `SPEC.md` suggests a seam for each area.
2. If the check is `MISSING`, the probe has nothing to call yet. Add the call in `probe/parity_probe.blood` and replace the `MISSING` result in `run_candidate.py` with a comparison.
3. Run `just parity`. It reports each listed gap that now passes.
4. Run `just parity --update-known-gaps` and commit the smaller list.

The probe calls private functions by name. If you change the signature of one it calls, update the probe in the same change; otherwise `just parity` exits 2 with the compiler error.

## Ground rules

- Keep `fixtures/` as data. Do not edit `expected.json` or `cases.json` to match current behaviour where that behaviour is the documented gap.
- Keep the probe free of logic. A value the candidate cannot produce is `MISSING`, not something for the probe to derive.
- Do not signal or inspect live user processes. The fixtures invent their own process, disk and hwmon data.
- Preserve the existing tests: `src/*_tests.blood`, the inline tests in `src/`, `tests/pty_parity.py`, `tests/pty_visual.py` and `tests/pty_gpu_redraw.py`.

## Coverage

Covered: the four gaps above, with positive and negative cases and exact values.

Not covered: black-box PTY rendering of these values, real GPU/AGX/hotplug, process I/O identity and reuse races, mouse hitboxes, btop config and keymap fidelity, ARM64 and macOS. `tests/pty_*.py` and the review cover those.

The Unicode checks exercise the layout functions directly. At present the collectors replace non-ASCII bytes in process names, mount paths and device names with `?` (`process_text`, `metric_name`) before layout sees them, so these failures describe the layout contract, not output a user can reach today.
