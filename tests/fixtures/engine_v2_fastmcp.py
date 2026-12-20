"""Real protocol fixture; it has no external tools or credentials."""
import sys
from typing import Optional

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel

server = FastMCP("engine-v2-contract", host="127.0.0.1",
                 port=int(sys.argv[2]) if len(sys.argv) > 2 else 8000)

class Query(BaseModel):
    name: str
    count: int

@server.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def scalar(value: str) -> str:
    return value

@server.tool()
def nullable(value: Optional[str] = None) -> str:
    return value or "null"

@server.tool()
def strings(values: list[str]) -> list[str]:
    return values

@server.tool()
def nested(query: Query) -> Query:
    return query

@server.tool()
def fail() -> str:
    raise ValueError("fixture error: invalid query")

@server.tool()
def large() -> str:
    return "x" * 1_000_000

if __name__ == "__main__":
    server.run(transport=sys.argv[1] if len(sys.argv) > 1 else "stdio")
