"""Retain the nineteen previously reviewed acceptance runs; rerun one Standard case.

The isolated wrapper verifies the exact prompt/test-only source delta.
No change to the graph, tools, provider, or frozen request manifests.
"""
import argparse
import asyncio
import json
from pathlib import Path

from native_skill_failed_live_gate import PREVIOUS_SHA, cases, sha, verified_mode
from native_skill_live_gate import run_trials

LAST_SHA = "140c6f9d7c3b489f46a8b80bdf1672e3c8a41d48"
AFFECTED = ("open_partial", False)


async def main(previous, out, revision):
    assert len(revision) == 40 and revision not in (LAST_SHA, PREVIOUS_SHA)
    assert (previous / "candidate.sha").read_text().strip() == LAST_SHA
    original = previous.parent / ("crew-agent-harness-" + PREVIOUS_SHA[:12])
    assert (original / "candidate.sha").read_text().strip() == PREVIOUS_SHA
    groups = cases()
    membership = {key: group for group, manifest in groups.items() for key in manifest}
    expected = {(key, thinking) for key in membership for thinking in (False, True)}
    prior = previous / "targeted" / "combined-results.json"
    rows = json.loads(prior.read_text())
    assert len(rows) == len(expected) == 20
    assert {(row["case"], row["thinking"]) for row in rows} == expected
    retained = []
    for row in rows:
        key = (row["case"], row["thinking"])
        assert row["state"] == "passed" and verified_mode(row)
        assert row["revision"] in (LAST_SHA, PREVIOUS_SHA)
        root = previous / "targeted" if row["revision"] == LAST_SHA else original / membership[row["case"]]
        receipt = root / (key[0] + "-" + str(key[1]).lower()) / "receipt.json"
        assert sha(receipt) == row["receipt_sha256"]
        assert json.loads(receipt.read_text())["answer"].strip()
        if key != AFFECTED:
            retained.append({**row, "retained": True})
    assert len(retained) == 19
    out.mkdir(mode=0o700)
    fresh = await run_trials(out, [(groups["usefulness"][AFFECTED[0]], AFFECTED[1])], wait_for_lease=True)
    assert len(fresh) == 1 and (fresh[0]["case"], fresh[0]["thinking"]) == AFFECTED
    row = fresh[0]
    receipt = out / "open_partial-false" / "receipt.json"
    record = {**row, "revision": revision, "retained": False}
    review = {"case": AFFECTED[0], "thinking": AFFECTED[1], "error": row.get("error")}
    if receipt.is_file():
        data = json.loads(receipt.read_text())
        record["receipt_sha256"] = sha(receipt)
        review.update(answer=data["answer"], calls=data["calls"])
    combined = retained + [record]
    (out / "combined-results.json").write_text(json.dumps(combined, indent=2))
    (out / "semantic-review.json").write_text(json.dumps([review], ensure_ascii=False, indent=2))
    assert all(r["state"] == "passed" and verified_mode(r) for r in combined), "Affected live case failed"
    print("19 RETAINED + 1 FRESH ACTUAL-MODE TRIAL PASS; SEMANTIC REVIEW REQUIRED", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("previous", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("revision")
    args = parser.parse_args()
    asyncio.run(main(args.previous.resolve(), args.out.resolve(), args.revision))
