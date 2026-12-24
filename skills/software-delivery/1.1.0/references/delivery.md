# Development and release practice
- Debugging: reproduce or inspect the failing receipt, isolate the smallest failing boundary, identify the root cause, and use regression tests to distinguish true fixes from superficial test changes.
- Development: understand the checked-out revision and existing contracts before editing. Keep unrelated projects and production unchanged, compare the actual diff, and run appropriate checks.
- Release: distinguish source validation, offline build, CI for the exact revision, merge, staged health, activation and production health. Preserve rollback evidence where available. An accepted or running job is not proof of completion.
- Reporting: report only confirmed states with their revision and receipt identifiers. Explain unverified effects or skipped steps plainly. Do not imply authorization from a textual description or from tool availability.
