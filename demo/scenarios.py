"""Practical sandbox tool workloads using synthetic data, not an LLM agent."""

import argparse
from collections import Counter, defaultdict
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import platform
import sys


def money(value):
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0 or amount != amount.quantize(Decimal("0.01")):
        raise ValueError(f"Expected a nonnegative amount with at most two decimals: {value!r}")
    return amount


def unique_rows(rows, key):
    result = {}
    for row in rows:
        identifier = row[key]
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"Expected a nonempty {key}")
        if identifier in result:
            raise ValueError(f"Duplicate {key}: {identifier}")
        result[identifier] = row
    return result


def reconcile(data):
    invoices = unique_rows(data["invoices"], "invoice_id")
    payments = unique_rows(data["payments"], "payment_id")
    paid = defaultdict(lambda: Decimal("0"))
    exceptions = []
    for identifier, payment in payments.items():
        amount = money(payment["amount"])
        invoice_id = payment["invoice_id"]
        if invoice_id not in invoices:
            exceptions.append({"payment_id": identifier, "reason": "unknown_invoice"})
        elif payment["currency"] != invoices[invoice_id]["currency"]:
            exceptions.append({"payment_id": identifier, "reason": "currency_mismatch"})
        else:
            paid[invoice_id] += amount
    rows = []
    for identifier, invoice in invoices.items():
        balance = money(invoice["amount"]) - paid[identifier]
        status = "settled" if balance == 0 else "underpaid" if balance > 0 else "overpaid"
        rows.append({
            "invoice_id": identifier,
            "currency": invoice["currency"],
            "paid": f"{paid[identifier]:.2f}",
            "balance": f"{balance:.2f}",
            "status": status,
        })
    return {"invoices": rows, "payment_exceptions": exceptions,
            "status_counts": dict(Counter(row["status"] for row in rows))}


def triage(data):
    requests = unique_rows(data["requests"], "request_id")
    services = defaultdict(list)
    for request in requests.values():
        status, latency = request["status"], request["latency_ms"]
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError("HTTP status must be an integer between 100 and 599")
        if type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0:
            raise ValueError("Latency must be finite and nonnegative")
        services[request["service"]].append(request)
    findings = []
    for service, rows in sorted(services.items()):
        failures = [row for row in rows if row["status"] >= 500]
        rate = len(failures) / len(rows)
        p95 = sorted(row["latency_ms"] for row in rows)[math.ceil(len(rows) * 0.95) - 1]
        findings.append({
            "service": service, "requests": len(rows), "server_errors": len(failures),
            "error_rate_percent": round(rate * 100, 2), "p95_latency_ms": p95,
            "needs_review": rate >= 0.20 or p95 >= 1000,
            "evidence_request_ids": [row["request_id"] for row in failures],
        })
    return {"services": findings, "action": "review evidence; no remediation executed"}


def analyze_sales(data):
    orders = unique_rows(data["orders"], "order_id")
    totals = defaultdict(lambda: Decimal("0"))
    excluded = []
    for identifier, order in orders.items():
        if order["status"] not in ("completed", "cancelled"):
            raise ValueError(f"Unknown order status: {order['status']}")
        if order["period"] not in ("previous", "current"):
            raise ValueError(f"Unknown sales period: {order['period']}")
        amount = money(order["amount"])
        if order["status"] == "cancelled":
            excluded.append(identifier)
            continue
        totals[(order["region"], order["currency"], order["period"])] += amount
    results = []
    for region, currency in sorted({(key[0], key[1]) for key in totals}):
        previous = totals[(region, currency, "previous")]
        current = totals[(region, currency, "current")]
        growth = None if previous == 0 else float((current - previous) / previous * 100)
        results.append({
            "region": region, "currency": currency,
            "previous_revenue": f"{previous:.2f}", "current_revenue": f"{current:.2f}",
            "change": f"{current - previous:.2f}",
            "growth_percent": None if growth is None else round(growth, 2),
        })
    return {"regions": results, "excluded_order_ids": excluded}


def route_tickets(data):
    tickets = unique_rows(data["tickets"], "ticket_id")
    routes = []
    rules = [
        ("availability", ("outage", "unavailable"), "incident-response", "high"),
        ("billing", ("invoice", "charged", "refund"), "billing", "normal"),
        ("access", ("login", "password"), "identity-support", "normal"),
    ]
    for identifier, ticket in tickets.items():
        text = ticket["description"].casefold()
        matches = [rule for rule in rules if any(word in text for word in rule[1])]
        if matches:
            rule, _, queue, priority = matches[0]
            reason = f"keyword rule: {rule}"
        else:
            queue, priority, reason = "human-triage", "normal", "no matching rule"
        routes.append({
            "ticket_id": identifier, "queue": queue, "priority": priority,
            "reason": reason, "human_review_required": True,
        })
    return {"routes": routes, "action": "routing suggestions only; no ticket updated"}


def validate_change(data):
    before, proposed = data["before"], data["proposed"]
    violations = []
    replicas = proposed["replicas"]
    if type(replicas) is not int or replicas < 2:
        violations.append("At least two replicas are required.")
    image = proposed["image"]
    if not isinstance(image, str) or "@sha256:" not in image:
        violations.append("Pin the image to a sha256 digest.")
    else:
        digest = image.rsplit("@sha256:", 1)[1]
        if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
            violations.append("Image digest must contain 64 lowercase hexadecimal characters.")
    if proposed["run_as_non_root"] is not True:
        violations.append("The workload must run as non-root.")
    if proposed["allow_privilege_escalation"] is not False:
        violations.append("Privilege escalation must be disabled.")
    if type(proposed["memory_limit_mib"]) is not int or not 128 <= proposed["memory_limit_mib"] <= 2048:
        violations.append("Memory limit must be between 128 and 2048 MiB.")
    changes = [
        {"field": key, "before": before.get(key), "proposed": proposed.get(key)}
        for key in sorted(before.keys() | proposed.keys())
        if before.get(key) != proposed.get(key)
    ]
    return {
        "changes": changes, "violations": violations,
        "decision": "blocked" if violations else "ready_for_human_review",
        "applied": False,
    }


SCENARIOS = {
    "invoice-reconciliation": reconcile,
    "incident-triage": triage,
    "sales-analysis": analyze_sales,
    "ticket-routing": route_tickets,
    "change-validation": validate_change,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True, choices=SCENARIOS)
    parser.add_argument("--input", required=True, help="JSON input file, or - for stdin")
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = parser.parse_args()
    text = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8")
    data = json.loads(text)
    result = SCENARIOS[args.scenario](data)
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "input.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    report = {
        "scenario": args.scenario,
        "execution": "deterministic-tool",
        "session": os.environ.get("HOSTNAME", platform.node()),
        "kernel": platform.release(),
        "result": result,
    }
    (args.workspace / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
