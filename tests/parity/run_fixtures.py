#!/usr/bin/env python3
"""Standalone read-only self-check/oracle for Bloodtop Preview 8 parity fixtures.

Uses only the Python standard library. Recomputes the expected outputs for the
four documented open-gap fixture sets and asserts every expected.json/cases.json
entry is internally consistent. Does not touch /proc, /sys, ~/repos/bloodtop or
any user configuration.
"""
from __future__ import annotations

import json
import pathlib
import sys
import unicodedata

ROOT = pathlib.Path(__file__).resolve().parent
FIX = ROOT / "fixtures"


def read_json(path: pathlib.Path):
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def read_text(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def check_ipv6() -> str:
    base = FIX / "ipv6-default-route"
    exp = read_json(base / "expected.json")
    dev = read_text(base / "root/proc/net/dev")
    interfaces = []
    for line in dev.splitlines():
        if ":" not in line:
            continue
        name = line.split(":", 1)[0].strip()
        if name and name != "lo":
            interfaces.append(name)
    assert interfaces == exp["interfaces_in_order"], interfaces
    links = {name: True for name in interfaces}

    def pick_v4(text: str) -> str:
        best, best_metric = "", None
        for line in text.splitlines():
            f = line.split()
            if len(f) < 8 or f[1] != "00000000" or f[7] != "00000000":
                continue
            if f[0] not in links:
                continue
            flags = int(f[3], 16)
            if not (flags & 1):
                continue
            try:
                metric = int(f[6], 10)
            except ValueError:
                continue
            if best == "" or metric < best_metric:
                best, best_metric = f[0], metric
        return best

    def pick_v6(text: str) -> str:
        best, best_metric = "", None
        for line in text.splitlines():
            f = line.split()
            if len(f) < 10:
                continue
            if f[0] != "0" * 32 or f[1] != "00":
                continue
            if f[-1] not in links:
                continue
            flags = int(f[8], 16)
            if not (flags & 1):
                continue
            metric = int(f[5], 16)
            if best == "" or metric < best_metric:
                best, best_metric = f[-1], metric
        return best

    for case in exp["cases"]:
        v4 = read_text(base / case["route"])
        v6 = read_text(base / case["ipv6_route"])
        chosen = pick_v4(v4) or pick_v6(v6) or interfaces[0]
        assert chosen == case["expected_default_interface"], (case["id"], chosen)
    assert exp["assertions"]["default_selection_index"] == 0
    assert exp["assertions"]["aggregate_selection_index"] == "interfaces.len()+1"
    assert exp["assertions"]["selection_cycle_length"] == "interfaces.len()+2"
    return f"ipv6-default-route: {len(exp['cases'])} cases PASS"


def check_disk() -> str:
    base = FIX / "disk-fs-totals"
    root = base / "root"
    exp = read_json(base / "expected.json")
    statvfs = read_json(base / "statvfs.json")
    members = read_json(base / "btrfs-multidevice.json")

    def parse_diskstats(name: str):
        out, name_to_id = {}, {}
        for line in read_text(root / "proc" / name).splitlines():
            f = line.split()
            if len(f) < 14:
                continue
            key = f"{f[0]}:{f[1]}"
            dev = f[2]
            out[key] = {"name": dev, "sectors_read": int(f[5]), "sectors_written": int(f[9])}
            name_to_id[dev] = key
        for dm_name in sorted((root / "sys/block").glob("dm-*/dm/name")):
            alias = dm_name.read_text(encoding="utf-8").strip()
            dev = dm_name.parent.parent.name
            if dev in name_to_id:
                name_to_id[f"mapper/{alias}"] = name_to_id[dev]
        return out, name_to_id

    t0, name_to_id = parse_diskstats("diskstats-t0.txt")
    t1, _ = parse_diskstats("diskstats-t1.txt")
    elapsed = exp["assertions"]["elapsed_ns"]

    def rate_kib(dev_id: str, field: str) -> int:
        delta = t1[dev_id][field] - t0[dev_id][field]
        assert delta >= 0
        value = delta * 512 * 1_000_000_000 // elapsed // 1024
        assert delta * 512 * 1_000_000_000 % (elapsed * 1024) == 0
        return value

    def unescape(path: str) -> str:
        return path.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")

    # Minimal reference implementation of the contract (not the repo code).
    mounts = []
    seen = set()
    for line in read_text(root / "proc/self/mountinfo").splitlines():
        f = line.split()
        if len(f) < 8:
            continue
        try:
            sep = f.index("-")
        except ValueError:
            continue
        if sep + 2 >= len(f):
            continue
        kind, source = f[sep + 1], f[sep + 2]
        path = unescape(f[4])
        if kind == "squashfs" or (not source.startswith("/dev/") and not (kind == "overlay" and path == "/")):
            continue
        if path in seen:
            continue
        seen.add(path)
        pseudo = f[2]
        if pseudo.startswith("0:"):
            dev_id = name_to_id.get(source[5:], "")
            source_only = True
            fs_id = f"btrfs:{pseudo}"
        else:
            dev_id = pseudo
            source_only = False
            fs_id = f"dev:{dev_id}"
        mounts.append({"path": path, "kind": kind, "pseudo_fs": pseudo, "fs_identity": fs_id,
                       "device_id": dev_id, "source_only": source_only})

    expected_by_path = {m["path"]: m for m in exp["expected_mounts"]}
    assert [m["path"] for m in mounts] == [m["path"] for m in exp["expected_mounts"]]
    for m in mounts:
        e = expected_by_path[m["path"]]
        assert m["kind"] == e["kind"], (m, e)
        assert m["fs_identity"] == e["fs_identity"], (m, e)
        assert m["source_only"] == e["source_only"], (m, e)
        if "device_id" in e:
            assert m["device_id"] == e["device_id"], (m, e)
        sv = statvfs[m["path"]]
        total = sv["blocks"] * sv["fragment_size"]
        used = (sv["blocks"] - sv["free_blocks"]) * sv["fragment_size"]
        pct = (sv["blocks"] - sv["free_blocks"]) * 100 // sv["blocks"]
        assert total == e["capacity"]["total_bytes"], (m["path"], total)
        assert used == e["capacity"]["used_bytes"], (m["path"], used)
        assert pct == e["capacity"]["percent"], (m["path"], pct)
        if "device_ids" in e:
            want_members = sorted(members[m["pseudo_fs"]])
            got_ids = sorted(name_to_id[x] for x in want_members)
            assert sorted(e["device_ids"]) == got_ids, (e["device_ids"], got_ids)
            io = {"read": sum(rate_kib(i, "sectors_read") for i in set(got_ids)),
                  "write": sum(rate_kib(i, "sectors_written") for i in set(got_ids))}
            assert io == e["io_kib_s"], (m["path"], io, e["io_kib_s"])
        elif e.get("io_kib_s") is None:
            assert m["device_id"] == "", m
            assert e["source_only"] is True
        else:
            devs = members.get(m["pseudo_fs"]) if m["pseudo_fs"].startswith("0:") else None
            ids = sorted({name_to_id[x] for x in devs}) if devs else [m["device_id"]]
            io = {"read": sum(rate_kib(i, "sectors_read") for i in ids),
                  "write": sum(rate_kib(i, "sectors_written") for i in ids)}
            assert io == e["io_kib_s"], (m["path"], io, e["io_kib_s"])

    skipped = {" /mnt/nas ", "/mnt/nas", "/var/lib/docker/overlay2/abc/merged"}
    assert set(exp["skipped_mounts"]) == {"/mnt/nas", "/var/lib/docker/overlay2/abc/merged"}
    for path in exp["skipped_mounts"]:
        assert path not in {m["path"] for m in mounts}

    fs_totals = {}
    for m in mounts:
        sv = statvfs[m["path"]]
        total = sv["blocks"] * sv["fragment_size"]
        used = (sv["blocks"] - sv["free_blocks"]) * sv["fragment_size"]
        fs_totals.setdefault(m["fs_identity"], (total, used))
        assert fs_totals[m["fs_identity"]] == (total, used), ("alias capacity mismatch", m["path"])
    u = {
        "filesystem_count": len(fs_totals),
        "total_bytes": sum(v[0] for v in fs_totals.values()),
        "used_bytes": sum(v[1] for v in fs_totals.values()),
    }
    u["free_bytes"] = u["total_bytes"] - u["used_bytes"]
    for key, val in exp["unique_filesystem_totals"].items():
        if key in u:
            assert u[key] == val, (key, u[key], val)
    assert exp["unique_filesystem_totals"]["aliases_not_added"] == ["/home", "/.snapshots"]

    # Physical aggregate only counts leaf block devices with /sys/block/<name>/device.
    eligible, excluded = [], []
    for dev_id, info in t0.items():
        dev = info["name"]
        if (root / "sys/block" / dev / "device").is_dir():
            eligible.append(dev)
        else:
            excluded.append(dev)
    assert sorted(eligible) == sorted(exp["physical_aggregate"]["eligible_devices"]), eligible
    assert sorted(excluded) == sorted(exp["physical_aggregate"]["excluded_stacked_or_partition_entries"]), excluded
    agg_r = sum(rate_kib(name_to_id[d], "sectors_read") for d in eligible)
    agg_w = sum(rate_kib(name_to_id[d], "sectors_written") for d in eligible)
    assert agg_r == exp["physical_aggregate"]["read_kib_s"], agg_r
    assert agg_w == exp["physical_aggregate"]["write_kib_s"], agg_w
    return f"disk-fs-totals: {len(mounts)} mounts, {u['filesystem_count']} filesystems, physical {agg_r}/{agg_w} KiB/s PASS"


def check_sensors() -> str:
    base = FIX / "per-core-sensors"
    root = base / "root"
    exp = read_json(base / "expected.json")
    proc_ids = []
    for line in read_text(root / "proc/stat").splitlines():
        if line.startswith("cpu") and line[3:4].isdigit():
            proc_ids.append(int(line.split()[0][3:]))
    assert proc_ids == exp["logical_cpu_ids_in_proc_stat"], proc_ids

    chips = {}
    for chip_dir in sorted((root / "sys/class/hwmon").iterdir()):
        if not chip_dir.is_dir():
            continue
        name = read_text(chip_dir / "name").strip()
        labels = {}
        for label_path in sorted(chip_dir.glob("temp*_label")):
            idx = label_path.name[len("temp"):-len("_label")]
            label = read_text(label_path).strip()
            inp = chip_dir / f"temp{idx}_input"
            value = int(read_text(inp).strip()) if inp.exists() and read_text(inp).strip() else None
            labels[label] = {"temp_mc": value, "source": f"{chip_dir.name}/temp{idx}"}
        chips[chip_dir.name] = {"name": name, "labels": labels}

    # Build package -> chip mapping from coretemp "Package id P" labels.
    coretemp_pkg = {}
    for cid, chip in chips.items():
        if chip["name"] != "coretemp":
            continue
        for label, info in chip["labels"].items():
            if label.startswith("Package id "):
                coretemp_pkg[int(label.split()[-1])] = (cid, chip)
    assert sorted(coretemp_pkg) == [0, 1], coretemp_pkg

    got = {}
    for cpu in proc_ids:
        topo = root / f"sys/devices/system/cpu/cpu{cpu}/topology"
        if not topo.is_dir():
            got[str(cpu)] = None
            continue
        pkg = int(read_text(topo / "physical_package_id").strip())
        core = int(read_text(topo / "core_id").strip())
        chip_id, chip = coretemp_pkg[pkg]
        sensor = chip["labels"].get(f"Core {core}")
        if sensor is None or sensor["temp_mc"] is None:
            got[str(cpu)] = None
        else:
            got[str(cpu)] = {"package": pkg, "core": core, "temp_mc": sensor["temp_mc"],
                             "source": sensor["source"]}
    assert got == exp["per_core"], (got, exp["per_core"])

    # Aggregate-only hwmon labels must exist in chips and never be per-core sources.
    agg_sources = set()
    for chip_id, chip in chips.items():
        for label, info in chip["labels"].items():
            if label in ("Tctl", "Tdie", "Tccd1") or label.startswith("Package id "):
                agg_sources.add((chip_id, label, info["temp_mc"]))
    for item in exp["package_aggregates_must_not_map_to_cores"]:
        assert (item["chip"], item["label"], item["temp_mc"]) in agg_sources, item
    for value in got.values():
        if value is not None:
            assert value["source"].startswith(("hwmon0/temp", "hwmon3/temp"))
            assert chips[value["source"].split("/")[0]]["name"] == "coretemp"

    # Missing topology IDs (11, 15) must not be invented.
    for missing in exp["missing_topology_cpu"]:
        assert missing not in got and not (root / f"sys/devices/system/cpu/cpu{missing}/topology").is_dir()
    for cid in exp["unavailable_without_substitution"]:
        key = cid[3:] if cid.startswith("cpu") else cid
        assert got[key] is None, (cid, got.get(key))
    return f"per-core-sensors: {len(proc_ids)} logical CPUs, {sum(1 for v in got.values() if v)} mapped, 2 unavailable PASS"


def cluster_width(cluster: str) -> int:
    cps = [ord(ch) for ch in cluster]
    if len(cps) == 2 and all(0x1F1E6 <= cp <= 0x1F1FF for cp in cps):
        return 2
    if 0x20E3 in cps:
        return 2
    ignored = {0x200D, 0xFE0E, 0xFE0F, 0x20E3}
    explicit_add = any(0x1F3FB <= cp <= 0x1F3FF for cp in cps) or 0xFE0F in cps
    bases = []
    for cp in cps:
        if cp in ignored or 0x1F3FB <= cp <= 0x1F3FF or 0xE0020 <= cp <= 0xE007F:
            continue
        cat = unicodedata.category(chr(cp))
        if cat in ("Mn", "Me", "Cf"):
            continue
        bases.append(cp)
    if not bases:
        return 0
    if any(unicodedata.east_asian_width(chr(cp)) in ("W", "F") for cp in bases):
        return 2
    if any(0x1F300 <= cp <= 0x1FAFF for cp in bases):
        return 2
    if 0x200D in cps and len(bases) > 1 and any(0x2600 <= cp <= 0x27BF or 0x1F000 <= cp <= 0x1FAFF for cp in bases):
        return 2
    if explicit_add and any(0x2600 <= cp <= 0x27BF or 0x1F000 <= cp <= 0x1FAFF for cp in bases):
        return 2
    return 1


def check_graphemes() -> str:
    base = FIX / "unicode-grapheme-width"
    data = read_json(base / "cases.json")
    for case in data["cases"]:
        text = case["text"]
        assert "".join(case["graphemes"]) == text, (case["id"], case["graphemes"])
        widths = [cluster_width(g) for g in case["graphemes"]]
        total = sum(widths)
        assert total == case["cells"], (case["id"], total, case["cells"])
        for want_w, expected in case["fits"].items():
            w = int(want_w)
            out = []
            used = 0
            for g, cw in zip(case["graphemes"], widths):
                if used + cw > w:
                    break
                out.append(g)
                used += cw
            got = "".join(out)
            assert got == expected, (case["id"], want_w, got, expected)
    rendering = {r["id"]: r for r in data["rendering_assertions"]}
    o = rendering["outline_title_exact_cells"]
    label_cells = sum(cluster_width(c) for c in o["label"])
    # Split label into clusters as listed by the explicit graphemes expected for the same characters.
    # The label is " " + 漢 + 字 + " " + family + " ".
    label_clusters = [" ", "漢", "字", " ", "👨‍👩‍👧‍👦", " "]
    assert "".join(label_clusters) == o["label"]
    label_cells = sum(cluster_width(c) for c in label_clusters)
    assert label_cells == o["label_cells"] == 9, label_cells
    assert 6 + o["label_cells"] + o["rule_dashes"] == o["box_width"] == o["expected_top_border_cells"] == 30
    f = rendering["footer_padding_exact_cells"]
    footer_clusters = ["漢", "字", " ", "👨‍👩‍👧‍👦", " ", "1", "0", "0", "%"]
    assert "".join(footer_clusters) == f["footer"]
    footer_cells = sum(cluster_width(c) for c in footer_clusters)
    assert footer_cells == f["footer_cells"] == 12
    assert footer_cells + f["expected_trailing_spaces"] == f["expected_line_cells"] == 20
    return f"unicode-grapheme-width: {len(data['cases'])} string cases and 4 rendering assertions PASS"


def main() -> int:
    checks = [check_ipv6, check_disk, check_sensors, check_graphemes]
    failed = 0
    for check in checks:
        try:
            print("PASS", check())
        except Exception as exc:  # noqa: BLE001 - report all fixture failures
            failed += 1
            print(f"FAIL {check.__name__}: {exc}", file=sys.stderr)
    if failed:
        print(f"{failed} fixture area(s) FAILED", file=sys.stderr)
        return 1
    print("All Bloodtop parity fixtures self-check PASS (read-only; no repo/proc/sys touched)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
