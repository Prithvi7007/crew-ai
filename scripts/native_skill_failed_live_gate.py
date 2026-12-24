"""Rerun only the five failed trials from the frozen v0.24.0 acceptance run.

The 15 passing receipts are retained with their original revision and provenance.
This targeted gate is only valid for a revision whose changes are test-only.
The VPS wrapper independently verifies that exact source-tree boundary.
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path

from native_skill_live_gate import ROOT, MANIFEST_SHA, run_trials

PREVIOUS_SHA = "2bc06ded07068abbe6164f6971101d78ff76e050"
USEFULNESS_SHA = "2e6f4bb6b368d0a885f92c4bbd17621ba0ab3369e525fbecd388e69c16bb76f2"
FAILED = frozenset({
    ("build_draft", True),
    ("open_missing", False), ("open_missing", True),
    ("open_partial", False), ("open_partial", True),
})


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cases():
    manifests = {"holdout": ("native_skill_holdout.json", MANIFEST_SHA),
                 "usefulness": ("usefulness_live_holdout.json", USEFULNESS_SHA)}
    by_group = {}
    for group, (filename, expected) in manifests.items():
        path = ROOT / "validation" / filename
        assert sha(path) == expected, "Acceptance prompt manifest changed"
        by_group[group] = {c["id"]: c for c in json.loads(path.read_text())["cases"]}
    return by_group


def verified_mode(row):
    proof = row.get("model_contract", {})
    return (type(row["thinking"]) is bool and proof.get("thinking") is row["thinking"]
            and proof.get("completed_requests", 0) > 0 and proof.get("native_tool_requests", 0) > 0
            and proof.get("reviewed_catalog_plans") == 0)


def retained_results(previous, groups):
    assert (previous / "candidate.sha").read_text().strip() == PREVIOUS_SHA
    all_rows, selected = {}, []
    for group, manifest in groups.items():
        path = previous / group / "results.json"
        rows = json.loads(path.read_text())
        expected = {(case, thinking) for case in manifest for thinking in (False, True)}
        assert len(rows) == len(expected) and {(r["case"], r["thinking"]) for r in rows} == expected
        for row in rows:
            key = (row["case"], row["thinking"])
            assert key not in all_rows and verified_mode(row), "Missing original actual-mode evidence"
            assert row["state"] in {"passed", "failed"}
            if row["state"] == "failed":
                selected.append((manifest[key[0]], key[1]))
            else:
                receipt = previous / group / (key[0] + "-" + str(key[1]).lower()) / "receipt.json"
                assert receipt.is_file() and json.loads(receipt.read_text())["answer"].strip()
                all_rows[key] = {**row, "revision": PREVIOUS_SHA, "retained": True,
                                 "receipt_sha256": sha(receipt), "results_sha256": sha(path)}
    assert len(all_rows) == 15 and len(selected) == 5
    assert {(case["id"], thinking) for case, thinking in selected} == FAILED
    return all_rows, selected


async def main(previous, out, revision):
    assert revision != PREVIOUS_SHA and len(revision) == 40 and all(c in "0123456789abcdef" for c in revision)
    groups = cases()
    retained, selected = retained_results(previous, groups)
    out.mkdir(mode=0o700)
    fresh = await run_trials(out, selected, wait_for_lease=True)
    assert len(fresh) == 5 and {(r["case"], r["thinking"]) for r in fresh} == FAILED
    combined = list(retained.values())
    review = []
    for row in fresh:
        path = out / (row["case"] + "-" + str(row["thinking"]).lower()) / "receipt.json"
        record = {**row, "revision": revision, "retained": False}
        if path.is_file():
            receipt = json.loads(path.read_text())
            record["receipt_sha256"] = sha(path)
            review.append({"case": row["case"], "thinking": row["thinking"],
                           "answer": receipt["answer"], "calls": receipt["calls"]})
        else:
            review.append({"case": row["case"], "thinking": row["thinking"], "error": row.get("error"),
                           "fixture_trace": (path.parent / "fixture-calls.jsonl").read_text()[-1200:]
                               if (path.parent / "fixture-calls.jsonl").is_file() else ""})
        combined.append(record)
    assert len(combined) == 20
    (out / "combined-results.json").write_text(json.dumps(combined, indent=2))
    (out / "semantic-review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2))
    assert all(r["state"] == "passed" and verified_mode(r) for r in combined), "Targeted live acceptance failed"
    print("20 AUTOMATED TRIALS PASS; FULL SEMANTIC ANSWER REVIEW REQUIRED", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("previous", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    asyncio.run(main(args.previous.resolve(), args.out.resolve(), args.revision))
