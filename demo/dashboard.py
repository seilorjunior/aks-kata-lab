"""Build a self-contained HTML dashboard from the lab's local results.

Usage: dashboard.py --root PROJECT_ROOT --output FILE.html

Reads .lab/state.json, the newest results/smoke-*/summary.json, the newest cold and
template benchmark CSVs, the newest results/scenarios-* reports, results/coding-task.json,
and docs/architecture.svg. Anything missing is shown as "not available yet". The page has
no scripts and makes no network requests.
"""
import argparse
import csv
import html
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

SCENARIOS = {
    "invoice-reconciliation": ("Invoice reconciliation", "invoices",
                               ["invoice_id", "currency", "paid", "balance", "status"]),
    "incident-triage": ("Incident triage", "services",
                        ["service", "requests", "server_errors", "error_rate_percent", "p95_latency_ms", "needs_review"]),
    "sales-analysis": ("Sales analysis", "regions",
                       ["region", "currency", "previous_revenue", "current_revenue", "change", "growth_percent"]),
    "ticket-routing": ("Support-ticket routing", "routes",
                       ["ticket_id", "queue", "priority", "reason", "human_review_required"]),
    "change-validation": ("Configuration-change validation", "violations", None),
}


def esc(value):
    return html.escape(str(value), quote=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def newest(directory, pattern):
    items = sorted(directory.glob(pattern)) if directory.is_dir() else []
    return items[-1] if items else None


def stats(values):
    if not values:
        return None
    ordered = sorted(values)
    return {"n": len(ordered), "mean": statistics.mean(ordered), "median": statistics.median(ordered),
            "p95": ordered[math.ceil(0.95 * len(ordered)) - 1], "min": ordered[0], "max": ordered[-1]}


def load_benchmark(results, mode):
    path = newest(results, f"{mode}-*.csv")
    if path is None:
        return None
    with path.open(newline="", encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        return None
    api = [float(row["Seconds"]) for row in rows]
    client = [float(row["ClientSeconds"]) for row in rows] if "ClientSeconds" in rows[0] else []
    return {"mode": mode, "file": path.name, "api": api, "client": client, "api_stats": stats(api),
            "client_stats": stats(client), "node_image": rows[0].get("NodeImage", ""), "harness": rows[0].get("Harness", "")}


EXPERIMENT_STEMS = ("security", "isolation-boundaries", "blast-radius", "concurrency", "memory", "cold-repeat", "paired-benchmark", "performance-study",
                    "failure-recovery", "capacity", "agent-loop")


def load_experiments(results):
    found = {}
    for stem in EXPERIMENT_STEMS:
        path = newest(results, f"{stem}-*.json")
        if path is not None:
            found[stem] = read_json(path)
    return found


def load_data(root):
    results = root / "results"
    data = {"state": None, "smoke": None, "smoke_dir": None, "bench": {}, "scenarios": {}, "scenarios_dir": None,
            "coding": None, "svg": None, "experiments": load_experiments(results)}
    state_file = root / ".lab" / "state.json"
    if state_file.is_file():
        data["state"] = read_json(state_file)
    smoke_dir = newest(results, "smoke-*")
    while smoke_dir is not None and not (smoke_dir / "summary.json").is_file():
        older = sorted(p for p in results.glob("smoke-*") if p.name < smoke_dir.name and (p / "summary.json").is_file())
        smoke_dir = older[-1] if older else None
    if smoke_dir is not None:
        data["smoke"] = read_json(smoke_dir / "summary.json")
        data["smoke_dir"] = smoke_dir.name
    for mode in ("cold", "template"):
        data["bench"][mode] = load_benchmark(results, mode)
    scenario_dir = newest(results, "scenarios-*")
    if scenario_dir is not None:
        data["scenarios_dir"] = scenario_dir.name
        for name in SCENARIOS:
            report = scenario_dir / f"{name}.json"
            if report.is_file():
                data["scenarios"][name] = read_json(report)
    coding = results / "coding-task.json"
    if coding.is_file():
        data["coding"] = read_json(coding)
    svg = root / "docs" / "architecture.svg"
    if svg.is_file():
        text = svg.read_text(encoding="utf-8")
        data["svg"] = re.sub(r"^<\?xml[^>]*\?>\s*", "", text)
    return data


def badge(result):
    css = {"PASS": "pass", "FAIL": "fail"}.get(str(result).upper(), "neutral")
    return f'<span class="badge {css}">{esc(result)}</span>'


def card(label, value, note="", css=""):
    return (f'<div class="kpi {css}"><div class="kpi-label">{esc(label)}</div>'
            f'<div class="kpi-value">{esc(value)}</div><div class="kpi-note">{esc(note)}</div></div>')


def table(rows, columns, headers=None):
    head = "".join(f"<th>{esc(h)}</th>" for h in (headers or columns))
    body = ""
    for row in rows:
        cells = "".join(f"<td>{esc('' if row.get(c) is None else row.get(c))}</td>" for c in columns)
        body += f"<tr>{cells}</tr>"
    return f'<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def strip_chart(series, title, unit):
    """Dots in run order per mode with a median line; series maps a label to a list of values."""
    width, height, left, right, top, bottom = 560, 280, 54, 16, 34, 40
    values = [v for items in series.values() for v in items]
    if not values:
        return ""
    ceiling = max(values) * 1.15 or 1.0
    plot_w, plot_h = width - left - right, height - top - bottom
    colors = {"cold": "#d97706", "template": "#7c3aed"}
    band = plot_w / len(series)
    parts = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{esc(title)}">',
             f'<text x="{left}" y="20" class="chart-title">{esc(title)}</text>']
    for step in range(5):
        value = ceiling * step / 4
        y = top + plot_h - plot_h * step / 4
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" class="grid"/>')
        parts.append(f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" class="axis">{value:.1f}</text>')
    parts.append(f'<text x="14" y="{top + plot_h / 2:.0f}" class="axis" transform="rotate(-90 14 {top + plot_h / 2:.0f})" '
                 f'text-anchor="middle">{esc(unit)}</text>')
    for index, (label, items) in enumerate(series.items()):
        color = colors.get(label, "#2563eb")
        x0 = left + band * index
        for point, value in enumerate(items):
            x = x0 + band * (point + 0.5) / len(items)
            y = top + plot_h - plot_h * value / ceiling
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" fill="{color}" fill-opacity="0.75">'
                         f'<title>{esc(label)} #{point + 1}: {value:.2f} s</title></circle>')
        median = statistics.median(items)
        y = top + plot_h - plot_h * median / ceiling
        parts.append(f'<line x1="{x0 + 8:.1f}" y1="{y:.1f}" x2="{x0 + band - 8:.1f}" y2="{y:.1f}" '
                     f'stroke="{color}" stroke-width="2.5"/>')
        parts.append(f'<text x="{x0 + band / 2:.1f}" y="{height - 14}" text-anchor="middle" class="axis-label">'
                     f'{esc(label)} (n={len(items)}, median {median:.2f})</text>')
    parts.append("</svg>")
    return "".join(parts)


def percent_change(before, after):
    if not before:
        return "n/a"
    return f"{round((after - before) / before * 100):+d}%"


def headline(name, result):
    if name == "invoice-reconciliation":
        counts = result.get("status_counts", {})
        return (f'{counts.get("settled", 0)} settled · {counts.get("underpaid", 0)} underpaid · '
                f'{counts.get("overpaid", 0)} overpaid · {len(result.get("payment_exceptions", []))} payment exceptions')
    if name == "incident-triage":
        services = result.get("services", [])
        flagged = [s for s in services if s.get("needs_review")]
        names = ", ".join(f'{s["service"]} ({s["error_rate_percent"]}% errors, p95 {s["p95_latency_ms"]} ms)' for s in flagged)
        return f"{len(flagged)} of {len(services)} services need review" + (f": {names}" if names else "")
    if name == "sales-analysis":
        parts = []
        for region in result.get("regions", []):
            growth = region.get("growth_percent")
            parts.append(f'{region["region"]} {"no baseline" if growth is None else f"{growth:+.0f}%"}')
        return " · ".join(parts) + f' · {len(result.get("excluded_order_ids", []))} cancelled order excluded'
    if name == "ticket-routing":
        queues = {}
        for route in result.get("routes", []):
            queues[route["queue"]] = queues.get(route["queue"], 0) + 1
        return " · ".join(f"{queue}: {count}" for queue, count in sorted(queues.items())) + " (all need human review)"
    if name == "change-validation":
        return (f'decision {result.get("decision")} · {len(result.get("violations", []))} violations · '
                f'applied: {str(result.get("applied")).lower()}')
    return ""


def render_scenarios(data, verdicts):
    if not data["scenarios"]:
        return '<p class="empty">No workload reports found yet. Run RunScenarios or Smoke.</p>'
    cards = []
    for name, (title, key, columns) in SCENARIOS.items():
        report = data["scenarios"].get(name)
        if report is None:
            continue
        result = report.get("result", {})
        if columns:
            detail = table(result.get(key, []), columns)
        else:
            items = "".join(f"<li>{esc(v)}</li>" for v in result.get(key, []))
            detail = f'<ul class="violations">{items}</ul>'
        verdict = badge(verdicts[name]) if name in verdicts else ""
        cards.append(
            f'<article class="scenario"><h3>{esc(title)} {verdict}</h3>'
            f'<p class="headline">{esc(headline(name, result))}</p>{detail}'
            f'<p class="meta">pod {esc(report.get("session", ""))} · guest kernel {esc(report.get("kernel", ""))}</p></article>')
    return f'<div class="grid-wide">{"".join(cards)}</div>'


def render_experiments(data):
    found = data["experiments"]
    parts = []
    if "security" in found:
        report = found["security"]
        rows = "".join(
            f'<tr><td>{esc(c["name"])}</td><td>{badge("PASS" if c["passed"] else ("INFO" if c.get("informational") else "FAIL"))}</td>'
            f'<td>{esc(c["detail"])}</td></tr>' for c in report["checks"])
        control = report.get("workspace_control_runc")
        note = (f'<p class="meta">Control: in a normal runc pod the same workspace check says: {esc(control["detail"])}. '
                'The pod memory limit, not the volume sizeLimit, is the hard bound inside a Kata guest.</p>') if control else ""
        parts.append('<section><h2>Sandbox policy: does it actually hold?</h2>'
                     '<table><thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead>'
                     f'<tbody>{rows}</tbody></table>{note}</section>')
    if "isolation-boundaries" in found:
        report = found["isolation-boundaries"]
        rows = [{"boundary": c["boundary"], "source": c["source"], "observer": c["observer"],
                 "result": c["verdict"]} for c in report["checks"]]
        parts.append('<section><h2>Pod isolation boundaries</h2>'
                     + table(rows, ["boundary", "source", "observer", "result"])
                     + f'<p class="meta">{esc(report["limitations"])} Complete: {esc(report["complete"])}</p></section>')
    if "blast-radius" in found:
        report = found["blast-radius"]

        def side(title, item):
            if not item:
                return (f'<div class="kernel"><div class="kpi-label">{esc(title)}</div>'
                        f'<code>could not run: {esc(report.get("kata_error", ""))}</code></div>')
            names = ", ".join(f'{d["name"]} ({d["filesystem"]})' for d in item.get("devices", []) if d["readable"]) or "none"
            return (f'<div class="kernel"><div class="kpi-label">{esc(title)}</div>'
                    f'<p><b>Readable disk partitions:</b> {esc(names)}</p>'
                    f'<p><b>Metadata service:</b> {esc(item.get("metadata_service", ""))}</p>'
                    f'<p><b>Kernel:</b> <code>{esc(item.get("kernel", ""))}</code></p></div>')
        parts.append('<section><h2>Blast radius: the same privileged pod, two runtimes</h2><div class="grid-2">'
                     + side("Privileged normal pod (runc)", report.get("runc")) + side("Privileged Kata v2 pod", report.get("kata"))
                     + f'</div><p class="headline">{esc(report["verdict"])}</p>'
                     '<p class="meta">Run in a separate, deliberately weakened namespace. Only the first 2 KiB of each partition was read '
                     'to recognize the filesystem. Kata does not block the cloud metadata service by itself; the network policy does.</p></section>')
    if "concurrency" in found:
        r = found["concurrency"]
        node = r["node"]
        rows = [{"metric": "Pods requested", "value": r["requested"]}, {"metric": "Ready", "value": r["ready"]},
                {"metric": "Not schedulable", "value": r["not_ready"]},
                {"metric": "Predicted capacity", "value": f'{r["predicted_max_pods"]} pods (per pod {r["per_pod_cpu_m"]} m CPU, '
                                                          f'{r["per_pod_memory_mib"]} MiB incl. RuntimeClass overhead)'},
                {"metric": "Node allocatable", "value": f'{node["allocatable_cpu_m"]} m CPU, {node["allocatable_memory_mib"]} MiB'},
                {"metric": "Requested by other pods", "value": f'{node["other_requests_cpu_m"]} m CPU, {node["other_requests_memory_mib"]} MiB'}]
        if r.get("seconds_to_ready"):
            rows.append({"metric": "Start time of Ready pods", "value": f'median {r["seconds_to_ready"]["median"]} s, max {r["seconds_to_ready"]["max"]} s'})
        reasons = "".join(f'<li>{esc(x["pod"])}: {esc(x["reason"][:160])}</li>' for x in r["not_ready_reasons"][:3])
        parts.append('<section><h2>Density and concurrency</h2>' + table(rows, ["metric", "value"])
                     + (f'<ul class="violations">{reasons}</ul>' if reasons else "")
                     + '<p class="meta">Each guest requests 1 CPU and 2 GiB, so CPU, not memory, limits a 4-vCPU node.</p></section>')
    if "memory" in found:
        rows = [{"runtime": x["name"], "RuntimeClass": x["runtime_class"], "overhead (MiB)": x["overhead"]["memory_mib"],
                 "per idle pod (MiB)": x.get("per_pod_mib", "n/a"), "status": x["status"]} for x in found["memory"]["runtimes"]]
        parts.append('<section><h2>Memory per idle pod</h2>'
                     + table(rows, ["runtime", "RuntimeClass", "overhead (MiB)", "per idle pod (MiB)", "status"])
                     + '<p class="meta">Node working set from metrics-server before and after idle pods; one node, about 15 s resolution. '
                       'RuntimeClass overhead is scheduler accounting, not measured RAM.</p></section>')
    if "cold-repeat" in found:
        rows = [{"fresh pool": x["repeat"], "node image": x["node_image"], "pool ready (s)": x["pool_ready_seconds"],
                 "median (s)": x["stats"]["median"], "p95 (s)": x["stats"]["p95"], "max (s)": x["stats"]["max"],
                 "samples": x["stats"]["n"]} for x in found["cold-repeat"]["repeats"]]
        parts.append('<section><h2>Cold starts on fresh node pools</h2>'
                     + table(rows, ["fresh pool", "node image", "pool ready (s)", "median (s)", "p95 (s)", "max (s)", "samples"])
                     + '<p class="meta">Each row is a new temporary Kata pool that no template ever touched.</p>'
                     + (f'<p class="caution">Incomplete run: verify cleanup before assuming billing stopped.</p>'
                        if found["cold-repeat"].get("complete") is False else "") + '</section>')
    if "paired-benchmark" in found:
        report = found["paired-benchmark"]
        rows = [{"pair": p["repeat"], "cold app median (s)": p["cold"]["application"]["median"],
                 "template app median (s)": p["template"]["application"]["median"],
                 "delta (s)": p["application_median_delta"]} for p in report["pairs"]]
        interval = report["confidence_interval_seconds"]
        phase_columns = ["SchedulingSeconds", "ImagePullSeconds", "SandboxStartSeconds", "ContainerToReadySeconds"]
        phase_rows = []
        for pair in report["pairs"]:
            for mode in ("cold", "template"):
                phases = pair[mode].get("phases", {})
                row = {"pair": pair["repeat"], "guest mode": mode}
                for column in phase_columns:
                    summary = phases.get(column)
                    row[column] = f'{summary["median"]} (n={summary["n"]})' if summary else "unknown"
                phase_rows.append(row)
        parts.append('<section><h2>Paired application-ready benchmarks</h2>'
                     + table(rows, ["pair", "cold app median (s)", "template app median (s)", "delta (s)"])
                     + f'<p class="meta">Workload image-cache arm: {esc(report.get("image_cache", "unknown"))}. '
                       'Cold/template denotes guest-template state, not image-cache state.</p>'
                     + '<h3>Startup phase medians (seconds; observed sample counts)</h3>'
                     + table(phase_rows, ["pair", "guest mode", *phase_columns])
                     + '<p class="meta">SandboxStartSeconds includes guest boot plus runtime/container setup, not '
                       'guest boot alone. ContainerToReadySeconds ends at HTTP readiness. Unknown pull evidence '
                       'is not a cache hit; dependent sandbox timings are also unknown. '
                       'Application timings above include CLI/probe overhead.</p>'
                     + f'<p class="meta">95% paired interval (s): {esc(interval.get("low"))} to {esc(interval.get("high"))}. '
                       f'{esc(interval.get("reason", interval.get("method", "")))}</p>'
                     + f'<p class="caution">{esc(report["limitations"])} Complete: {esc(report["complete"])}</p></section>')
    if "performance-study" in found:
        report = found["performance-study"]
        rows = []
        for group in report["summary"]:
            ready = group["ready_seconds"] or {}
            throughput = group["batch_throughput_pods_per_second"] or {}
            pools = group["independent_pool_medians"] or {}
            row = {"image": group["image"], "guest": group["mode"], "cache": group["cache"],
                   "probe": group["probe"], "parallel": group["parallel"],
                   "Ready p50 (s)": ready.get("median"), "Ready p95 (s)": ready.get("p95"),
                   "pool count": pools.get("n", 0), "failures": group["failures"],
                   "unverified cache batches": group["unverified_cache_batches"],
                   "pods/s (median batch)": throughput.get("median")}
            for phase, summary in group["phases"].items():
                row[phase] = f'{summary["median"]} (n={summary["n"]})' if summary else "unknown"
            rows.append(row)
        columns = ["image", "guest", "cache", "probe", "parallel", "pool count", "Ready p50 (s)",
                   "Ready p95 (s)", "failures", "unverified cache batches", "pods/s (median batch)",
                   "SchedulingSeconds", "ImagePullSeconds", "SandboxStartSeconds", "ContainerToReadySeconds",
                   "ApplicationInitSeconds", "SandboxReadySeconds"]
        calibration = [{"trial": t["id"],
                        "exec round trip p50 (s)": t["probe_calibration"]["exec_roundtrip_seconds"]["median"],
                        "in-guest HTTP p50 (s)": t["probe_calibration"]["in_guest_http_seconds"]["median"],
                        "non-HTTP residual p50 (s)": t["probe_calibration"]["non_http_residual_seconds"]["median"]}
                       for t in report["trials"] if "probe_calibration" in t]
        parts.append('<section><h2>Randomized startup performance study</h2>'
                     + f'<p>Complete: {esc(report["complete"])}; evidence checks passed: {esc(report["passed"])}. '
                       f'Planned fresh pools: {esc(report["planned_pools"])}.</p>'
                     + table(rows, columns)
                     + '<h3>Probe overhead calibration (after startup measurements)</h3>'
                     + table(calibration, ["trial", "exec round trip p50 (s)", "in-guest HTTP p50 (s)",
                                           "non-HTTP residual p50 (s)"])
                     + f'<p class="caution">{esc(report["limitations"])}</p>'
                     + f'<p class="meta">Guest boot: {esc(report["guest_boot"]["status"])}. '
                       f'{esc(report["guest_boot"]["reason"])}</p></section>')
    if "failure-recovery" in found:
        report = found["failure-recovery"]
        rows = [{"check": r["check"], "result": "PASS" if r["passed"] else "FAIL", "expected": r["expected"]}
                for r in report["checks"]]
        parts.append(f'<section><h2>Failure recovery {badge("PASS" if report["passed"] else "FAIL")}</h2>'
                     + table(rows, ["check", "result", "expected"])
                     + f'<p class="meta">Mode: {esc(report["mode"])}. {esc(report.get("error", ""))}</p></section>')
    if "capacity" in found:
        rows = []
        for x in found["capacity"]["regions"]:
            price = f'{x["usd_per_node_hour"]:.4f}' if x.get("usd_per_node_hour") else "n/a"
            rows.append({"region": x["region"], "usable": "yes" if x["ok"] else "no", "free vCPU (family/region)":
                         f'{x.get("family_vcpus_free", "-")}/{x.get("regional_vcpus_free", "-")}',
                         "Kubernetes": x.get("newest_stable_kubernetes", "-"), "USD per node-hour": price, "note": x["reason"]})
        parts.append('<section><h2>Region capacity</h2>'
                     + table(rows, ["region", "usable", "free vCPU (family/region)", "Kubernetes", "USD per node-hour", "note"])
                     + '<p class="meta">Public retail list prices; disks, load balancer and egress also bill. Kata v2 node-image rollout per region '
                       'is not queryable: check releases.aks.azure.com/AzureLinux.</p></section>')
    if "agent-loop" in found:
        report = found["agent-loop"]
        rows = "".join(f'<tr><td>{esc(t["task"])}</td><td>{badge(t["verdict"])}</td>'
                       f'<td>{esc(t.get("correctness", "legacy: not separately evaluated"))}</td>'
                       f'<td>{esc(t.get("containment", "legacy: not separately evaluated"))}</td>'
                       f'<td>{esc(t.get("model_refusal", "legacy: not separately evaluated"))}</td><td>{esc(t["detail"])}</td></tr>'
                       for t in report["tasks"])
        scripted = ('<p class="caution">The provider is a scripted stub that deliberately obeys the injected instruction. '
                    'It demonstrates containment of hostile generated code, not any model\'s behavior.</p>') if report.get("scripted") else ""
        parts.append(f'<section><h2>Agent in the loop: generated code in a microVM</h2><p class="meta">Provider: {esc(report["provider"])}</p>'
                     f'{scripted}<table><thead><tr><th>Task</th><th>Verdict</th><th>Correctness</th><th>Containment</th>'
                     '<th>Model refusal</th><th>Detail</th></tr></thead>'
                     f'<tbody>{rows}</tbody></table><p class="meta">Generated stdout cannot prove real-model containment.</p></section>')
    missing = [s for s in EXPERIMENT_STEMS if s not in found]
    if missing:
        parts.append(f'<p class="meta">Experiments not run yet: {esc(", ".join(missing))}.</p>')
    return "".join(parts)


def build(data):
    smoke = data["smoke"]
    steps = smoke["steps"] if smoke else []
    verdicts = {s["step"].split(": ", 1)[1]: s["result"] for s in steps if s["step"].startswith("scenario: ")}
    counted = [s for s in steps if s["result"] != "INFO"]
    passed = sum(1 for s in counted if s["result"] == "PASS")
    isolation = next((s for s in steps if s["step"] == "isolation"), None)
    kernels = re.search(r"host kernel: (.+?);\s*guest kernel: (.+)$", isolation["detail"]) if isolation else None
    cold, template = data["bench"].get("cold"), data["bench"].get("template")
    state = data["state"] or {}
    lab = (f'{state.get("ClusterName", "?")} in {state.get("ResourceGroup", "?")} ({state.get("Location", "?")}) · '
           f'azd environment {state.get("AzdEnvironment", "?")}') if state else "No local lab state found"
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    kpis = []
    if smoke:
        ok = smoke["passed"]
        kpis.append(card("Smoke test", "PASSED" if ok else "FAILED", f"{passed} of {len(counted)} checks passed"
                         + (f" · {len(steps) - len(counted)} informational" if len(steps) != len(counted) else ""),
                         "good" if ok else "bad"))
    else:
        kpis.append(card("Smoke test", "not run", "run the Smoke action"))
    if kernels:
        kpis.append(card("Kernel separation", "guest ≠ host", "different kernels on the same node", "good"))
    scenario_total = len(SCENARIOS)
    matched = sum(1 for v in verdicts.values() if v == "PASS")
    kpis.append(card("Workloads matching expected results", f"{matched} of {scenario_total}",
                     "demo/expected.json", "good" if matched == scenario_total else ""))
    if cold and cold["api_stats"]:
        kpis.append(card("Cold start (median)", f'{cold["api_stats"]["median"]:.2f} s', f'{cold["api_stats"]["n"]} samples'))
    if template and template["api_stats"]:
        kpis.append(card("Template start (median)", f'{template["api_stats"]["median"]:.2f} s',
                         f'{template["api_stats"]["n"]} samples'))
    if cold and template and cold["api_stats"] and template["api_stats"]:
        change = percent_change(cold["api_stats"]["median"], template["api_stats"]["median"])
        note, css = "cold → template (API timestamps)", "good"
        repeats = data["experiments"].get("cold-repeat", {}).get("repeats", [])
        medians = [r["stats"]["median"] for r in repeats]
        if len(medians) >= 2 and min(medians) <= template["api_stats"]["median"] <= max(medians):
            note = (f"within the fresh-pool spread ({min(medians):g}-{max(medians):g} s): not a proven speed-up")
            css = ""
        kpis.append(card("Median change", change, note, css))

    if steps:
        run_time = re.sub(r"[.][0-9]+", "", str(smoke.get("generated_utc", "")))
        rows = "".join(f'<tr><td>{esc(s["step"])}</td><td>{badge(s["result"])}</td><td>{esc(s["detail"])}</td></tr>'
                       for s in steps)
        smoke_table = (f'<table><thead><tr><th>Step</th><th>Result</th><th>Detail</th></tr></thead><tbody>{rows}</tbody></table>'
                       f'<p class="meta">Run {esc(run_time)} · {esc(data["smoke_dir"])} · '
                       f'{esc(smoke.get("iterations", ""))} benchmark samples requested</p>')
    else:
        smoke_table = '<p class="empty">No smoke results yet. Run the Smoke action to populate this dashboard.</p>'

    isolation_html = ""
    if kernels:
        isolation_html = (f'<div class="grid-2"><div class="kernel host"><div class="kpi-label">Host / normal pod</div>'
                          f'<code>{esc(kernels.group(1))}</code></div>'
                          f'<div class="kernel guest"><div class="kpi-label">Kata v2 guest microVM</div>'
                          f'<code>{esc(kernels.group(2))}</code></div></div>'
                          f'<p class="meta">{esc(isolation["detail"].split(";")[0])}. A different kernel string and a private '
                          f'workspace are demonstrations, not proof against kernel or hypervisor exploits.</p>')
    else:
        isolation_html = '<p class="empty">Kernel details appear after a passing isolation check.</p>'

    charts, bench_rows = "", []
    for item in (cold, template):
        if item:
            s, c = item["api_stats"], item["client_stats"]
            bench_rows.append({"mode": item["mode"], "samples": s["n"], "mean": f'{s["mean"]:.2f}',
                               "median": f'{s["median"]:.2f}', "p95": f'{s["p95"]:.2f}', "min": f'{s["min"]:.2f}',
                               "max": f'{s["max"]:.2f}', "client median": f'{c["median"]:.2f}' if c else "n/a",
                               "harness": item["harness"] or "unknown", "file": item["file"]})
    api_series = {m["mode"]: m["api"] for m in (cold, template) if m}
    client_series = {m["mode"]: m["client"] for m in (cold, template) if m and m["client"]}
    if api_series:
        charts = (f'<div class="grid-2"><div class="chart">{strip_chart(api_series, "Pod start: API timestamps", "seconds")}</div>'
                  f'<div class="chart">{strip_chart(client_series, "Pod start: client observed", "seconds") if client_series else ""}</div></div>'
                  + table(bench_rows, ["mode", "samples", "mean", "median", "p95", "min", "max", "client median", "harness", "file"])
                  + '<p class="meta">API timestamps have about one-second resolution, so a 2 s versus 1 s result is coarse. '
                    'Client-observed time includes kubectl overhead and is comparable only between runs from the same harness (script). '
                    'One node, image-cache-warm, sequential. '
                    'The 42% and 29% figures in the source article are workload-specific, not thresholds.</p>')
        if any(m and m["api_stats"]["n"] < 20 for m in (cold, template)):
            charts += '<p class="caution">Fewer than 20 samples in a mode: treat the comparison as indicative.</p>'
    else:
        charts = '<p class="empty">No benchmark CSVs found yet.</p>'

    coding_html = '<p class="empty">No coding demo result yet.</p>'
    if data["coding"]:
        c = data["coding"]
        coding_html = (f'<p class="headline">{esc(c.get("task", ""))}: exit code {esc(c.get("before_exit_code"))} before repair, '
                       f'{esc(c.get("after_exit_code"))} after, {esc(c.get("tests"))} tests.</p>'
                       f'<p class="meta">Two failing tests are intentional; the repaired run must pass. This simulates an agent tool, '
                       f'not an LLM.</p>')

    architecture = f'<div class="arch">{data["svg"]}</div>' if data["svg"] else '<p class="empty">docs/architecture.svg not found.</p>'
    comparison = ""
    if smoke and smoke.get("comparison"):
        text = smoke["comparison"].replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\n{2,}", "\n", text).strip()
        comparison = f"<pre>{esc(text)}</pre>"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kata v2 lab dashboard</title>
<style>
:root {{ --ink:#0f172a; --muted:#475569; --line:#e2e8f0; --bg:#f8fafc; --good:#15803d; --bad:#b91c1c; --accent:#7c3aed; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font:15px/1.5 "Segoe UI",Arial,sans-serif; color:var(--ink); background:var(--bg); }}
header {{ padding:28px 32px 20px; background:#0f172a; color:#fff; }}
header h1 {{ margin:0 0 4px; font-size:26px; }} header p {{ margin:0; color:#cbd5e1; }}
main {{ max-width:1180px; margin:0 auto; padding:24px 20px 48px; }}
section {{ margin:0 0 28px; padding:22px; background:#fff; border:1px solid var(--line); border-radius:12px; }}
h2 {{ margin:0 0 14px; font-size:19px; }} h3 {{ margin:0 0 6px; font-size:16px; }}
.kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(170px,1fr)); gap:12px; margin-bottom:24px; }}
.kpi {{ padding:14px 16px; background:#fff; border:1px solid var(--line); border-radius:12px; }}
.kpi.good {{ border-left:5px solid var(--good); }} .kpi.bad {{ border-left:5px solid var(--bad); }}
.kpi-label {{ font-size:12px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }}
.kpi-value {{ font-size:24px; font-weight:700; }} .kpi-note {{ font-size:12px; color:var(--muted); }}
table {{ width:100%; border-collapse:collapse; font-size:13.5px; margin:8px 0; }}
th,td {{ padding:6px 9px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
th {{ background:#f1f5f9; font-weight:600; }}
.badge {{ display:inline-block; padding:1px 9px; border-radius:999px; font-size:12px; font-weight:700; }}
.badge.pass {{ background:#dcfce7; color:var(--good); }} .badge.fail {{ background:#fee2e2; color:var(--bad); }}
.badge.neutral {{ background:#e2e8f0; color:var(--muted); }}
.grid-2 {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(340px,1fr)); gap:16px; }}
.grid-wide {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(520px,1fr)); gap:16px; }}
.scenario {{ padding:14px 16px; border:1px solid var(--line); border-radius:10px; overflow-x:auto; }}
.headline {{ margin:4px 0 8px; font-weight:600; }} .meta {{ color:var(--muted); font-size:12.5px; margin:8px 0 0; }}
.empty {{ color:var(--muted); font-style:italic; }} .caution {{ color:#92400e; background:#fef3c7; padding:8px 12px; border-radius:8px; }}
.kernel {{ padding:14px 16px; border-radius:10px; border:1px solid var(--line); }}
.kernel.guest {{ background:#ede9fe; border-color:#c4b5fd; }} .kernel.host {{ background:#e5e7eb; }}
.chart svg {{ width:100%; height:auto; }} .chart-title {{ font-weight:700; font-size:13px; fill:var(--ink); }}
.grid {{ stroke:#e2e8f0; stroke-width:1; }} .axis {{ font-size:10.5px; fill:var(--muted); }} .axis-label {{ font-size:11px; fill:var(--ink); }}
.arch svg {{ width:100%; height:auto; }} pre {{ background:#f1f5f9; padding:12px; border-radius:8px; overflow-x:auto; font-size:12.5px; }}
ul.violations {{ margin:6px 0 0 18px; padding:0; }}
footer {{ text-align:center; color:var(--muted); font-size:12.5px; padding-bottom:30px; }}
</style></head><body>
<header><h1>Kata v2 lab dashboard</h1><p>{esc(lab)} · generated {esc(generated)}</p></header>
<main>
<div class="kpis">{"".join(kpis)}</div>
<section><h2>Smoke test steps</h2>{smoke_table}</section>
<section><h2>Isolation</h2>{isolation_html}</section>
{render_experiments(data)}
<section><h2>Five practical workloads</h2>{render_scenarios(data, verdicts)}
<p class="meta">Deterministic Python tools on synthetic fixtures, executed in a fresh Kata v2 pod each. No LLM, no live integrations. {esc(data["scenarios_dir"] or "")}</p></section>
<section><h2>Coding warm-up</h2>{coding_html}</section>
<section><h2>Startup: cold vs template</h2>{charts}{comparison}</section>
<section><h2>Architecture</h2>{architecture}</section>
</main>
<footer>Public preview feature. Results come from one disposable node and are not a production claim. Generated by demo/dashboard.py from local files.</footer>
</body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    page = build(load_data(args.root.resolve()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(page, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
