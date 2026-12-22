"""Explicit, opt-in performance measurements; application assertions stay hard."""
from contextlib import contextmanager
from contextvars import ContextVar

_report = ContextVar("live_model_report", default=None)


def active():
    return _report.get() is not None


@contextmanager
def collect(report):
    token = _report.set(report)
    try:
        yield report
    finally:
        _report.reset(token)


def score(condition, description, strict_check):
    passed = bool(condition)
    report = _report.get()
    if report is None:
        strict_check(passed, description)
    else:
        report["model_checks"].append({"case": _case.get(), "assertion": description, "passed": passed})
    return passed


def record_run(run):
    report = _report.get()
    if report is not None:
        metrics = run.get("metrics", {})
        if any(row["id"] == run["id"] for row in report["real_runs"]):
            return
        report["real_runs"].append({
            "case": _case.get(), "id": run["id"], "model": run.get("model"), "workflow": run.get("workflow"),
            "tokens": metrics.get("tokens"), "state": run.get("state"),
        })

_case = ContextVar("live_model_case", default=None)


@contextmanager
def scenario(name):
    report = _report.get()
    token = _case.set(name)
    outcome = {"case": name, "application": "passed"}
    try:
        yield
    except BaseException:
        outcome["application"] = "failed"
        raise
    finally:
        if report is not None:
            report["cases"].append(outcome)
        _case.reset(token)


def run_case(name, function, *args, **kwargs):
    with scenario(name):
        return function(*args, **kwargs)
