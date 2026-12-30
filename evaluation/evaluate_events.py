"""
Step 2 of real-world validation: measure accuracy against HUMAN labels.

    python evaluation/evaluate_events.py label_me.csv
    python evaluation/evaluate_events.py label_me.csv --errors-out errors.csv

CSV columns: message, expected_event_type (required), and optionally
expected_activity, expected_material, expected_worker_count (checked only when filled).
Use NONE for "this message carries no construction fact". Rows with a blank
expected_event_type are skipped and counted (so unlabelled rows never inflate scores).

Rules for a trustworthy number: labels come from a person, not from this tool;
use messages you did NOT use to write/tune vocabulary rules; 200+ messages minimum,
and make sure rare event types are represented.
"""
import argparse
import csv
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models.events import EventType                         # noqa: E402
from app.services.event_extractor import extract_event          # noqa: E402

VALID = {t.value for t in EventType if t != EventType.UNKNOWN} | {"NONE"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv_path")
    ap.add_argument("--errors-out", default=None)
    a = ap.parse_args()

    rows, skipped, invalid = [], 0, []
    with open(a.csv_path, newline="", encoding="utf-8-sig") as f:
        for i, r in enumerate(csv.DictReader(f), start=2):
            exp = (r.get("expected_event_type") or "").strip().upper()
            if not exp:
                skipped += 1
                continue
            if exp not in VALID:
                invalid.append((i, exp))
                continue
            rows.append((r, exp))
    if invalid:
        print("Invalid expected_event_type values (fix these rows):", invalid[:10])
    if not rows:
        print("No labelled rows found."); return

    stats = defaultdict(lambda: Counter())
    by_label = defaultdict(lambda: [0, 0])
    errors, correct = [], 0
    field_checks = Counter(); field_ok = Counter()

    for r, exp in rows:
        e = extract_event(r["message"], sender=r.get("sender") or None)
        pred = e.event_type.value if e else "NONE"
        ok = pred == exp
        correct += ok
        if e and e.confidence_label:
            by_label[e.confidence_label.value][0] += 1
            by_label[e.confidence_label.value][1] += ok
        stats[exp]["support"] += 1
        stats[pred]["predicted"] += 1
        if ok:
            stats[exp]["tp"] += 1
        else:
            errors.append((r["message"], exp, pred))
        if ok and e:
            for col, val in (("expected_activity", e.activity), ("expected_material", e.material),
                             ("expected_worker_count", e.worker_count)):
                want = (r.get(col) or "").strip().lower()
                if want:
                    field_checks[col] += 1
                    field_ok[col] += str(val).lower() == want if val is not None else 0

    n = len(rows)
    print(f"\nLabelled rows evaluated: {n}   (skipped unlabelled: {skipped})")
    print(f"Exact event-type accuracy: {100*correct/n:.1f}%  ({correct}/{n})")

    exp_none = [(m, e, p) for m, e, p in errors if e == "NONE"]
    miss = [(m, e, p) for m, e, p in errors if p == "NONE"]
    wrong = [(m, e, p) for m, e, p in errors if e != "NONE" and p != "NONE"]
    print(f"  false events (said NONE, system made an event) : {len(exp_none)}")
    print(f"  missed events (real fact, system found nothing): {len(miss)}")
    print(f"  wrong type (both non-NONE but different)        : {len(wrong)}")

    print(f"\n{'event type':20}{'support':>8}{'precision':>11}{'recall':>9}{'F1':>7}")
    for t in sorted(stats):
        s = stats[t]
        prec = s["tp"] / s["predicted"] if s["predicted"] else float("nan")
        rec = s["tp"] / s["support"] if s["support"] else float("nan")
        f1 = 2*prec*rec/(prec+rec) if prec == prec and rec == rec and (prec+rec) else float("nan")
        print(f"{t:20}{s['support']:>8}{prec:>11.2f}{rec:>9.2f}{f1:>7.2f}")

    print("\nAccuracy by confidence label (does the review gate actually help?):")
    for lab in ("accepted", "needs_review", "rejected"):
        tot, ok = by_label.get(lab, [0, 0])
        print(f"  {lab:13} events={tot:4}  correct={100*ok/tot:5.1f}%" if tot else f"  {lab:13} events=   0")
    for col in field_checks:
        print(f"Field accuracy when type correct - {col}: {100*field_ok[col]/field_checks[col]:.0f}% ({field_ok[col]}/{field_checks[col]})")

    print("\nFirst mistakes (message | expected | got):")
    for m, e, p in errors[:25]:
        print(f"  {m[:70]!r:74} {e:17} -> {p}")
    if a.errors_out:
        with open(a.errors_out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f); w.writerow(["message", "expected", "predicted"]); w.writerows(errors)
        print(f"\nAll {len(errors)} mistakes written to {a.errors_out}")


if __name__ == "__main__":
    main()
