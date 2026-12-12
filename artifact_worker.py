"""Fixed, bounded parser for untrusted generated document bytes.

Verifies document structure, not visual fidelity or factual correctness.
No document code, external relationships, or macros are executed.
"""
import io
import resource
import sys
import zipfile
from xml.etree import ElementTree

resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
resource.setrlimit(resource.RLIMIT_CPU, (8, 8))
MAX_BYTES = int(sys.argv[2]) if len(sys.argv)>2 else 1048576
if not 1048576 <= MAX_BYTES <= 8388608:
    raise ValueError('Invalid artifact validation policy')
MAX_EXPANDED = 16 * 1024 * 1024
ROOTS = {
    'docx': ('word/document.xml', '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}document'),
    'xlsx': ('xl/workbook.xml', '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}workbook'),
    'pptx': ('ppt/presentation.xml', '{http://schemas.openxmlformats.org/presentationml/2006/main}presentation'),
}


def xml(raw):
    # OOXML uses UTF-8 XML; reject DTD/entity declarations and alternate encodings.
    text = raw.decode('utf-8-sig')
    if '\x00' in text or '<!DOCTYPE' in text.upper() or '<!ENTITY' in text.upper():
        raise ValueError('Unsupported XML declaration')
    return ElementTree.fromstring(text)


def office(raw, kind):
    part, root = ROOTS[kind]
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        infos = archive.infolist()
        names = [i.filename for i in infos]
        if len(infos) > 512 or len(set(names)) != len(names) or sum(i.file_size for i in infos) > MAX_EXPANDED:
            raise ValueError('Archive exceeds validation bounds')
        if any(i.flag_bits & 1 or i.filename.startswith('/') or '..' in i.filename.split('/') or '\\' in i.filename for i in infos):
            raise ValueError('Unsafe or encrypted archive member')
        if archive.testzip() is not None:
            raise ValueError('Corrupt archive member')
        manifest = xml(archive.read('[Content_Types].xml'))
        if manifest.tag != '{http://schemas.openxmlformats.org/package/2006/content-types}Types':
            raise ValueError('Invalid content type manifest')
        relationships = xml(archive.read('_rels/.rels'))
        if relationships.tag != '{http://schemas.openxmlformats.org/package/2006/relationships}Relationships':
            raise ValueError('Invalid package relationships')
        if not any(e.attrib.get('PartName') == '/' + part for e in manifest):
            raise ValueError('Missing document content type')
        if not any(e.attrib.get('Type', '').endswith('/officeDocument') and e.attrib.get('Target', '').lstrip('/') == part and e.attrib.get('TargetMode') != 'External' for e in relationships):
            raise ValueError('Missing document relationship')
        if xml(archive.read(part)).tag != root:
            raise ValueError('Wrong document type')


def pdf(raw):
    from pypdf import PdfReader
    if not raw.startswith(b'%PDF-') or not raw.rstrip().endswith(b'%%EOF'):
        raise ValueError('Invalid PDF boundaries')
    reader = PdfReader(io.BytesIO(raw), strict=True)
    if reader.is_encrypted or not 0 < len(reader.pages) <= 1000:
        raise ValueError('Encrypted or empty document')
    for page in reader.pages:
        # Read page objects and media boxes to detect invalid page trees.
        _ = page.mediabox.width, page.mediabox.height


def main():
    kind = sys.argv[1]
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('Document exceeds validation bounds')
    if kind == 'pdf':
        pdf(raw)
    else:
        office(raw, kind)


if __name__ == '__main__':
    main()
