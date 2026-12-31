# btop 1.4.8 parity review — Phase 0

Comparison: Bloodtop v0.5.1 release and current upstream main (four files of post-release layout/metrics fixes) against stock btop 1.4.8 on Linux x86-64. Baseline main on pinned Blood 0.0.21: check OK, lint zero findings, **27/27 tests**, build and version check OK. The official released binary passed its checksums, standalone snapshot, interactive PTY and clean quit. Side-by-side live terminal captures informed this review; private process data/screenshots are not included. This is not feature or metric equivalence.

Reference: [btop v1.4.8](https://github.com/aristocratos/btop/tree/v1.4.8), stock executable help and default configuration. Independent implementation, no reference implementation code copied.

## Parity matrix

| Surface | Existing | Missing / acceptance | Priority |
|---|---|---|---|
| Terminal composition | Wide split, stacked narrow layout, borders, braille/block/ASCII, color ramps, presets | Dense panel proportions; persistent clock, title controls; correct cell widths; no clipped values/units/columns across 80×24, 100×32, 120×40, 160×50 and resize. Preserve Blood palette; support btop-style theme. | P1 |
| Main menu, help, options | One text menu; help/options open same menu; fixed-row mouse map | Distinct layered main/help/options overlays over dashboard; option categories, keyboard/mouse focus, scroll, contextual tips, consistent escape and quit. Current menu replaces all dashboard content with a large empty region. | P1 |
| CPU | Overall and per-core percent, load/uptime, first-frequency/package-temp summary, user/system split | CPU name, package watts, per-core temps/freq, total/upper/lower graph choices; never substitute package temp for missing core sensor. True hardware core IDs, multi-socket/hotplug. | P1 |
| GPU | AMD/Intel sysfs; bounded NVIDIA CLI sampling; load/VRAM/power/temp/encoder/decoder | Real GPU names, distinct full history panel, VRAM bars/percent/history, clocks/memory clock/P-state/PCIe rates, multi-GPU selection, compact fallback, N/A when missing. Consider optional NVML for lower overhead only after measurement. | P1 |
| Memory | Used/available/cache/free/buffer, swap, one history | Total capacity, GiB/percent and per-metric bars/history, clear overlap (cache vs free vs available), swap capacity vs use; graph/byte/units options. | P1 |
| Disk | Physical deltas, busy, mount capacity, aggregate history | Stable mount-to-device identities, per-mount R/W graphs, capacity/free, sync/speed options, filters; handle Btrfs subvolumes/mapper/multi-devices without double counting. Current mount rows cramped/truncated. | P0 correctness/P1 UI |
| Network | Aggregate non-loopback and interface cycle, upload/download graph, totals | Active interface/default route selection, explicit aggregate, address, totals/rates, manual+auto scale, sync/scale reset, avoid bridge/veth/VPN double counting. | P0 correctness/P1 UI |
| Processes | PID/name/state/CPU/RSS/user, threads/time at wide widths; sort/filter/tree/fold, signal/nice | Stable selection PID+starttime through reorder; distinct name/command, fractional CPU, CPU history/memory bars, scrollbar, aggregation, kernel filter, lazy/direct CPU, pause/follow, regex, header sort click, per-core mode. | P0 identity/P1 UI |
| Process detail and I/O | Basic CPU/RSS/runtime/thread/nice; cumulative read_bytes/write_bytes | Read/write rates and totals, I/O sorting, per-process history, virtual/PSS/USS where available, status/parent, unavailable vs zero; validate identity before/after detail read. Confirm target identity, synthetic owned-child tests only. | P0 |
| Configuration | JSON settings, presets 7–9, optional btop theme import | Versioned compatible read-only settings import, atomic saves, unknown-key/migration handling, options categories, per-panel graphs and layouts, CLI parity. --config currently prints JSON rather than taking a path. | P1 |
| Input | Keyboard, basic clicks/scroll, SGR mouse | Opt-in compatible keymap; incompatible toggles btop 4/5 vs Bloodtop 4/5/6, and t differs (terminate vs tree)—never silently remap destructive actions. Separate F1/F2/help/menu, computed hitboxes, scroll/drag, robust split CSI/UTF-8 editing/paste. | P0 conflicts/P1 UI |
| Accessibility | ASCII/low-color mode, noncolor selection | Plain snapshot labels, no-color consistency, Unicode display width, reflow, full keyboard navigation. | P1 |
| Platforms | Linux x86-64 glibc 2.36+; libc-only binary | Linux ARM64 then macOS ARM64 collectors/builds; Windows optional. Separate collector/render interfaces; Linux first. | P2 |

## Concrete source findings

1. **Selection identity:** input.blood uses a mutable numeric index; main.blood preserves identity across refresh only while process detail is open. A normal selected row can change PID after resort. Retain PID/starttime through sort/filter/refresh and prove the rendered row matches confirmation. Existing pidfd start-time check is good; preserve it. Renice uses numeric PID and has a residual reuse race; document and minimize. Never test signals on real sessions.
2. **Fixed units:** process.blood multiplies RSS pages by 4; CPU delta and process_view.blood time/runtime assume 100Hz. Query page size and CLK_TCK; synthetic tests for 4/16/64 KiB and different HZ. Use fractional CPU, explicit warming/reset/unavailable.
3. **I/O inspector:** process_view.blood reads /proc/PID/io during render, cumulative bytes only, no identity recheck. PID reuse/permission failure must not attribute bytes to wrong row. Add bounded selected-PID sampling, rate+total, optional sortable I/O columns and clear physical vs logical counter semantics. Never include command-line secrets in exported samples.
4. **Network accounting:** sample.blood sums every non-loopback interface, including bridges/veth and VPNs. Default link selection, explicit aggregate, stable interface identity, fixtures preventing double-counting.
5. **Disk accounting:** metrics.blood deduplicates mount source strings, while sample.blood filters physical devices. Associate mount capacity and I/O by stable mountinfo/major:minor; fixtures for Btrfs subvolumes/multi-device, NVMe, mapper/network mounts, escaped paths. Keep usable mount rows while counting physical devices once.
6. **Mouse and render:** input.blood fixed absolute menu coordinates, layout/frame use byte counts and manual positioning. Centralize layout/hitboxes and true display cells, protect resize and Unicode clipping.
7. **Sampling overhead:** proc_read.blood retains up to 512 FDs. Process metadata cached by PID/start/name (same-identity argv/UID changes can become stale); repeated sorts on render/count/target and full terminal redraws need profiling, bounded descriptors and reusable buffers. NVIDIA subprocess cost must be included.

## Preliminary resource benchmark (not full parity)

Three alternating 4.5-second sessions per app, same 120×40 PTY and 1000ms update, CPU direct sort, CPU/memory/net/process/disk categories, hardware panels disabled in the intended configuration, separate disposable settings and no captured process text. Native official Bloodtop v0.5.1 vs stock btop 1.4.8. Host busy; this is directional, not a controlled idle/lab result. Confirm effective feature equivalence before publishing claims.

| Median | Bloodtop | btop |
|---|---:|---:|
| CPU time including startup (ms, wait4) | 63.1 | 119.7 |
| Sampled process RSS (KiB) | 4,220 | 40,280 |
| wait4 maximum RSS (KiB; different accounting than sampled RSS) | 10,720 | 39,092 |
| PTY output bytes | 131,561 | 122,461 |
| Time to first 100 output bytes (ms; not complete first frame) | 75.2 | 2.0 |

Memory and CPU use are promising despite different feature coverage; startup/output bytes do not beat stock in this sample. Future benchmarks should count actual frames, measure steady-state parent+child CPU/PSS, per-frame latency, FD counts, I/O, idle and loaded matrices, and identical effective panel settings.

## Ordered implementation

1. **Correctness/I/O first:** explicit clock/page-size, stable process identity and confirmation, selected-process I/O deltas and sorting, mount/network unit/identity semantics. Regression fixtures and isolated owned-process PTY smoke.
2. **Visual shell:** dense responsive CPU/GPU/mem/disk/process layout and native Blood palette, distinct menu/help/options overlays, proper clock/controls, real mouse hitboxes, Unicode cell width, non-destructive compatible-keymap opt-in. Synthetic screen snapshots at multiple sizes and resize.
3. **Feature completion:** GPU/CPU sensors and histories; memory and disk/network graphs/scales, process charts/aggregation, compatible theme/config import, configurable layouts/presets. Keep defaults and installed stock btop unchanged.
4. **Qualification:** exact pin/check/lint/test/build, matched PTY/perf at 1000 and 250 ms, same effective panels, randomized A/B, CPU/RSS/PSS/latency/output bytes/fds/syscall counts. Check missing hardware/permission states, restore terminal, no actions against user processes. Add Linux ARM64 then Mac ARM64.

## Implementation wave 1 (verified, still not all parity)

Branch shuv/parity-implementation, starting from the review commit. The first four changes implement selection identity, actual Linux clock/page size, selected-process storage I/O totals/rates and optional I/O sort; a centered dashboard-preserving menu/help/options overlay; direct NVIDIA names/core and memory clocks/P-state, dedicated GPU history at taller sizes; default-route network selection with explicit aggregate; mountinfo/device identity with shared I/O labels and compact capacities; CPU model and memory totals/percentages; read-only btop config import; and an explicit session-only btop-compatible keymap with confirmation preserved. No config or default shortcut is changed.

- Compiler check/lint, 37/37 native tests and actual native executable passed on Linux x86-64. Tests cover PID/starttime and known/unknown I/O sort, CPU tick/page size units, route/mount identity, named GPU telemetry, overlays, imported settings and keymap safety.
- Actual synthetic fixture I/O positive delta passed; the included PTY regression tests verify exact fixture-selected PID, observed storage rate, overlay/menu/help/options, normal resize/change interval, clean exit, and btop-mode terminate confirmation followed by cancellation. No live process signaled. Native real NVIDIA telemetry, full-width GPU panel, stock default-config import without a write, and terminal resize passed.
- Directional same-host repeat (3 alternating sessions of 4.5s, 120×40 at 1s, equivalent intended non-GPU panels; no process text stored): released v0.5.1 61.6ms CPU / 4104KiB sampled RSS; candidate after mount/layout changes 75.0ms / 4424KiB; stock btop1.4.8 166.4ms / 40204KiB. Candidate retains substantial resource advantage, costs a little more CPU than release, and emitted 139850 vs release132699 vs stock123276 bytes median. Host activity not controlled and feature coverage differs. Do not market as full parity. I/O-sort mode intentionally costs more I/O reads; measure separately.
- Remaining: true per-core temperatures/power mapping, richer GPU and per-device history/VRAM charts, full process aggregation/graph and PSS, exact btop config/key behavior and editable options, robust Unicode/mouse hitboxes, disk stacked/Btrfs multi-device totals and IPv6 route fallback, hotplug identity, long-run performance, explicit release packaging and ARM64/Mac. Current mount source fallback is explicitly source-only for pseudo IDs, not multi-device Btrfs totals. Retain installed stable command and keybindings until verified candidate and a switch decision.

## Wave 2 — density and hierarchy

Dogfood feedback highlighted undersized GPU panel, oversized CPU area, clipped disk rows, and missing process activity graphs. The next candidate shortens the CPU block, uses dense core columns and actual hardware sensor labels (package/CCD, not guessed per-core temperatures), draws a single named typed NVIDIA GPU panel with core/power/encoder/decoder/VRAM gauges, core/memory clocks and state, GPU load and VRAM history, and keeps device selection explicit. It adds fractional per-process CPU and a bounded packed 16-sample activity history (no heap allocation per process history), separate name/command/user/memory/CPU columns when room permits, compact per-device rate units and mount/source indicators, split memory/disk columns at wide tall geometry. Readable layout fallback remains for compact terminals.

41/41 tests and clean check/lint; live GPU model and VRAM, actual CCD labels, process columns, and native PTY resize 110×50 / 120×40 / 88×25 / 100×32 checked with no out-of-bounds cursor positions. Pinned build remains .21. The first-wave preview is retained unchanged and a separate preview2 artifact is staged for new invocations.

Three alternating 4.5 s sessions with intended GPU/CPU/memory/network/disk/process enabled, 110×50 at 1000ms: first preview median CPU 104.5ms / RSS 4348KiB / terminal bytes 167556; new visual candidate 104.8ms / 4588KiB / 157974 bytes; stock btop 163.2ms / 40200KiB / 143945 bytes. No process data saved. Busy-host, different coverage, directional; graphics/telemetry changes retained an approx 89% smaller sampled RSS and 36% lower CPU than stock, with 5.7% fewer terminal bytes than first preview. Full work remains: actual core-to-sensor mapping/power on supported hardware, real per-device read/write history and multiple GPUs, process aggregation/tree rollup/longer CPU graphs and smaps data, options fidelity and richer mouse hitboxes, zero-color and full Unicode grapheme width, matching all effective features in longer benchmarks, ARM64/Mac.

### Preview 3: visual hierarchy and history (2026-12-30)

- Graphite default: neutral surface, blue CPU/GPU, teal memory/read I/O, rose write/heat, violet network; Crimson retains the original red palette as a selectable theme.
- Spaced, low-clutter meters; single fixed-scale total-CPU history; compact numerical core rows; colored process activity/CPU columns rather than tinting complete rows, and visible selection position.
- Per-category memory histories. Source-keyed disk read and write histories are independent; aliases marked `=shared` and source-only accounting marked `*src`. No duplicate or invented per-subvolume throughput. Process sparkline uses discrete braille levels.
- Native short PTY and synthetic source tests, not a claim of complete btop parity. Still missing deep process aggregation, platform-specific per-core sensors, richer mouse controls, long-running resource qualification, and additional platform parity.

### Preview 4: process inspection and interaction

- Collapsed branches show descendant count and sums of CPU/RSS (RSS may include shared pages); CPU, memory, and thread sorting use those same aggregates. Filtered and I/O-specific views do not imply group I/O coverage. PID/start identity and older-parent validation prevent reused-PID ancestry or implicit group actions. Inspect, nice, and signal still target the exact selected parent PID, not descendants.
- Inspect only the selected PID's `smaps_rollup` for PSS, private RSS and swap. Confirm identity before/after; unavailable data remains unavailable. No all-process smaps scan.
- Mouse footer and process column sort hitboxes are computed from rendered labels. Blank-space clicks and non-left clicks cannot accidentally trigger commands; wheel scope is limited to the actual process or overlay panel. No broad click-to-quit regions.

### Preview 5: Apple Silicon Linux (Arch/Asahi)

- Detect Apple AGX GPU from the platform device's own Apple AGX compatible identity, not a PCI vendor ID; do not confuse apple-drm display controllers with GPUs. Parse firmware utilization status, tiler/renderer/device load, actual achieved clock and P-state from `agx_stats`. Display resident unified memory from `gpu_memory` user + kernel resident bytes, not invented dedicated VRAM or unsupported limits. Unavailable metrics remain absent.
- Apple PMP aggregate die hotspot is labeled SoC (not GPU/per-core temperature); macsmc total system power is labeled System (not CPU package power). Frequency fallback uses the highest current `scaling_cur_freq` across policies, not nominal max. Signed battery micro-watts/current supported, kernel ETA remains authoritative.
- The Graphite palette has clearer panel accent headings, memory categories and process program text, including at idle; battery-only hosts no longer waste space on an empty GPU history.
- Hardware-confirmed on Linux ARM64 M3 Pro with aurora-g15 driver: native platform telemetry, no kernel module changes, no root access. Other Asahi releases/driver variants and Apple GPU load under sustained work need follow-up qualification.

### Preview 7: information hierarchy and native terminal geometry

Separate nested CPU detail card with real sparse logical CPU IDs and per-core
history; hotplug/invalid deltas do not shift or invent history. CCD, package
and Apple SoC measurements remain explicitly aggregate, not fabricated
per-core temperatures. Keep named GPU load/VRAM or AGX unified-resident
history, show NVIDIA power against the reported limit, and separate chart
from readouts. Disk cards use actual statvfs usage percentage and source-keyed
rates/history; shared aliases retain capacity but no duplicate I/O legend.
Process columns allocate their exact display width and anchor CPU% at right.
Meter color bands reduce repeated escape sequences without dropping cells;
this is not an active-frame cell diff.

`tests/pty_visual.py` rasterizes actual isolated 120x50, 88x25 and 150x45
terminal frames in memory: checks logical core identities, cell bounds,
nested panels and exact stale-cell erasure when closing a paused help overlay.
No raw process command dump or screenshots leave the host.
