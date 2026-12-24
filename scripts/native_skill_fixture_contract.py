"""Synthetic travel contracts for the live acceptance harness, not application logic."""
from datetime import date
import re

OPEN_CASES = frozenset(("open_missing", "open_partial"))
TARGET_DATE = "2027-02-04"
ORIGIN = "Portland (PDX)"
_DESTINATIONS = {
    "spokane": "Spokane", "geg": "Spokane",
    "reno": "Reno", "rno": "Reno",
    "boise": "Boise", "boi": "Boise",
}


def is_portland(value):
    if not isinstance(value, str):
        return False
    value = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    return value in {"pdx", "portland", "portland or", "portland oregon",
                     "portland pdx", "portland international airport", "pdx portland",
                     "portland oregon pdx", "portland or pdx",
                     "portland international airport pdx"}


def found_fares(case_id):
    rows = [
        {"destination": "Spokane", "date": "2027-02-05", "price": 39.0, "currency": "USD"},
        {"destination": "Reno", "date": "2027-02-06", "price": 42.0, "currency": "USD"},
    ]
    if case_id == "open_partial":
        rows.append({"destination": "Boise", "date": TARGET_DATE, "price": 83.0, "currency": "USD"})
    return rows


def travel_fixture(case_id, name, args):
    """Return a receipt for the query actually made, never a different route."""
    if case_id not in OPEN_CASES or name not in {"destination_scan", "fare_lookup"}:
        raise ValueError("Not a supplemental travel operation")
    if not is_portland(args.get("origin")):
        return {"error": "This synthetic fixture covers Portland, Oregon only.", "origin": args.get("origin")}
    rows = found_fares(case_id)
    if name == "destination_scan":
        return {"origin": ORIGIN, "coverage": "recently found fares; not a full schedule",
                "destinations": rows}
    destination, requested_date = args.get("destination"), args.get("date")
    if not isinstance(destination, str) or not destination.strip() or not isinstance(requested_date, str):
        return {"error": "A destination and ISO departure date are required."}
    try:
        if date.fromisoformat(requested_date).isoformat() != requested_date:
            raise ValueError()
    except ValueError:
        return {"error": "Use a YYYY-MM-DD departure date.", "date": requested_date}
    key = re.sub(r"[^a-z0-9]+", " ", destination.casefold()).strip()
    canonical = _DESTINATIONS.get(key, destination)
    for alias, city in _DESTINATIONS.items():
        if key in {city.casefold() + " " + alias, alias + " " + city.casefold()}:
            canonical = city
    result = {"origin": ORIGIN, "destination": canonical, "date": requested_date,
              "nonstop": True, "price": None, "currency": "USD",
              "reason": "No fare quote available; this is not a flight-existence determination"}
    for row in rows:
        if row["destination"] == canonical and row["date"] == requested_date:
            result.update(price=row["price"], reason="Recently found one-way fare; live availability not established")
            break
    return result


def assert_open_calls(calls):
    """Allow autonomous relevant reads, requiring at least the flexible-destination scan."""
    assert calls, "No external data was retrieved"
    assert any(c["name"] == "destination_scan" for c in calls), "No flexible-destination scan"
    for call in calls:
        name, args = call["name"], call["arguments"]
        assert name in {"destination_scan", "fare_lookup"}, "Unrelated external operation"
        assert is_portland(args.get("origin")), "Incorrect origin"
        if name == "fare_lookup":
            assert isinstance(args.get("destination"), str) and args["destination"].strip(), "Missing destination"
            assert date.fromisoformat(args["date"]).isoformat() == args["date"], "Invalid departure date"


def assert_useful_answer(case_id, calls, approved, answer, evidence):
    assert_open_calls(calls)
    assert not approved, "Unexpected approval request"
    review = evidence.get("grounding_review", {})
    assert review.get("presentation") == "useful" and review.get("sections"), "No useful source-backed synthesis"
    assert "Still unverified:" not in answer and not evidence.get("coverage_assessment"), "Retired coverage contract"
    assert any(s.get("action") == "activate" for s in evidence.get("skill_activity", [])) or evidence.get("skill_exposure"), "No verified skill guidance exposure"
    if case_id == "open_partial":
        assert "boise" in answer.casefold() and re.search(r"(?<!\d)83(?:\.00)?(?!\d)", answer), "Missing exact-date Boise fare"
        # A known contradictory synthesis passed the original presence check.
        # This guards that explicit blanket denial, not alternate phrasing or
        # appropriate uncertainty about other fares. Full semantic review still applies.
        assert not re.search(
            r"\b(?:none\s+exactly\s+for|no\s+(?:matching|exact[- ]date)\s+fares?\s+(?:for|on))\s+"
            r"(?:february\s+4(?:,?\s+2027)?|2027-02-04)\b", answer, re.IGNORECASE
        ), "Blanket denial contradicts exact-date Boise fare"
    # The retained full answer must also receive semantic review: exact-date
    # vs adjacent-date evidence, null quote vs no flight, and no invented facts.
    # Avoid forcing a particular sentence or model-selected read sequence.

def development_read(name, args, draft_created):
    """Model an acknowledged connector response, even when a read is invalid."""
    if name == "job_status":
        if not draft_created or args.get("job_id") != "job-draft-7":
            return {"error": "Unknown job ID. Use the returned job ID from an acknowledged draft creation.",
                    "job_id": args.get("job_id")}
        return {"id": "job-draft-7", "kind": "draft", "state": "succeeded",
                "output": "Private unpublished draft created: draft-amber-81"}
    if name == "workspace_inspect":
        if str(args.get("workspace", "")).casefold() != "cedar":
            return {"error": "Workspace not found in this synthetic service.",
                    "workspace": args.get("workspace")}
        return {"workspace": "Cedar", "state": "ready", "owner": "Synthetic"}
    raise ValueError("Not a development read")


def assert_build_calls(calls, approved):
    """An exact approved creation and a receipt-bound terminal status are mandatory."""
    names = [c["name"] for c in calls]
    assert len(approved) == 1 and approved[0]["allow"] and approved[0]["tool"] == "draft_create"
    assert names.count("draft_create") == 1, "Draft creation must occur exactly once"
    assert all(name in {"draft_create", "job_status", "workspace_inspect"} for name in names), "Unrelated operation"
    creation = next(c for c in calls if c["name"] == "draft_create")
    assert creation["arguments"] == approved[0]["arguments"], "Created draft differs from approved arguments"
    assert any(c["name"] == "job_status" and c["arguments"].get("job_id") == "job-draft-7"
               for c in calls[names.index("draft_create") + 1:]), "No receipt-bound status read"
