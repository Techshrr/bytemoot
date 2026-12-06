#!/usr/bin/env python3
"""Validate the canonical FINAL data dictionary and optionally write a derived JSON summary.

This repository's source of truth is schema/data_dictionary.csv and docs/02.
It does NOT rewrite released Django migrations or the canonical source documents.
"""
from __future__ import annotations
import argparse
import csv
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "schema" / "data_dictionary.csv"

def analyze():
    with PATH.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    needed = {"table_name", "module", "field_name", "logical_type", "nullable"}
    assert rows and needed.issubset(rows[0]), "Invalid data dictionary headers"
    pairs = [(r["table_name"], r["field_name"]) for r in rows]
    counts = Counter(r["table_name"] for r in rows)
    assert len(rows) == 244 and len(counts) == 29, (
        f"Expected 29 tables (24+ADR-022/026/028) and 244 fields (204+ADR-022/023/025/026/027/028); "
        f"got {len(counts)}/{len(rows)}"
    )
    assert len(pairs) == len(set(pairs)), "Duplicate (table, field) in dictionary"
    return {"baseline": "v1.0.1 FINAL", "table_count": len(counts), "field_count": len(rows), "tables": dict(sorted(counts.items()))}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--write-summary", action="store_true", help="Write derived schema summary JSON (not an executable migration)")
    args=p.parse_args()
    result=analyze()
    if args.write_summary:
        path=ROOT/"schema"/"schema-summary.json"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        print(f"Wrote {path}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
if __name__=="__main__":
    main()
