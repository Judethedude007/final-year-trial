#!/usr/bin/env python3
"""Run scenarios S1-S7 against the baselines and write results.csv.

    sudo python3 testbed/benchmark.py --size 64 --runs 5
"""
import argparse
import csv
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI, SRV = "midpd-cli", "midpd-srv"
URL = "http://10.99.0.1:8080/file.bin"


def links(*mbits, delays=(5, 15, 40), **extra):
    d = {f"10.10.{i + 1}": {"mbit": m, "delay_ms": delays[i]} for i, m in enumerate(mbits)}
    return {**d, **extra}


# name: (limits, interfaces, event)
SCENARIOS = {
    "S1": (links(20, 20, delays=(10, 10, 10)), ["if1", "if2"], None),
    "S2": (links(50, 20, 5), ["if1", "if2", "if3"], None),
    "S3": (links(30, 30), ["if1", "if2"], "slow"),
    "S4": (links(30, 30), ["if1", "if2"], "drop"),
    "S5": (links(100, 100, per_connection_mbit=4), ["if1", "if2"], None),
    "S6": (links(30, 30), ["if1", "if2"], "crash"),
    "S7": (links(30, 30, ranges=False), ["if1", "if2"], None),
}


def in_ns(ns, cmd):
    return ["ip", "netns", "exec", ns, *cmd]


def has_netem():
    probe = subprocess.run(in_ns(SRV, ["tc", "qdisc", "replace", "dev", "sv1", "root", "netem",
                                       "delay", "1ms"]), capture_output=True)
    subprocess.run(in_ns(SRV, ["tc", "qdisc", "del", "dev", "sv1", "root"]), capture_output=True)
    return probe.returncode == 0


def shape(limits, netem):
    """--shaper tc: limit each link in the kernel, on the server's outgoing side."""
    for n in (1, 2, 3):
        link = limits.get(f"10.10.{n}")
        if not link:
            continue
        rule = (["netem", "delay", f"{link['delay_ms']}ms", "rate", f"{link['mbit']}mbit"] if netem
                else ["tbf", "rate", f"{link['mbit']}mbit", "burst", "32k", "latency", "50ms"])
        subprocess.run(in_ns(SRV, ["tc", "qdisc", "replace", "dev", f"sv{n}", "root", *rule]), check=True)


def mptcp_paths(ifaces):
    """Tell the kernel which extra addresses Multipath TCP may open subflows from."""
    for ns in (CLI, SRV):
        subprocess.run(in_ns(ns, ["ip", "mptcp", "limits", "set", "subflow", "4",
                                  "add_addr_accepted", "4"]), check=True)
    subprocess.run(in_ns(CLI, ["ip", "mptcp", "endpoint", "flush"]), check=True)
    for name in ifaces[1:]:
        subprocess.run(in_ns(CLI, ["ip", "mptcp", "endpoint", "add", f"10.10.{name[-1]}.2",
                                   "dev", name, "subflow"]), check=True)


def commands(method, ifaces, out, home):
    midpd = [sys.executable, "-m", "midpd.cli", "get", URL, "-o", str(out), "--stall-timeout", "3"]
    aria = ["aria2c", "-q", "--allow-overwrite=true", "--file-allocation=none", "--no-conf", "--timeout=10", "--connect-timeout=10",
            "-x8", "-s8", "-k1M", "-d", str(out.parent), "-o", out.name, URL]
    return {
        "mptcp": ["mptcpize", "run", "curl", "-sS", "--fail", "--speed-limit", "1",
                  "--speed-time", "10", "-o", str(out), URL],
        "single": ["curl", "-sS", "--fail", "--speed-limit", "1", "--speed-time", "10", "--interface", ifaces[0], "-o", str(out), URL],
        "aria2-one": aria[:1] + [f"--interface={ifaces[0]}"] + aria[1:],
        "aria2-multi": aria[:1] + [f"--multiple-interface={','.join(ifaces)}"] + aria[1:],
        "midpd-fixed": midpd + ["-i", ",".join(ifaces), "--no-steal"],
        "midpd": midpd + ["-i", ",".join(ifaces)],
    }[method]


def iface_bytes(ifaces):
    out = subprocess.run(in_ns(CLI, ["ip", "-j", "-s", "link"]), capture_output=True, text=True).stdout
    return {l["ifname"]: l["stats64"]["rx"]["bytes"] for l in json.loads(out) if l["ifname"] in ifaces}


