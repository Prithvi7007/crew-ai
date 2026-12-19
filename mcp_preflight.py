"""Read-only deployment gate; uses the same policy validators as runtime."""
import argparse
import json
import os
import mcp_registry
import mcp_write

def inspect(require_read=False, require_write=False):
    report = {"ok": False, "legacy": 0, "managed": 0, "writes": 0, "errors": []}
    try:
        legacy, managed = mcp_registry.catalogs()
        report.update(legacy=len(legacy), managed=len(managed))
        for server in legacy.values():
            try:
                mcp_registry.credential(server)
            except mcp_registry.McpUnavailable:
                report["errors"].append("legacy credential unavailable")
        if require_read and not (legacy or managed):
            report["errors"].append("read catalog required")
        raw = os.getenv(mcp_write.CATALOG_ENV, "")
        configured = len(json.loads(raw)["grants"]) if raw else 0
        grants = mcp_write.grants()
        report["writes"] = len(grants)
        if configured != len(grants):
            report["errors"].append("write credential unavailable")
        if require_write and not grants:
            report["errors"].append("write catalog required")
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        report["errors"].append("invalid MCP configuration")
    report["ok"] = not report["errors"]
    return report

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-read", action="store_true")
    parser.add_argument("--require-write", action="store_true")
    args = parser.parse_args()
    report = inspect(args.require_read, args.require_write)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["ok"] else 1

if __name__ == "__main__":
    raise SystemExit(main())
