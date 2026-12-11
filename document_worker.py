"""Fixed PDF parser subprocess; this is not the generated-Python sandbox."""
import io
import json
import resource
import sys

resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
from pypdf import PdfReader

limit = int(sys.argv[1])
reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()), strict=True)
if reader.is_encrypted:
    raise SystemExit(1)
result, used = [], 0
for index, page in enumerate(reader.pages):
    text = page.extract_text() or ''
    used += len(text.encode())
    if used > limit:
        raise SystemExit(1)
    if text.strip():
        result.append({'locator': f'page {index+1}', 'text': text})
sys.stdout.write(json.dumps(result, ensure_ascii=False))
