#!/usr/bin/env python3
"""Non-destructive checks for ByteMoot design baseline. No external dependencies."""
from __future__ import annotations
import csv
import re
from pathlib import Path
from importlib.util import spec_from_file_location, module_from_spec
ROOT=Path(__file__).resolve().parents[1]
def fail(message): raise SystemExit("SPEC CHECK FAIL: "+message)
def main():
    readme=(ROOT/"README.md").read_text(encoding="utf-8")
    docs=sorted((ROOT/"docs").glob("[0-9][0-9]-*.md"))
    canonical=[p for p in docs if 1 <= int(p.name[:2]) <= 28]
    if len(canonical)!=28 or {p.name[:2] for p in canonical}!={f"{i:02d}" for i in range(1,29)}:
        fail("The 28 frozen FINAL topic specifications must remain present; later numbered supplements are allowed")
    missing=[]
    for match in re.finditer(r"\]\(([^)#]+?)(?:#[^)]*)?\)",readme):
        ref=match.group(1)
        if "://" not in ref and not ref.startswith("mailto:") and not (ROOT/ref).exists():
            missing.append(ref)
    if missing: fail("Broken README links: "+", ".join(missing))
    with (ROOT/"schema/data_dictionary.csv").open(encoding="utf-8-sig",newline="") as f:
        rows=list(csv.DictReader(f))
    if len(rows)!=209 or len({r["table_name"] for r in rows})!=25:
        fail("Schema drift from 25 tables / 209 fields (24 baseline + ADR-022/023/025 additions)")
    if len({(r["table_name"],r["field_name"]) for r in rows})!=209: fail("Duplicate schema field")
    if not (ROOT/"schema/bytemoot-er-diagram.mmd").read_text(encoding="utf-8").startswith("erDiagram"):fail("Invalid ERD")
    with (ROOT/"quality/TEST-REGISTER.csv").open(encoding="utf-8-sig",newline="") as f:
        tests=list(csv.DictReader(f))
    if len(tests)!=76 or len({t["test_id"] for t in tests})!=76: fail("Test register count/uniqueness")
    if any(t["status"] not in {"NOT_RUN","PASS","FAIL","BLOCKED"} for t in tests):fail("Invalid test status")
    for f in ["AGENTS.md","CLAUDE.md",".github/copilot-instructions.md","docs/DEVELOPMENT-START-HERE.md"]:
        if not (ROOT/f).exists():fail("Missing AI guidance "+f)
    print("SPEC CHECK PASS: 28 docs; 25 tables (24+ADR-022); 209 fields (204+ADR-022/023/025); 76 test cases; links/guidance present")
if __name__=="__main__": main()
