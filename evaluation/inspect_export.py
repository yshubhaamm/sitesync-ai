"""
Step 1 of real-world validation: run the pipeline on a REAL WhatsApp export and
see coverage + what it misses. Also writes a CSV of randomly sampled messages
for a human (site engineer / you) to label.

    python evaluation/inspect_export.py "C:\\path\\to\\WhatsApp Chat with Site Group.txt" --sample 150

Outputs (next to the export unless --outdir given):
    label_me.csv        random sample of messages; fill the `expected_event_type` column
    (console)           coverage stats + most common words in messages that produced NO event

Tip: anonymise names/phone numbers before sharing exports with anyone.
"""
import argparse
import csv
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import whatsapp_parser                      # noqa: E402
from app.services.event_extractor import extract_event        # noqa: E402

MEDIA_RE = re.compile(r"<media omitted>|\(file attached\)|\.(?:jpg|jpeg|png|mp4|pdf|opus|webp)\b|this message was deleted", re.I)
EVENT_TYPES = ("WORK_STARTED WORK_COMPLETED WORK_DELAYED WORK_PLANNED MATERIAL_REQUEST MATERIAL_EXPECTED "
               "MATERIAL_RECEIVED MATERIAL_DELAYED LABOR_UPDATE SITE_ISSUE NONE").split()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export_path")
    ap.add_argument("--sample", type=int, default=150, help="how many random messages to write for labelling")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--outdir", default=None)
    a = ap.parse_args()

    path = Path(a.export_path)
    msgs = whatsapp_parser.parse_export_file(str(path))
    real = [m for m in msgs if not m.is_system_message]
    media = [m for m in real if MEDIA_RE.search(m.text)]
    text_msgs = [m for m in real if not MEDIA_RE.search(m.text)]

    results = [(m, extract_event(m.text, sender=m.sender, timestamp=m.timestamp)) for m in text_msgs]
    with_event = [(m, e) for m, e in results if e]
    no_event = [m for m, e in results if not e]
    multiline = [m for m in text_msgs if "\n" in m.text]
    devanagari = [m for m in text_msgs if re.search(r"[\u0900-\u097F]", m.text)]

    print(f"\nFile: {path.name}")
    print(f"Lines parsed into messages : {len(msgs):,}  (system: {len(msgs)-len(real):,}, media/deleted: {len(media):,})")
    dts = [m.timestamp for m in text_msgs if m.timestamp]
    if dts:
        print(f"Date range                 : {min(dts):%d %b %Y} -> {max(dts):%d %b %Y}  ({len({d.date() for d in dts})} active days)")
    print(f"Senders                    : {len({m.sender for m in text_msgs})}")
    print(f"Text messages analysed     : {len(text_msgs):,}")
    if text_msgs:
        print(f"  -> produced an event     : {len(with_event):,}  ({100*len(with_event)/len(text_msgs):.0f}%)")
        print(f"  -> produced NO event     : {len(no_event):,}  ({100*len(no_event)/len(text_msgs):.0f}%)")
        print(f"Multi-line messages        : {len(multiline):,}  <- each yields AT MOST ONE event, extra facts in it are lost")
        print(f"Messages with Devanagari   : {len(devanagari):,}  <- not supported (Roman Hinglish/English only)")
    print("\nEvent types found          :", dict(Counter(e.event_type.value for _, e in with_event)))
    print("Confidence labels          :", dict(Counter(e.confidence_label.value for _, e in with_event if e.confidence_label)))

    words = Counter(w for m in no_event for w in re.findall(r"[a-zA-Z]{3,}", m.text.lower()))
    print("\nMost common words in messages that produced NO event (vocabulary-gap candidates):")
    print("  " + ", ".join(f"{w}({c})" for w, c in words.most_common(40)))

    rng = random.Random(a.seed)
    sample = rng.sample(text_msgs, min(a.sample, len(text_msgs)))
    outdir = Path(a.outdir) if a.outdir else path.parent
    out = outdir / "label_me.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:       # utf-8-sig so Excel shows Hindi correctly
        w = csv.writer(f)
        w.writerow(["message", "sender", "timestamp", "predicted_event_type", "confidence", "expected_event_type",
                    "expected_activity", "expected_material", "expected_worker_count"])
        for m in sample:
            e = extract_event(m.text, sender=m.sender, timestamp=m.timestamp)
            w.writerow([m.text, m.sender, m.timestamp, e.event_type.value if e else "NONE",
                        f"{e.confidence:.2f}" if e else "", "", "", "", ""])
    print(f"\nWrote {len(sample)} random messages to: {out}")
    print("Now fill `expected_event_type` yourself (one of: " + ", ".join(EVENT_TYPES) + ").")
    print("Do NOT copy the predicted column - label from what the message actually means. Then run evaluate_events.py.")


if __name__ == "__main__":
    main()
