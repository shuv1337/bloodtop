#!/usr/bin/env python3
"""Run the synthetic parity fixtures against the current bloodtop sources.

Opt-in and hermetic: nothing here is part of `just check`, CI or the shipped
binary, and no live /proc, /sys, mount, process or user configuration is read.

How it works
  1. Copy package.blood and src/*.blood (minus the entry file and *_tests.blood)
     into a scratch package, add probe/parity_probe.blood as its entry, and
     build that with the pinned toolchain. The probe calls the real candidate
     functions on fixture input held in std.sys.MemFs and prints JSON.
  2. Compare the probe output with each fixture's expected.json / cases.json.
  3. Compare the outcome with known-gaps.json, the recorded list of contract
     checks the candidate does not meet yet.

Statuses
  PASS     candidate output equals the fixture expectation
  FAIL     candidate produced a different value
  MISSING  candidate has no code path that produces this value at all
  SKIP     could not be evaluated here (reason in the note)

Exit status: 0 when the result matches known-gaps.json (or, with --strict,
when everything passes), 1 on a new or changed failure, 2 on a harness error.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
FIX = HERE / "fixtures"
sys.path.insert(0, str(HERE))
import run_fixtures as oracle  # noqa: E402  (cluster_width is the fixture's width oracle)

PASS, FAIL, MISSING, SKIP = "PASS", "FAIL", "MISSING", "SKIP"
SHIM_SENTINEL = "/__bloodtop_parity_statvfs_shim__"
CONSUMED: set[pathlib.Path] = set()


class HarnessError(Exception):
    pass


def read_json(path: pathlib.Path):
    CONSUMED.add(path.resolve())
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def read_text(path: pathlib.Path) -> str:
    CONSUMED.add(path.resolve())
    return path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# Source pointers, resolved against the checked-out sources so they stay exact.

def _lines(rel: str) -> list[str]:
    try:
        return (REPO / rel).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def at(rel: str, needle: str) -> str:
    """file:line of the first line containing `needle`."""
    for number, line in enumerate(_lines(rel), 1):
        if needle in line:
            return f"{rel}:{number}"
    return f"{rel} (`{needle}` not found)"


def span(rel: str, name: str) -> str:
    """file:first-last of the top-level item whose header contains `name`."""
    lines = _lines(rel)
    for index, line in enumerate(lines):
        if name in line and not line.startswith((" ", "\t", "//")):
            for end in range(index, len(lines)):
                if lines[end].startswith("}"):
                    return f"{rel}:{index + 1}-{end + 1}"
            return f"{rel}:{index + 1}"
    return f"{rel} (`{name}` not found)"


# --------------------------------------------------------------------------
# Results

class Suite:
    def __init__(self) -> None:
        self.checks: list[dict] = []
        self.area = ""
        self.evidence: dict[str, object] = {}

    def add(self, check_id: str, status: str, expected, actual, pointer: str = "", note: str = "") -> None:
        full = f"{self.area}/{check_id}"
        if any(c["id"] == full for c in self.checks):
            raise HarnessError(f"duplicate check id {full}")
        self.checks.append({"id": full, "area": self.area, "status": status, "expected": expected,
                            "actual": actual, "pointer": pointer, "note": note})

    def compare(self, check_id: str, expected, actual, pointer: str = "", note: str = "") -> bool:
        ok = expected == actual
        self.add(check_id, PASS if ok else FAIL, expected, actual, "" if ok else pointer, note)
        return ok


def show(value) -> str:
    """Compact, unambiguous rendering; invisible code points are escaped."""
    if isinstance(value, str):
        out = []
        for ch in value:
            cp = ord(ch)
            if ch == "\\" or ch == '"':
                out.append("\\" + ch)
            elif cp < 0x20 or cp == 0x7F or unicodedata.category(ch) in ("Cf", "Mn", "Me", "Zl", "Zp") or 0xFE00 <= cp <= 0xFE0F:
                out.append(f"\\u{cp:04x}" if cp <= 0xFFFF else f"\\U{cp:08x}")
            else:
                out.append(ch)
        return '"' + "".join(out) + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(show(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {show(v)}" for k, v in value.items()) + "}"
    if value is None:
        return "unavailable"
    return str(value)


# --------------------------------------------------------------------------
# Display cells: grapheme clusters + the fixture oracle's width table.

def _extends(cp: int) -> bool:
    return (unicodedata.category(chr(cp)) in ("Mn", "Me", "Mc") or cp in (0x200D, 0x20E3)
            or 0xFE00 <= cp <= 0xFE0F or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F)


def _pictographic(cp: int) -> bool:
    return (0x1F000 <= cp <= 0x1FAFF or 0x2190 <= cp <= 0x21FF or 0x2300 <= cp <= 0x23FF
            or 0x2600 <= cp <= 0x27BF or 0x2B00 <= cp <= 0x2BFF)


def _regional(cp: int) -> bool:
    return 0x1F1E6 <= cp <= 0x1F1FF


def clusters(text: str) -> list[str]:
    """Extended grapheme clusters, sufficient for the fixture repertoire (checked in self_test)."""
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if out:
            last = out[-1]
            if _extends(cp) or (last.endswith("\u200d") and _pictographic(cp)) \
                    or (_regional(cp) and len(last) == 1 and _regional(ord(last))):
                out[-1] = last + ch
                continue
        out.append(ch)
    return out


def cells(text: str) -> int:
    return sum(oracle.cluster_width(c) for c in clusters(text))


CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")


class Raster:
    """Replay cursor-addressed terminal output on a grid of display cells."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.x = self.y = 0
        self.grid: dict[tuple[int, int], str] = {}
        self.extent: dict[int, int] = {}
        self.overflow: list[tuple[int, int, str]] = []
        self.bad_cursor: list[tuple[int, int]] = []

    def feed(self, text: str) -> "Raster":
        i = 0
        while i < len(text):
            if text[i] == "\x1b":
                match = CSI.match(text, i)
                if not match:
                    raise HarnessError(f"unrecognised escape {text[i:i + 12]!r}")
                i = match.end()
                args, _, command = match.groups()
                if command in "Hf":
                    parts = [int(p or 0) for p in args.split(";")] if args else [1, 1]
                    self.y = (parts[0] or 1) - 1
                    self.x = (parts[1] or 1) - 1 if len(parts) > 1 else 0
                    if not (0 <= self.y < self.height and 0 <= self.x < self.width):
                        self.bad_cursor.append((self.y + 1, self.x + 1))
                elif command == "K":
                    self._clear(self.y, self.x)
                elif command == "J":
                    self._clear(self.y, self.x)
                    for row in range(self.y + 1, self.height):
                        self._clear(row, 0)
                elif command != "m" and not args.startswith("?"):
                    raise HarnessError(f"unexpected CSI {match.group(0)!r}")
                continue
            end = text.find("\x1b", i)
            end = len(text) if end < 0 else end
            for cluster in clusters(text[i:end]):
                if cluster == "\n":
                    self.y, self.x = self.y + 1, 0
                elif cluster == "\r":
                    self.x = 0
                else:
                    self._place(cluster)
            i = end
        return self

    def _clear(self, row: int, start: int) -> None:
        for key in [k for k in self.grid if k[0] == row and k[1] >= start]:
            del self.grid[key]

    def _place(self, cluster: str) -> None:
        width = oracle.cluster_width(cluster)
        if width == 0:  # dangling mark/joiner: joins the previous cell, takes no cell
            previous = (self.y, self.x - 1)
            self.grid[previous] = self.grid.get(previous, "") + cluster
            return
        if self.x + width > self.width:
            self.overflow.append((self.y + 1, self.x + 1, cluster))
        self.grid[(self.y, self.x)] = cluster
        for extra in range(1, width):
            self.grid[(self.y, self.x + extra)] = ""
        self.x += width
        self.extent[self.y] = max(self.extent.get(self.y, 0), self.x)

    def row(self, row: int) -> str:
        last = max((x for (y, x) in self.grid if y == row), default=-1)
        return "".join(self.grid.get((row, x), " ") for x in range(last + 1))


