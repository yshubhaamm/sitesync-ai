"""
Throughput of the REAL import pipeline (parse -> extract -> dedup -> SQLite -> milestones -> reports)
on a synthetic chat. From the project root:   python evaluation/benchmark_scale.py --sizes 1000 5000

Synthetic, single process, one SQLite file: it says nothing about accuracy or concurrent users.
"""
import argparse, random, sys, tempfile, time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.config import Settings                                   # noqa: E402
from app.db.database import connect, init_db                      # noqa: E402
from app.services.import_service import import_chat               # noqa: E402

SENDERS = ["Ramesh Kumar", "Suresh Contractor", "Site Supervisor", "Anil Mistri"]
FACTS = ["{a} shuru ho gaya", "{a} complete ho gaya", "{a} 40% complete hai", "{n} labour aaye", "cement kal ayega",
         "{n} bags cement aa gaya", "cement abhi tak nahi aaya", "baarish ki wajah se kaam ruk gaya", "Kal {a} start hoga",
         "crack in the first floor wall"]
NOISE = ["good morning sir", "ok", "ji sir", "<Media omitted>", "thik hai"]
ACTS = ["brickwork", "plastering", "slab", "tiling", "painting", "plumbing", "wiring", "flooring", "waterproofing"]


def make_chat(n, days=30, seed=7):
    rng, start, per_day, lines = random.Random(seed), datetime(2024, 1, 1, 8, 0), max(1, n // days), []
    for i in range(n):
        ts = start + timedelta(days=i // per_day, minutes=(i % per_day) * max(1, 600 // per_day))
        text = rng.choice(NOISE) if rng.random() < 0.3 else rng.choice(FACTS).format(a=rng.choice(ACTS), n=rng.randint(2, 60))
        lines.append(f"{ts:%d/%m/%y}, {ts:%I:%M %p}".lower() + f" - {rng.choice(SENDERS)}: {text}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--sizes", type=int, nargs="+", default=[1000, 5000]); a = ap.parse_args()
    for n in a.sizes:
        db = str(Path(tempfile.mkdtemp()) / "bench.db"); init_db(db); conn = connect(db)
        raw = make_chat(n); t0 = time.perf_counter()
        out = import_chat(conn, Settings(db_path=db, _env_file=None), project_id="bench", raw_text=raw, source="paste")
        dt = time.perf_counter() - t0
        print(f"{n:>7,} messages -> {out['events']['created']:>6,} events, {len(out['dates_affected'])} daily reports in {dt:6.2f}s "
              f"= {n/dt:6.0f} messages/s (db {Path(db).stat().st_size/1e6:.1f} MB)")
        conn.close()
