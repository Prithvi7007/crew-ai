"""Private documents and immutable per-answer evidence, using the chat database."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

MAX_UPLOAD = int(os.getenv('CREW_UPLOAD_BYTES', 20 * 1024 * 1024))
MAX_TEXT = int(os.getenv('CREW_EXTRACT_BYTES', 2 * 1024 * 1024))
MAX_RETRIEVAL = int(os.getenv('CREW_RETRIEVAL_BYTES', 32 * 1024 * 1024))
TEXT_SUFFIXES = {'.txt', '.md', '.csv', '.py', '.js', '.ts', '.tsx', '.jsx', '.json',
                 '.sql', '.yaml', '.yml', '.html', '.css', '.xml', '.toml', '.log', '.r'}


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS research_files (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL,
        created REAL NOT NULL, data BLOB NOT NULL, chunks TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS research_evidence (
        message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
        evidence TEXT NOT NULL)''')


def extract(name, data):
    if not name or len(name) > 200 or any(x in name for x in ('/', '\\', '\x00', '\r', '\n')):
        raise ValueError('Use a filename without directories (up to 200 characters).')
    if not data or len(data) > MAX_UPLOAD:
        raise ValueError('File is empty or exceeds the configured upload size.')
    suffix = Path(name).suffix.casefold()
    if suffix == '.pdf':
        if not data.startswith(b'%PDF-'):
            raise ValueError('This is not a PDF file.')
        # Fixed parser code runs separately with address-space/CPU limits. Uploaded code never executes.
        try:
            p = subprocess.run([sys.executable, '-I', str(Path(__file__).with_name('document_worker.py')), str(MAX_TEXT)],
                               input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
        except subprocess.TimeoutExpired:
            raise ValueError('PDF extraction timed out. Try a smaller document.') from None
        if p.returncode:
            raise ValueError('PDF cannot be read within extraction resources; check encryption or export a smaller PDF.')
        try:
            chunks = json.loads(p.stdout)
        except (ValueError, UnicodeError):
            raise ValueError('PDF extraction failed.') from None
        if not chunks:
            raise ValueError('No selectable text found. Scanned PDFs need OCR before uploading.')
        return chunks
    if suffix not in TEXT_SUFFIXES:
        raise ValueError('Upload PDF, text, Markdown, CSV or a supported source-code file.')
    try:
        text = data.decode('utf-8-sig')
    except UnicodeError:
        raise ValueError('Text files must use UTF-8 encoding.') from None
    if '\x00' in text or not text.strip():
        raise ValueError('File contains binary data or no readable text.')
    if len(text.encode()) > MAX_TEXT:
        raise ValueError('Extracted text exceeds the configured size. Split the file first.')
    lines = text.splitlines()
    return [{'locator': f'lines {i+1}-{min(i+40, len(lines))}', 'text': '\n'.join(lines[i:i+40])}
            for i in range(0, len(lines), 40)]


def put(c, name, data, chunks):
    identifier = str(uuid4())
    created = time.time()
    c.execute('INSERT INTO research_files VALUES (?,?,?,?,?,?)',
              (identifier, name, len(data), created, data, json.dumps(chunks, ensure_ascii=False)))
    return {'id': identifier, 'name': name, 'size': len(data), 'created': created, 'chunks': len(chunks)}


def selected(c, identifiers, include_data=False):
    result, inputs, size = [], [], 0
    # Bound aggregate parser memory before materializing JSON from any selected document.
    rows, extracted = [], 0
    for identifier in dict.fromkeys(identifiers):
        row = c.execute('SELECT id,name,size,length(CAST(chunks AS BLOB)) AS extracted FROM research_files WHERE id=?', (identifier,)).fetchone()
        if row is None:
            raise ValueError('A selected file was removed. Select files again.')
        extracted += row['extracted']
        if extracted > MAX_RETRIEVAL:
            raise ValueError('Selected documents exceed retrieval memory policy. Select fewer or smaller documents.')
        rows.append(row)
    for row in rows:
        identifier = row['id']
        text = c.execute('SELECT chunks FROM research_files WHERE id=?', (identifier,)).fetchone()[0]
        result.extend({'source_id': identifier, 'name': row['name'], **chunk} for chunk in json.loads(text))
        item = {'name': f'{identifier}{Path(row["name"]).suffix.casefold()}'}
        if include_data:
            size += row['size']
            if size > int(os.getenv('CREW_PYTHON_INPUT_BYTES', 32 * 1024 * 1024)):
                raise ValueError('Selected Python file bytes exceed server resources. Select fewer or smaller files.')
            item['data'] = c.execute('SELECT data FROM research_files WHERE id=?', (identifier,)).fetchone()[0]
        inputs.append(item)
    return result, inputs


def evidence(c, message_id):
    row = c.execute('SELECT evidence FROM research_evidence WHERE message_id=?', (message_id,)).fetchone()
    return json.loads(row[0]) if row else None