def run_once(scenario, method, work, digest, size, netem=None):
    limits, ifaces, event = SCENARIOS[scenario]
    limits_file = work / "limits.json"
    use_tc = netem is not None

    def apply(current):
        if use_tc:   # the kernel does the shaping, so the server must not do it too
            shape(current, netem)
            current = {k: v for k, v in current.items() if not k.startswith("10.")
                       } | {"ranges": current.get("ranges", True)}
        limits_file.write_text(json.dumps(current))

    apply(limits)
    if method == "mptcp":
        mptcp_paths(ifaces)
    out, home = work / "out.bin", work / "home"
    for p in (out, Path(f"{out}.part"), Path(f"{out}.aria2")):
        p.unlink(missing_ok=True)
    shutil.rmtree(home, ignore_errors=True)
    env = {**os.environ, "MIDPD_HOME": str(home), "PYTHONPATH": str(ROOT)}
    total_capacity = sum(limits[f"10.10.{n[-1]}"]["mbit"] for n in ifaces)
    expected = size * 8 / 1e6 / total_capacity
    before = iface_bytes(ifaces)
    start = time.monotonic()
    proc = subprocess.Popen(in_ns(CLI, commands(method, ifaces, out, home)), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    recovery = ""

    def disturb():
        if event == "slow":
            apply({**limits, "10.10.1": {"mbit": 3, "delay_ms": 5}})
        elif event == "drop":
            subprocess.run(in_ns(SRV, ["ip", "link", "set", "sv1", "down"]))

    timer = None
    if event in ("slow", "drop"):
        timer = threading.Timer(expected * 0.4, disturb)
        timer.start()
    if event == "crash" and method.startswith("midpd"):
        time.sleep(max(1.5, expected * 0.5))
        proc.kill()                       # SIGKILL: no chance to tidy up
        proc.wait()
        resume_start = time.monotonic()
        proc = subprocess.Popen(in_ns(CLI, [sys.executable, "-m", "midpd.cli", "resume", "1"]),
                                env=env, stderr=subprocess.DEVNULL)
    try:
        code = proc.wait(timeout=max(120, expected * 8))
    except subprocess.TimeoutExpired:
        proc.kill()
        code = -1
    seconds = time.monotonic() - start
    if event == "crash" and method.startswith("midpd"):
        recovery = round(time.monotonic() - resume_start, 2)
    if timer:
        timer.cancel()
    if event == "drop":                   # restore the link and its routes
        subprocess.run(["bash", str(ROOT / "testbed/netns.sh"), "up"], stdout=subprocess.DEVNULL)
        start_server(work, use_tc)
        before = {n: 0 for n in ifaces}
    after = iface_bytes(ifaces) if event != "drop" else {n: 0 for n in ifaces}
    ok = code == 0 and out.exists() and hashlib.sha256(out.read_bytes()).hexdigest() == digest
    shares = ";".join(f"{n}={after[n] - before[n]}" for n in ifaces) if event != "drop" else ""
    mbit = size * 8 / 1e6 / seconds
    return {"scenario": scenario, "method": method, "ok": ok, "seconds": round(seconds, 2),
            "mbit_s": round(mbit, 2), "efficiency": round(mbit / total_capacity, 3),
            "recovery_s": recovery, "rx_bytes": shares}


server_proc = None


def start_server(work, mptcp=False):
    global server_proc
    if server_proc:
        server_proc.kill()
        server_proc.wait()
    server_proc = subprocess.Popen(in_ns(SRV, [
        sys.executable, str(ROOT / "testbed/server.py"), str(work / "www"),
        "--host", "0.0.0.0", "--limits", str(work / "limits.json"),
        *(["--mptcp"] if mptcp else [])]),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.7)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--size", type=int, default=64, help="file size in MiB")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--scenarios", default=",".join(SCENARIOS))
    ap.add_argument("--methods", help="comma separated, e.g. single,midpd")
    ap.add_argument("--out", default="results.csv")
    ap.add_argument("--shaper", choices=["server", "tc"], default="server",
                    help="tc is needed for the Multipath TCP baseline")
    a = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run with sudo (network namespaces need root)")
    methods = ["single", "aria2-one", "aria2-multi", "midpd-fixed", "midpd"]
    if not shutil.which("aria2c"):
        print("aria2c not found: skipping the aria2 baselines")
        methods = [m for m in methods if not m.startswith("aria2")]
    if a.shaper == "tc":
        if shutil.which("mptcpize"):
            methods.insert(3, "mptcp")
        else:
            print("mptcpize not found: skipping the Multipath TCP baseline")
    if a.methods:
        methods = [m for m in methods if m in a.methods.split(",")]
    work = Path(tempfile.mkdtemp(prefix="midpd-bench-"))
    (work / "www").mkdir()
    data = os.urandom(a.size << 20)
    (work / "www/file.bin").write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    rows = []
    subprocess.run(["bash", str(ROOT / "testbed/netns.sh"), "up"], check=True)
    try:
        for scenario in a.scenarios.split(","):
            (work / "limits.json").write_text("{}")
            netem = has_netem() if a.shaper == "tc" else None
            start_server(work, a.shaper == "tc")
            for method in (["midpd"] if scenario in ("S6", "S7") else methods):
                for run in range(a.runs):
                    row = {"run": run + 1, "shaper": a.shaper,
                           **run_once(scenario, method, work, digest, len(data), netem)}
                    rows.append(row)
                    print(f"{scenario} {method:12} run {run + 1}: {row['seconds']:7.2f} s  "
                          f"{'ok' if row['ok'] else 'FAILED'}", flush=True)
    finally:
        if server_proc:
            server_proc.kill()
        subprocess.run(["bash", str(ROOT / "testbed/netns.sh"), "down"])
        shutil.rmtree(work, ignore_errors=True)
        if rows:
            with open(a.out, "w", newline="") as f:
                w = csv.DictWriter(f, rows[0].keys())
                w.writeheader()
                w.writerows(rows)
    print(f"\n{'scenario':9}{'method':13}{'mean s':>8}{'stdev':>7}  passed")
    for key in dict.fromkeys((r["scenario"], r["method"]) for r in rows):
        group = [r for r in rows if (r["scenario"], r["method"]) == key]
        times = [r["seconds"] for r in group if r["ok"]]
        mean = f"{statistics.mean(times):8.2f}" if times else "       -"
        sd = f"{statistics.stdev(times):7.2f}" if len(times) > 1 else "      -"
        print(f"{key[0]:9}{key[1]:13}{mean}{sd}  {len(times)}/{len(group)}")


if __name__ == "__main__":
    main()