# --------------------------------------------------------------------------
# Probe build and invocation

class Probe:
    def __init__(self, work: pathlib.Path, verbose: bool) -> None:
        self.work = work
        self.verbose = verbose
        self.binary = work / "parity-probe"
        self.shim: pathlib.Path | None = None
        self.shim_note = ""
        self.toolchain = ""
        self.count = 0
        self.env = dict(os.environ)
        tools = REPO / ".tools"
        self.env["PATH"] = os.pathsep.join([str(tools), str(tools / "usr/bin"), self.env.get("PATH", "")])

    def _run(self, argv: list[str], cwd: pathlib.Path, timeout: int, env: dict | None = None) -> subprocess.CompletedProcess:
        if self.verbose:
            print("+", " ".join(argv), file=sys.stderr)
        try:
            return subprocess.run(argv, cwd=cwd, env=env or self.env, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise HarnessError(f"cannot run {argv[0]}: {exc}") from exc

    def build(self) -> None:
        manifest = (REPO / "package.blood").read_text(encoding="utf-8")
        src_name = (re.search(r'\bsrc:\s*"([^"]+)"', manifest) or [None, "src"])[1]
        entry = (re.search(r'\bentry:\s*"([^"]+)"', manifest) or [None, "bloodtop.main"])[1]
        entry_fn = entry.rsplit(".", 1)[-1]
        src = self.work / src_name
        # The work directory must be fresh. Never delete an existing source tree.
        if pathlib.Path(src_name).name != src_name or src_name in ("", ".", ".."):
            raise HarnessError(f"unsafe package source directory: {src_name!r}")
        src.mkdir()
        with (self.work / "package.blood").open("x", encoding="utf-8") as fh:
            fh.write(manifest)
        skipped = []
        for path in sorted((REPO / src_name).glob("*.blood")):
            text = path.read_text(encoding="utf-8")
            if path.name.endswith("_tests.blood") or re.search(rf"^pub fn {re.escape(entry_fn)}\(", text, re.M):
                skipped.append(path.name)
                continue
            (src / path.name).write_text(text, encoding="utf-8")
        if not any(not name.endswith("_tests.blood") for name in skipped):
            raise HarnessError(f"no source file defines the package entry `{entry}`")
        shutil.copyfile(HERE / "probe/parity_probe.blood", src / "parity_probe.blood")
        blood = os.environ.get("BLOOD", "blood")
        version = self._run([blood, "-V"], self.work, 120)
        if version.returncode != 0:
            raise HarnessError(f"`{blood} -V` failed: {version.stderr.strip() or version.stdout.strip()}")
        self.toolchain = version.stdout.strip()
        built = self._run([blood, "build", "-o", self.binary.name], self.work, 900)
        if built.returncode != 0 or not self.binary.exists():
            raise HarnessError("probe build failed:\n" + built.stdout + built.stderr)
        compiler = os.environ.get("BLOOD_CC") or shutil.which("clang") or shutil.which("cc") or shutil.which("gcc")
        if not compiler:
            self.shim_note = "no C compiler for probe/statvfs_shim.c (set BLOOD_CC)"
            return
        shim = self.work / "statvfs_shim.so"
        try:
            made = self._run([compiler, "-shared", "-fPIC", "-O1", "-o", str(shim), str(HERE / "probe/statvfs_shim.c")], self.work, 300)
        except HarnessError as exc:
            self.shim_note = f"statvfs shim not built: {exc}"
            return
        if made.returncode != 0 or not shim.exists():
            self.shim_note = f"statvfs shim not built: {compiler} exited {made.returncode} " + " ".join(made.stderr.split())[:200]
            return
        self.shim = shim

    def run(self, op: str, lines: list[str], statvfs: pathlib.Path | None = None) -> dict:
        self.count += 1
        manifest = self.work / f"manifest-{self.count:02d}-{op}.tsv"
        for line in lines:
            if "\n" in line or "\r" in line:
                raise HarnessError("manifest fields cannot contain newlines")
        manifest.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        env = dict(self.env)
        env.pop("LD_PRELOAD", None)
        if statvfs is not None and self.shim is not None:
            env["LD_PRELOAD"] = str(self.shim)
            env["BLOODTOP_PARITY_STATVFS"] = str(statvfs)
        done = self._run([str(self.binary), op, str(manifest)], self.work, 120, env)
        if done.returncode != 0:
            raise HarnessError(f"probe `{op}` exited {done.returncode}: {done.stderr.strip() or done.stdout.strip()}")
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError as exc:
            raise HarnessError(f"probe `{op}` printed invalid JSON: {exc}") from exc


def mount(virtual: str, host: pathlib.Path, stage: int = 0) -> str:
    CONSUMED.add(host.resolve())
    if "\t" in virtual or "\t" in str(host):
        raise HarnessError("manifest paths cannot contain tabs")
    return f"file\t{stage}\t{virtual}\t{host}"


def mount_tree(root: pathlib.Path, rename: dict[str, tuple[int, str]] | None = None) -> list[str]:
    """Mount every file below `root` at the same absolute path; `.keep` marks an empty directory."""
    lines = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        virtual = "/" + path.relative_to(root).as_posix()
        if path.name == ".keep":
            CONSUMED.add(path.resolve())
            lines.append(f"dir\t0\t{virtual.rsplit('/', 1)[0]}")
            continue
        stage, virtual = (rename or {}).get(virtual, (0, virtual))
        lines.append(mount(virtual, path, stage))
    return lines


# --------------------------------------------------------------------------
# 1. IPv6 default route

def reference_route(dev: str, route4: str, route6: str) -> tuple[str, str]:
    """(interface, reason) per the fixture contract. Diagnostics only: expectations come from expected.json."""
    links = [line.split(":", 1)[0].strip() for line in dev.splitlines() if ":" in line]
    links = [name for name in links if name and name != "lo"]
    best, metric = "", None
    for line in route4.splitlines():
        f = line.split()
        if len(f) < 8 or f[1] != "00000000" or f[7] != "00000000" or f[0] not in links:
            continue
        if not int(f[3], 16) & 1 or not f[6].isdigit():
            continue
        if metric is None or int(f[6]) < metric:
            best, metric = f[0], int(f[6])
    if best:
        return best, f"IPv4 default route, metric {metric}"
    for line in route6.splitlines():
        f = line.split()
        if len(f) < 10 or f[0] != "0" * 32 or f[1] != "00" or f[-1] not in links or not int(f[8], 16) & 1:
            continue
        if metric is None or int(f[5], 16) < metric:
            best, metric = f[-1], int(f[5], 16)
    if best:
        return best, f"IPv6 ::/0 route in /proc/net/ipv6_route, metric 0x{metric:x}"
    return (links[0] if links else ""), "no default route in either family: first non-loopback link"


def run_net(probe: Probe, suite: Suite) -> None:
    suite.area = "ipv6-default-route"
    base = FIX / suite.area
    exp = read_json(base / "expected.json")
    dev = base / "root/proc/net/dev"
    where = f"{span('src/sample.blood', 'fn default_route(')}; only caller reads /proc/net/route at {at('src/sample.blood', 'default_route(std.sys.Fs.read_text')}"
    cases = [dict(c, derived=False) for c in exp["cases"]]
    cases.append({"id": "derived:root-tree", "route": "root/proc/net/route", "ipv6_route": "root/proc/net/ipv6_route", "derived": True})
    results = []
    for case in cases:
        got = probe.run("net", [mount("/proc/net/dev", dev), mount("/proc/net/route", base / case["route"]),
                                mount("/proc/net/ipv6_route", base / case["ipv6_route"])])
        results.append(got)
        want, reason = reference_route(read_text(dev), read_text(base / case["route"]), read_text(base / case["ipv6_route"]))
        if case["derived"]:
            note = f"not an expected.json case: expectation derived from the contract ({reason}); covers root/proc/net/route"
        else:
            if want != case["expected_default_interface"]:
                raise HarnessError(f"reference model disagrees with expected.json for {case['id']}")
            want = case["expected_default_interface"]
            note = f"contract: {reason}"
        if got["default_interface"] != want and got["interfaces"][:1] == [got["default_interface"]]:
            note += "; candidate answered with its no-default fallback, the first non-loopback link"
        suite.compare(f"case:{case['id']}", want, got["default_interface"], where, note)
    first = results[0]
    suite.compare("interfaces_in_order", exp["interfaces_in_order"], first["interfaces"], span("src/sample.blood", "fn network("))
    checks = exp["assertions"]
    suite.add("assert:default_selection_index",
              PASS if all(r["selected_0"] == r["default_interface"] for r in results) else FAIL,
              f"selected_interface(now, {checks['default_selection_index']}) is the default interface",
              sorted({f"{r['selected_0']} (default {r['default_interface']})" for r in results}),
              span("src/sample.blood", "fn selected_interface("))
    count = len(first["interfaces"])
    aggregate_ok = all(r["selected_aggregate"] == "" and r["aggregate_index"] == count + 1 and r["cycle_len"] == count + 2
                       and r["selected_wrap"] == r["default_interface"] for r in results)
    suite.add("assert:aggregate_selection_index", PASS if aggregate_ok else FAIL,
              f"aggregate is explicit at {checks['aggregate_selection_index']}; "
              f"{checks['selection_cycle_length']} wraps to the default",
              f"index {first['aggregate_index']} of {first['cycle_len']} returns {show(first['selected_aggregate'])} (aggregate); "
              f"index {first['cycle_len']} wraps to {show(first['selected_wrap'])}",
              span("src/sample.blood", "fn selected_interface("))
    loop_free = all("lo" not in r["interfaces"] and r["default_interface"] != "lo" for r in results)
    suite.add("assert:never_selects_loopback", PASS if loop_free else FAIL, "lo is never listed or selected",
              "lo absent from interfaces and defaults" if loop_free else "lo present", span("src/sample.blood", "fn network("))
    # Both assertions are about the IPv6 table; each is decided by the case that exercises it.
    by_id = {case["id"]: (case, result) for case, result in zip(cases, results)}
    fallback = first["interfaces"][0] if first["interfaces"] else ""
    for key, case_id, text, caveat in (
            ("requires_up_flag", "ipv6_ignores_down_flag_missing_iface_and_non_default_prefix",
             "an IPv6 ::/0 route without RTF_UP (0x1) is ignored even when its metric is lowest", ""),
            ("metric_parsed_hex_base16", "ipv4_has_only_subnet_route_uses_ipv6_lowest_metric",
             "IPv6 route metric is parsed base-16 and the lowest wins over file order",
             "the winning 0x3f0 contains a hexadecimal digit, so a decimal-only parser cannot select it over 0x400")):
        if not checks.get(key) or case_id not in by_id:
            continue
        case, result = by_id[case_id]
        if result["default_interface"] == case["expected_default_interface"]:
            suite.add(f"assert:{key}", PASS, text, f"{case_id} selects {show(result['default_interface'])}", "", caveat)
        elif result["default_interface"] == fallback:
            suite.add(f"assert:{key}", MISSING, text, "no IPv6 route parsing exists; /proc/net/ipv6_route is never read", where,
                      f"decided by case {case_id}; IPv4 RTF_UP and decimal metric handling are exercised by the IPv4 cases")
        else:
            suite.add(f"assert:{key}", FAIL, text, f"{case_id} selects {show(result['default_interface'])}", where, caveat)


# --------------------------------------------------------------------------
# 2. Stacked / Btrfs filesystem totals

PANEL_MOUNT = re.compile(r"^(?P<path>/.*?)  (?P<pct>\d+)% (?P<used>\d+)/(?P<total>\d+) (?P<unit>GiB|MiB)(?P<tail>.*)$")
PANEL_IO = re.compile(r"^ R(\d+) W(\d+) KiB/s( \(source\))?$")


def run_disk(probe: Probe, suite: Suite) -> None:
    suite.area = "disk-fs-totals"
    base = FIX / suite.area
    exp = read_json(base / "expected.json")
    statvfs = read_json(base / "statvfs.json")
    members = read_json(base / "btrfs-multidevice.json")
    table = probe.work / "statvfs.tsv"
    table.write_text("".join(f"{v['blocks']}\t{v['free_blocks']}\t{v['fragment_size']}\t{path}\n" for path, v in statvfs.items()), encoding="utf-8")
    lines = mount_tree(base / "root", {"/proc/diskstats-t0.txt": (0, "/proc/diskstats"), "/proc/diskstats-t1.txt": (1, "/proc/diskstats")})
    lines.append(f"arg\telapsed_ns\t{exp['assertions']['elapsed_ns']}")
    got = probe.run("disk", lines, table)
    suite.evidence["disk_panel_rows"] = got["panel"]
    suite.evidence["disk_mounts"] = got["mounts"]
    suite.evidence["disk_tracks"] = got["tracks"]

    mounts = {m["path"]: m for m in got["mounts"]}
    rates = {r["id"]: {"read": r["read_kib_s"], "write": r["write_kib_s"]} for r in got["rates"]}
    panel = {}
    for row in got["panel"]:
        match = PANEL_MOUNT.match(row)
        if match:
            panel[match["path"]] = match
    fn_mounts = span("src/mountinfo.blood", "fn disk_mounts(")
    pseudo = at("src/mountinfo.blood", "if id.starts_with(\"0:\")")
    rows_at = span("src/metrics.blood", "fn metric_lines(")

    suite.compare("mount-rows", [m["path"] for m in exp["expected_mounts"]], [m["path"] for m in got["mounts"]], fn_mounts,
                  "order, dedup by mount path, \\040 unescape, squashfs/NFS/non-root overlay skipped")
    leaked = [p for p in exp["skipped_mounts"] if p in mounts]
    suite.add("skipped-mounts", FAIL if leaked else PASS, f"not listed: {', '.join(exp['skipped_mounts'])}", f"listed: {', '.join(leaked)}" if leaked else "none listed", fn_mounts)

    first_with_id: dict[str, str] = {}
    for want in exp["expected_mounts"]:
        path = want["path"]
        tag = f"mount[{path}]"
        have = mounts.get(path)
        if have is None:
            suite.add(f"{tag}/row", FAIL, "mount row present", "row missing", fn_mounts)
            continue
        # I/O identity
        if "device_ids" in want:
            suite.compare(f"{tag}/device-ids", sorted(want["device_ids"]), sorted([have["id"]] if have["id"] else []), pseudo,
                          "multi-device Btrfs: only the mountinfo source device is resolved, its other members are never discovered")
        else:
            suite.compare(f"{tag}/device-id", want["device_id"], have["id"], pseudo)
        suite.compare(f"{tag}/source-only", want["source_only"], have["source_only"], at("src/mountinfo.blood", "source_only = !id.is_empty()"),
                      "an unresolvable pseudo source must still be flagged source-only" if want["source_only"] and not have["id"] else "")
        # Filesystem identity
        if want["fs_identity"].startswith("dev:"):
            suite.compare(f"{tag}/fs-identity", want["fs_identity"], f"dev:{have['id']}", fn_mounts,
                          "candidate keeps one id per mount (the block device major:minor); shown here with the fixture's dev: prefix")
        else:
            suite.add(f"{tag}/fs-identity", MISSING, want["fs_identity"],
                      f"no filesystem identity: pseudo id {want['pseudo_fs']} is " + (f"replaced by member device {have['id']}" if have["id"] else "dropped (source device unresolved)"),
                      f"{span('src/mountinfo.blood', 'struct DiskMount')}; {pseudo}")
        # Capacity (real capacity() via the statvfs shim)
        cap = want["capacity"]
        gib = 1 << 30
        want_cap = f"{cap['percent']}% {cap['used_bytes'] // gib}/{cap['total_bytes'] // gib} GiB"
        cap_note = f"fixture bytes {cap['used_bytes']}/{cap['total_bytes']}; the candidate only exposes whole GiB"
        row = panel.get(path)
        if not got["statvfs_shim"]:
            suite.add(f"{tag}/capacity", SKIP, want_cap, "not evaluated", span("src/metrics_linux.blood", "fn capacity("),
                      probe.shim_note or "statvfs shim not loaded")
        elif row is None:
            suite.add(f"{tag}/capacity", FAIL, want_cap, "no capacity row rendered", rows_at, cap_note)
        else:
            suite.compare(f"{tag}/capacity", want_cap, f"{row['pct']}% {row['used']}/{row['total']} {row['unit']}",
                          span("src/metrics_linux.blood", "fn capacity("), cap_note)
        # I/O
        owner = first_with_id.setdefault(have["id"], path) if have["id"] else None
        shared = owner is not None and owner != path
        if row is not None:
            tail = row["tail"]
            io = PANEL_IO.match(tail)
            if io:
                actual_io, how = {"read": int(io[1]), "write": int(io[2])}, f"panel row {show(row.group(0))}"
            elif tail == " shared I/O":
                actual_io, how = rates.get(have["id"]), f"panel row {show(row.group(0))}: shares device {have['id']} with {owner}"
            elif tail == " I/O --":
                actual_io, how = None, f"panel row {show(row.group(0))}"
            else:
                actual_io, how = f"unrecognised I/O field {show(tail)}", f"panel row {show(row.group(0))}"
        else:
            actual_io = rates.get(have["id"]) if have["id"] else None
            how = f"rate() over device {have['id'] or 'none'} (disk panel rows need the statvfs shim)"
        io_note = how
        if want.get("multi_device"):
            ids = sorted(want["device_ids"])
            io_note += "; contract sums members " + " + ".join(f"{i} {rates[i]['read']}/{rates[i]['write']}" for i in ids if i in rates)
        suite.compare(f"{tag}/io-kib-s", want["io_kib_s"], actual_io, f"{at('src/metrics.blood', 'now.disk_by_id.lookup(mount.id)')}; {pseudo}", io_note)
        if want.get("shared_io"):
            marked = (row is not None and row["tail"] == " shared I/O") if row is not None else shared
            suite.add(f"{tag}/shared-io-marker", PASS if marked and shared else FAIL, f"alias of {want['shares_io_with']}: marked shared I/O, no own I/O legend",
                      f"shares {have['id']} with {owner}; " + (f"tail {show(row['tail'])}" if row is not None else "no panel row"),
                      at("src/metrics.blood", "shared I/O"))

    totals = exp["unique_filesystem_totals"]
    suite.add("unique-filesystem-totals", MISSING,
              f"{totals['filesystem_count']} filesystems, total {totals['total_bytes']} B, used {totals['used_bytes']} B, "
              f"free {totals['free_bytes']} B; aliases add 0: {', '.join(totals['aliases_not_added'])}",
              "no unique-filesystem aggregate is computed anywhere; capacity exists only per mount row",
              f"{rows_at}; {span('src/compact.blood', 'fn disk_box(')}")

    phys = exp["physical_aggregate"]
    loop_at = at("src/sample.blood", "/sys/block/$name/device")
    suite.compare("physical-aggregate/eligible-devices", sorted(phys["eligible_devices"]), sorted(got["physical"]["devices"]), loop_at)
    counted = [d for d in phys["excluded_stacked_or_partition_entries"] if d in got["physical"]["devices"]]
    suite.add("physical-aggregate/excluded-entries", FAIL if counted else PASS, f"not counted: {', '.join(phys['excluded_stacked_or_partition_entries'])}",
              f"counted: {', '.join(counted)}" if counted else "none counted", loop_at)
    suite.compare("physical-aggregate/read-kib-s", phys["read_kib_s"], got["physical"]["read_kib_s"], loop_at)
    suite.compare("physical-aggregate/write-kib-s", phys["write_kib_s"], got["physical"]["write_kib_s"], loop_at)

    # Rate math for every diskstats entry, recomputed from the fixture text.
    def sectors(name: str) -> dict[str, tuple[int, int]]:
        out = {}
        for line in read_text(base / "root/proc" / name).splitlines():
            f = line.split()
            if len(f) >= 14:
                out[f"{f[0]}:{f[1]}"] = (int(f[5]), int(f[9]))
        return out
    t0, t1 = sectors("diskstats-t0.txt"), sectors("diskstats-t1.txt")
    elapsed = exp["assertions"]["elapsed_ns"]
    want_rates = {i: {"read": (t1[i][0] - t0[i][0]) * 512 * 10**9 // elapsed // 1024,
                      "write": (t1[i][1] - t0[i][1]) * 512 * 10**9 // elapsed // 1024} for i in t0}
    suite.compare("assert:parts_per_second", want_rates, rates, span("src/sample.blood", "fn rate("), exp["assertions"]["parts_per_second"])

    aliases = [m for m in exp["expected_mounts"] if m.get("shared_io")]
    tracks_per_id: dict[str, int] = {}
    for track in got["tracks"]:
        tracks_per_id[track["id"]] = tracks_per_id.get(track["id"], 0) + 1
    legend_ok = all(tracks_per_id.get(mounts[m["path"]]["id"], 0) == 1 for m in aliases if m["path"] in mounts) and \
        all((panel[m["path"]]["tail"] == " shared I/O") for m in aliases if m["path"] in panel)
    suite.add("assert:subvolume_alias_io_legend", PASS if legend_ok else FAIL, exp["assertions"]["subvolume_alias_io_legend"],
              f"{len(aliases)} aliases marked shared I/O; I/O histories per device id: {show(tracks_per_id)}", span("src/disk_history.blood", "fn update_disk_tracks("))
    keyed = all(n == 1 for n in tracks_per_id.values()) and all(t["id"] for t in got["tracks"])
    suite.add("assert:cache_keyed_by_device_identity_not_mount_path", PASS if keyed else FAIL, "one I/O history per device identity",
              [f"{t['id']} -> {t['path']}" for t in got["tracks"]], span("src/disk_history.blood", "fn update_disk_tracks("))
    ids_by_name = {d["name"]: d["id"] for d in got["disk_ids"]}
    resolved = {}
    expected_by_path = {w["path"]: w for w in exp["expected_mounts"]}
    for m in got["mounts"]:
        want = expected_by_path.get(m["path"])
        # Unexpected paths are already reported by mount-rows; do not try
        # to infer fixture metadata for them or abort the remaining checks.
        if want is None:
            continue
        if want.get("pseudo_fs") in members:
            resolved.setdefault(want["pseudo_fs"], sorted({n for n, i in ids_by_name.items() if i == m["id"] and not n.startswith("mapper/")}))
    want_members = {k: sorted(v) for k, v in exp["assertions"]["btrfs_multi_device_members"].items()}
    suite.add("assert:btrfs_multi_device_members", PASS if resolved == want_members else MISSING, want_members,
              resolved if resolved == want_members else f"no member discovery, mount source device only: {show(resolved)}", pseudo)
    raid = next(m for m in exp["expected_mounts"] if m.get("multi_device"))
    raid_row = panel.get(raid["path"])
    raid_io = PANEL_IO.match(raid_row["tail"]) if raid_row is not None else None
    raid_actual = {"read": int(raid_io[1]), "write": int(raid_io[2])} if raid_io else rates.get(mounts.get(raid["path"], {}).get("id", ""))
    suite.compare("assert:btrfs_multi_device_io_counts_members_once", raid["io_kib_s"], raid_actual, pseudo,
                  f"{raid['path']}: every member counted exactly once")


# --------------------------------------------------------------------------
# 3. Per-core sensor mapping

def run_sensors(probe: Probe, suite: Suite) -> None:
    suite.area = "per-core-sensors"
    base = FIX / suite.area
    exp = read_json(base / "expected.json")
    got = probe.run("sensors", mount_tree(base / "root"))
    box = Raster(150, 12).feed(got["cpu_box"])
    box_rows = [box.row(r).rstrip() for r in range(12)]
    suite.evidence["cpu_thermal_text"] = got["thermal_text"]
    suite.evidence["cpu_summary"] = got["cpu_summary"]
    suite.evidence["cpu_name"] = got["cpu_name"]
    suite.evidence["cpu_box_rows"] = box_rows
    thermal = span("src/cpu_thermal.blood", "fn cpu_thermal_text(")
    label_filter = at("src/cpu_thermal.blood", "!label.starts_with(\"Tccd\")")
    track = span("src/core_history.blood", "struct CoreTrack")

    want_ids = [str(i) for i in exp["logical_cpu_ids_in_proc_stat"]]
    suite.compare("logical-cpu-ids", want_ids, got["proc_stat_ids"], span("src/sample.blood", "fn cpu("))
    suite.compare("core-rows", want_ids, got["core_track_ids"], span("src/core_history.blood", "fn update_cores("), "rendered core rows keep the sparse logical ids")
    invented = [i for i in exp["missing_topology_cpu"] if i in got["core_track_ids"]]
    suite.add("missing-topology-cpu", FAIL if invented else PASS, f"not invented: cpu{', cpu'.join(exp['missing_topology_cpu'])}",
              f"invented: cpu{', cpu'.join(invented)}" if invented else "none invented", span("src/core_history.blood", "fn update_cores("))

    box_text = "\n".join(box_rows)
    per_core_shown = "Core" in got["thermal_text"] or "Core" in box_text
    for cpu, want in exp["per_core"].items():
        if want is None:
            suite.add(f"per-core:cpu{cpu}", FAIL if per_core_shown else PASS, "unavailable (no substitute)", "unavailable",
                      "", "holds trivially: the candidate reports no per-core sensor for any CPU")
        else:
            suite.add(f"per-core:cpu{cpu}", MISSING, f"package {want['package']} core {want['core']}: {want['temp_mc']} mC from {want['source']}",
                      "no per-core sensor value", f"{label_filter} (`Core N` labels are skipped); {track} (no sensor field)")

    tokens = [t for t in got["thermal_text"].split("  ") if t]
    pool = list(tokens)
    for item in exp["package_aggregates_must_not_map_to_cores"]:
        want = f"{item['label']} {item['temp_mc'] // 1000}C"
        found = want in pool
        if found:
            pool.remove(want)
        suite.add(f"aggregate:{item['chip']}/{item['label']}", PASS if found else FAIL, f"aggregate reading {show(want)} ({item['temp_mc']} mC)",
                  show(want) if found else f"absent from {show(got['thermal_text'])}", thermal, "shown as a labelled aggregate, whole degrees")
    checks = exp["assertions"]
    gaps = {"duplicate_core_labels_disambiguated_by_package": "Core N labels are joined to the package named by the same chip's Package id label",
            "smt_siblings_share_physical_core_sensor": "both SMT siblings of a physical core report that core's sensor"}
    for key, text in gaps.items():
        if checks.get(key):
            suite.add(f"assert:{key}", MISSING, text, "no topology/hwmon join exists; /sys/devices/system/cpu/cpuN/topology is never read",
                      f"{thermal}; {track}")
    if checks.get("sparse_logical_ids_preserved"):
        suite.compare("assert:sparse_logical_ids_preserved", want_ids, got["core_track_ids"], span("src/core_history.blood", "fn update_cores("))
    trivial = "holds trivially: no per-core sensor values exist, so nothing can be substituted"
    for key in ("k10temp_and_zenpower_never_per_core", "package_or_ccd_never_substituted_for_missing_core"):
        if checks.get(key):
            suite.add(f"assert:{key}", FAIL if per_core_shown else PASS, "aggregate sensors are never shown as per-core values",
                      "no per-core temperature rendered" if not per_core_shown else "per-core label rendered", thermal, trivial)


# --------------------------------------------------------------------------
# 4. Unicode grapheme width rendering

def self_test(data: dict) -> None:
    for case in data["cases"]:
        if clusters(case["text"]) != case["graphemes"]:
            raise HarnessError(f"runner segmentation disagrees with cases.json for {case['id']}")
        if cells(case["text"]) != case["cells"]:
            raise HarnessError(f"runner width disagrees with cases.json for {case['id']}")


def whole_clusters(text: str, source: str) -> bool:
    """True when `text` is a prefix of `source` that ends on a grapheme boundary."""
    prefix = ""
    for cluster in clusters(source):
        if prefix == text:
            break
        prefix += cluster
    return prefix == text


def run_text(probe: Probe, suite: Suite) -> None:
    suite.area = "unicode-grapheme-width"
    data = read_json(FIX / suite.area / "cases.json")
    self_test(data)
    render = {r["id"]: r for r in data["rendering_assertions"]}
    outline, footer, process, frames = (render[k] for k in ("outline_title_exact_cells", "footer_padding_exact_cells",
                                                            "process_row_column_alignment", "panel_frame_sizes"))
    lines = []
    for case in data["cases"]:
        if "\t" in case["text"] or "\x1f" in case["text"]:
            raise HarnessError("fixture text cannot contain tab or unit separator")
        lines.append(f"cells\t{case['id']}\t{','.join(case['fits'])}\t{case['text']}")
    lines.append(f"outline\toutline\t{outline['box_width']}\t{outline['label']}")
    lines.append(f"footer\tfooter\t{footer['width']}\t{footer['footer']}")
    lines.append(f"process\tprocess\t{process['width']}\t{process['process_name']}")
    for width, height in frames["sizes"]:
        lines.append(f"frame\tascii:{width}x{height}\t{width},{height}\tworker-ascii\x1fplain ascii notice")
        lines.append(f"frame\tgraphemes:{width}x{height}\t{width},{height}\t{process['process_name']}\x1f{footer['footer']}")
    got = {c["id"]: c for c in probe.run("text", lines)["cases"]}

    count_at = span("src/layout.blood", "fn cell_count(")
    fit_at = span("src/layout.blood", "fn fit_cells(")
    for case in data["cases"]:
        have = got[case["id"]]
        suite.compare(f"case:{case['id']}/cells", case["cells"], have["cells"], count_at,
                      f"{show(case['text'])}: the candidate's count equals the number of scalars" if have["cells"] != case["cells"] and have["cells"] == len(case["text"]) else "")
        fits = {str(f["width"]): f["text"] for f in have["fits"]}
        for width, want in case["fits"].items():
            actual = fits[width]
            note = ""
            if actual != want:
                problems = []
                if not whole_clusters(actual, case["text"]):
                    problems.append("splits a grapheme cluster")
                if cells(actual) > int(width):
                    problems.append(f"occupies {cells(actual)} cells")
                note = "; ".join(problems) or "stops short of the longest fitting prefix"
            suite.compare(f"case:{case['id']}/fit:{width}", want, actual, fit_at, note)

    # outline(): top border of a 3-row box
    drawn = Raster(outline["box_width"] + 64, 3).feed(got["outline"]["output"])
    top = drawn.row(0)
    out_at = span("src/layout.blood", "fn outline(")
    suite.evidence["outline_top_border"] = top
    suite.compare("render:outline_title_exact_cells/top-border-cells", outline["expected_top_border_cells"], cells(top), out_at,
                  f"label {show(outline['label'])} is {outline['label_cells']} cells and {len(outline['label'])} scalars")
    suite.compare("render:outline_title_exact_cells/rule-dashes", outline["rule_dashes"], max(top.count("─") - 2, 0), at("src/layout.blood", "let rule = std.text.repeat"))

    # footer: fit + pad, the two statements wide_frame() uses
    line = got["footer"]["output"]
    foot_at = f"{at('src/layout.blood', 'let footer = fit(prompt(v), width)')}-{at('src/layout.blood', 'width - cell_count(footer)').rsplit(':', 1)[-1]}"
    suite.evidence["footer_line"] = line
    suite.compare("render:footer_padding_exact_cells/line-cells", footer["expected_line_cells"], cells(line), foot_at,
                  "probe repeats wide_frame()'s footer statements at the fixture width (the real frame needs 88+ columns)")
    suite.compare("render:footer_padding_exact_cells/trailing-spaces", footer["expected_trailing_spaces"], len(line) - len(line.rstrip(" ")), foot_at)

    # process row
    rows = got["process"]["lines"]
    header, row = rows[0], rows[1]
    proc_at = f"{at('src/process_view.blood', 'fit_cells(p.name, prog)')}-{at('src/process_view.blood', 'lines.push(fit_cells(line, width))').rsplit(':', 1)[-1]}"
    suite.evidence["process_rows"] = rows[:2]
    suite.compare("render:process_row_column_alignment/row-cells", process["must_have_exact_display_width"], cells(row), proc_at,
                  f"name {show(process['process_name'])}; the row is {len(row)} scalars and {cells(row)} cells")
    suite.compare("render:process_row_column_alignment/cpu-column-right-edge", cells(header), cells(row.rstrip()), proc_at,
                  f"CPU value must end under the header's CPU% (header ends at cell {cells(header)})")
    intact = process["process_name"] in row and clusters(row) == [c for c in clusters(row) if oracle.cluster_width(c) > 0]
    suite.add("render:process_row_column_alignment/no-split-grapheme", PASS if intact else FAIL, "name rendered as whole grapheme clusters",
              "whole clusters" if intact else f"split in {show(row)}", proc_at)

    # full frames
    frame_at = f"{span('src/layout.blood', 'fn task_box(')}; {foot_at}"
    for width, height in frames["sizes"]:
        for kind in ("ascii", "graphemes"):
            have = got[f"{kind}:{width}x{height}"]
            raster = Raster(width, height).feed(have["output"])
            widest = max(raster.extent.values(), default=0)
            ok = not raster.overflow and not raster.bad_cursor and widest <= width
            detail = f"widest row {widest} cells, {len(raster.bad_cursor)} cursor positions out of bounds"
            if raster.overflow:
                y, x, cluster = raster.overflow[0]
                detail += f"; {len(raster.overflow)} clusters past column {width}, first {show(cluster)} at row {y} col {x}"
            note = "synthetic dashboard, ASCII names (control)" if kind == "ascii" else \
                f"synthetic dashboard with process name {show(process['process_name'])} and footer text {show(footer['footer'])}"
            suite.add(f"render:panel_frame_sizes/{width}x{height}/{kind}", PASS if ok else FAIL,
                      f"every cursor column and row extent within {width} cells", detail, "" if ok else frame_at, note)


# --------------------------------------------------------------------------
# Reporting

def git(*args: str) -> str:
    try:
        done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def summarise(checks: list[dict]) -> dict[str, dict[str, int]]:
    table: dict[str, dict[str, int]] = {}
    for check in checks:
        row = table.setdefault(check["area"], {PASS: 0, FAIL: 0, MISSING: 0, SKIP: 0})
        row[check["status"]] += 1
    return table


def print_checks(checks: list[dict], detailed: set[str], listed: set[str]) -> None:
    """One line per check in `listed`, with expected/actual/source for those in `detailed`."""
    area = None
    for check in checks:
        if check["id"] not in listed:
            continue
        if check["area"] != area:
            area = check["area"]
            print(f"\n== {area}")
        print(f"{check['status']:<7} {check['id']}")
        if check["id"] in detailed:
            print(f"        expected: {show(check['expected'])}")
            print(f"        actual:   {show(check['actual'])}")
            if check["pointer"]:
                print(f"        at:       {check['pointer']}")
            if check["note"]:
                print(f"        note:     {check['note']}")


def cell(value) -> str:
    return show(value).replace("|", "\\|").replace("\n", " ")


def write_markdown(path: pathlib.Path, meta: dict, checks: list[dict]) -> None:
    out = ["# Parity fixture results", "",
           f"- candidate: `{meta['candidate']}`{' (uncommitted changes under src/)' if meta['dirty'] else ''}",
           f"- toolchain: `{meta['toolchain']}`",
           f"- fixture files consumed: {meta['fixture_files_consumed']}/{meta['fixture_files_total']}", "",
           "| Area | PASS | FAIL | MISSING | SKIP |", "|---|---:|---:|---:|---:|"]
    for area, row in summarise(checks).items():
        out.append(f"| {area} | {row[PASS]} | {row[FAIL]} | {row[MISSING]} | {row[SKIP]} |")
    out += ["", "## Checks that do not pass", "", "| Check | Status | Expected | Actual | Source | Note |", "|---|---|---|---|---|---|"]
    for check in checks:
        if check["status"] != PASS:
            out.append(f"| `{check['id']}` | {check['status']} | {cell(check['expected'])} | {cell(check['actual'])} | {check['pointer']} | {check['note']} |")
    out += ["", "## Passing checks", ""]
    out += [f"- `{check['id']}`" + (f" ({check['note']})" if check["note"] else "") for check in checks if check["status"] == PASS]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def create_work(path: pathlib.Path) -> pathlib.Path:
    """Claim a brand-new explicit scratch directory, never reuse existing data."""
    if path.is_symlink():
        raise HarnessError(f"--work must not be a symlink: {path}")
    work = path.resolve()
    if work == REPO or REPO in work.parents:
        raise HarnessError(f"--work must be outside the repository: {work}")
    try:
        # mkdir is exclusive: an existing empty dir, source tree, or symlink
        # is not ours, and concurrent runs cannot claim the same path.
        work.mkdir()
    except OSError as exc:
        raise HarnessError(f"--work must be a new directory with an existing parent: {work}: {exc}") from exc
    return work


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--strict", action="store_true", help="exit 1 unless every check passes (ignore known-gaps.json)")
    parser.add_argument("--update-known-gaps", action="store_true", help="rewrite known-gaps.json from this run")
    parser.add_argument("--known-gaps", type=pathlib.Path, default=HERE / "known-gaps.json")
    parser.add_argument("--work", type=pathlib.Path, help="new scratch build directory to retain (must not exist; default: a temporary directory under $TMPDIR)")
    parser.add_argument("--json", type=pathlib.Path, help="write full results as JSON")
    parser.add_argument("--markdown", type=pathlib.Path, help="write a Markdown report")
    parser.add_argument("-v", "--verbose", action="store_true", help="list every check with expected/actual, and the commands run")
    args = parser.parse_args()

    temporary = None
    suite = Suite()
    try:
        if args.work:
            work = create_work(args.work)
        else:
            temporary = tempfile.TemporaryDirectory(prefix="bloodtop-parity-")
            work = pathlib.Path(temporary.name)
        probe = Probe(work, args.verbose)
        probe.build()
        for run in (run_net, run_disk, run_sensors, run_text):
            run(probe, suite)
    except HarnessError as exc:
        print(f"parity harness error: {exc}", file=sys.stderr)
        return 2
    except Exception:  # noqa: BLE001 - a crash in the harness is not a parity result
        import traceback
        traceback.print_exc()
        print("parity harness error: unexpected failure above", file=sys.stderr)
        return 2
    finally:
        if temporary is not None:
            temporary.cleanup()

    checks = suite.checks
    fixture_files = {p.resolve() for p in FIX.rglob("*") if p.is_file()}
    unused = sorted(str(p.relative_to(FIX)) for p in fixture_files - CONSUMED)
    head = git("rev-parse", "HEAD") or "unknown"
    meta = {"candidate": head, "dirty": bool(git("status", "--porcelain", "--", "src", "package.blood")),
            "toolchain": probe.toolchain, "fixture_files_total": len(fixture_files),
            "fixture_files_consumed": len(fixture_files & CONSUMED), "fixture_files_unused": unused,
            "statvfs_shim": probe.shim is not None}
    current = {c["id"]: c["status"] for c in checks if c["status"] in (FAIL, MISSING)}
    recorded = {}
    if args.known_gaps.exists():
        recorded = json.loads(args.known_gaps.read_text(encoding="utf-8")).get("gaps", {})
    known = {} if args.update_known_gaps else recorded
    skipped = {c["id"] for c in checks if c["status"] == SKIP}
    new = sorted(i for i in current if i not in known)
    changed = sorted(i for i in current if i in known and known[i] != current[i])
    closed = sorted(i for i in known if i not in current and i not in skipped)
    everything = {c["id"] for c in checks}
    if args.verbose:
        print_checks(checks, everything, everything)
    elif args.strict or args.update_known_gaps:
        print_checks(checks, set(current) | skipped, everything)
    else:
        print_checks(checks, set(new) | set(changed) | skipped, set(new) | set(changed) | skipped)
    print("\n== summary")
    totals = {PASS: 0, FAIL: 0, MISSING: 0, SKIP: 0}
    for area, row in summarise(checks).items():
        print(f"{area:<24} PASS {row[PASS]:>3}  FAIL {row[FAIL]:>3}  MISSING {row[MISSING]:>3}  SKIP {row[SKIP]:>3}")
        for key in totals:
            totals[key] += row[key]
    print(f"{'total':<24} PASS {totals[PASS]:>3}  FAIL {totals[FAIL]:>3}  MISSING {totals[MISSING]:>3}  SKIP {totals[SKIP]:>3}   ({len(checks)} checks)")
    print(f"candidate {head[:12]}{' +uncommitted src changes' if meta['dirty'] else ''}; {probe.toolchain}; "
          f"fixture files consumed {meta['fixture_files_consumed']}/{meta['fixture_files_total']}")
    if unused:
        print(f"fixture files not consumed: {unused}")

    if args.update_known_gaps:
        args.known_gaps.write_text(json.dumps({
            "schema": 1,
            "about": "Contract checks the candidate does not meet yet. Expectations live in fixtures/; this file only records "
                     "which of them are known to fail, so a run can tell a regression from a known gap. "
                     "Remove entries as the gaps are closed (`just parity --update-known-gaps`).",
            "recorded_against": head,
            # A check that could not be evaluated in this run keeps whatever was recorded for it.
            "gaps": dict(sorted({**current, **{i: recorded[i] for i in skipped if i in recorded}}.items())),
        }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"wrote {args.known_gaps} ({len(current)} gaps)")
        known, new, changed, closed = current, [], [], []
    result = {"meta": meta, "totals": totals, "known_gaps": {"new": new, "changed": changed, "closed": closed},
              "evidence": suite.evidence, "checks": checks}
    if args.json:
        args.json.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.markdown:
        write_markdown(args.markdown, meta, checks)

    if args.strict:
        failing = totals[FAIL] + totals[MISSING] + totals[SKIP]
        print(f"strict: {failing} checks do not pass" if failing else "strict: all checks pass")
        return 1 if failing else 0
    for label, ids in (("new failure (not in known-gaps.json)", new), ("status changed since known-gaps.json", changed)):
        for check_id in ids:
            print(f"{label}: {check_id} is {current[check_id]}" + (f", recorded {known[check_id]}" if check_id in known else ""))
    for check_id in closed:
        print(f"known gap now passes: {check_id} (run with --update-known-gaps to record it)")
    if new or changed:
        print(f"parity: {len(new) + len(changed)} unexpected result(s) against {len(known)} known gaps")
        return 1
    print(f"parity: no unexpected results ({totals[PASS]} passing, {len(current)} known gaps remain, {len(closed)} closed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
