"""Fixed, bounded parser for untrusted generated document bytes.

Verifies document structure, not visual fidelity or factual correctness.
No document code, external relationships, or macros are executed.
"""
import io
import struct
import zlib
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


def office(raw, kind, denied=()):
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
        if denied and any(secret in archive.read(i) for i in infos for secret in denied):
            raise ValueError('Export contains reflected credentials')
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


def png(raw, denied=()):
    # Structural validation with bounded dimensions and streaming CRC checks.
    # Provider credential scanning also bounds compressed IDAT expansion.
    # No visual or factual quality claim.
    if not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('Invalid PNG signature')
    offset=8
    count=0
    seen_data=False
    compressed=bytearray()
    while offset+12<=len(raw):
        size,kind=struct.unpack_from('>I4s',raw,offset)
        end=offset+12+size
        if end>len(raw):raise ValueError('Truncated PNG chunk')
        data=raw[offset+8:offset+8+size]
        crc=struct.unpack_from('>I',raw,end-4)[0]
        if zlib.crc32(kind+data)&0xffffffff!=crc:raise ValueError('Invalid PNG CRC')
        if count==0:
            if kind!=b'IHDR' or size!=13:raise ValueError('Missing PNG header')
            width,height,depth,color,compression,filtering,interlace=struct.unpack('>IIBBBBB',data)
            if not 0<width<=8192 or not 0<height<=8192 or width*height>32000000:
                raise ValueError('PNG dimensions exceed validation bounds')
            if color not in {0,2,3,4,6} or depth not in {1,2,4,8,16} or compression or filtering or interlace not in (0,1):
                raise ValueError('Invalid PNG header')
        elif kind==b'IHDR':raise ValueError('Duplicate PNG header')
        if denied:
            # Restrict provider PNGs to known uncompressed ancillary chunks.
            # Reject compressed text/profile and unknown opaque chunks.
            if kind not in {b'IHDR',b'PLTE',b'IDAT',b'IEND',b'tEXt',b'pHYs',
                            b'tRNS',b'sRGB',b'gAMA',b'cHRM',b'sBIT',b'bKGD',
                            b'hIST',b'tIME'}:
                raise ValueError('Unsupported provider PNG chunk')
            if kind==b'IDAT':compressed.extend(data)
        if kind==b'IDAT' and size:seen_data=True
        if kind==b'IEND':
            if size or not seen_data or end!=len(raw):raise ValueError('Invalid PNG ending')
            if denied:
                dec=zlib.decompressobj()
                expanded=dec.decompress(compressed,MAX_EXPANDED+1)
                if len(expanded)>MAX_EXPANDED or dec.unconsumed_tail or not dec.eof or dec.unused_data:
                    raise ValueError('Provider PNG expansion exceeds validation bounds')
                if any(secret in expanded for secret in denied):
                    raise ValueError('Export contains reflected credentials')
            return
        count+=1
        if count>4096:raise ValueError('Too many PNG chunks')
        offset=end
    raise ValueError('Missing PNG ending')


def main():
    kind = sys.argv[1]
    denied=()
    if len(sys.argv)>3 and sys.argv[3]=='--deny-reflection':
        import base64
        count=struct.unpack('>I',sys.stdin.buffer.read(4))[0]
        if not 1<=count<=4096:raise ValueError('Invalid private validation input')
        token=sys.stdin.buffer.read(count)
        if len(token)!=count:raise ValueError('Invalid private validation input')
        denied=(token,base64.b64encode(token))
    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if denied and any(secret in raw for secret in denied):raise ValueError('Export contains reflected credentials')
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('Document exceeds validation bounds')
    if kind == 'png':
        png(raw,denied)
    elif kind == 'pdf':
        pdf(raw)
    else:
        office(raw, kind, denied)


if __name__ == '__main__':
    main()
