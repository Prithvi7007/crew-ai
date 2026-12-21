import asyncio
import json

import httpx
import pytest

from research_store import extract
from web_research import SearchUnavailable, public_url, search
from python_runner import docker_command, validate


def test_text_extraction_preserves_line_numbers_unicode_and_code():
    chunks = extract('example.py', ('\n'.join('print("東京") # ' + str(i) for i in range(45))).encode())
    assert [c['locator'] for c in chunks] == ['lines 1-40', 'lines 41-45']
    assert chunks[1]['text'].endswith('# 44')


@pytest.mark.parametrize('name,data', [('x.exe', b'x'), ('../x.txt', b'x'), ('x.txt', b'\x00'),
                                       ('x.txt', b'\xff'), ('x.pdf', b'notpdf'), ('x.md', b'')])
def test_invalid_documents(name, data):
    with pytest.raises(ValueError):
        extract(name, data)


def test_pdf_pages_and_scan_error():
    import io
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    w = PdfWriter()
    p = w.add_blank_page(200, 200)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'), NameObject('/BaseFont'): NameObject('/Helvetica')})
    p[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): w._add_object(font)})})
    stream = DecodedStreamObject(); stream.set_data(b'BT /F1 12 Tf 10 10 Td (Annual revenue 42) Tj ET')
    p[NameObject('/Contents')] = w._add_object(stream)
    out = io.BytesIO(); w.write(out)
    assert extract('a.pdf', out.getvalue()) == [{'locator': 'page 1', 'text': 'Annual revenue 42'}]
    blank = PdfWriter(); blank.add_blank_page(200, 200); out = io.BytesIO(); blank.write(out)
    with pytest.raises(ValueError, match='OCR'):
        extract('scan.pdf', out.getvalue())


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'https://user:pass@example.com', 'http://127.0.0.1/x',
                                  'http://[::1]/', 'http://169.254.169.254/', 'https://x.local/', 'https://example.com:8091/',
                                  'https://example.com/\nfoo', 'file:///etc/passwd'])
def test_search_links_deny_unsafe_destinations(url):
    assert public_url(url) is None


def test_search_results_no_follow_or_source_fetch():
    seen = []
    def handler(request):
        seen.append((request.url.host,request.url.path))
        assert request.url.host=='search.internal'
        if request.url.path=='/config':
            assert not request.url.params
            return httpx.Response(200,json={'engines':[{'name':'fixture','categories':['general'],'enabled':True}]})
        assert request.url.path=='/search' and request.url.params['engines']=='fixture'
        assert request.url.params['q'] == 'forecasting'
        return httpx.Response(200, json={'results': [
            {'url': 'https://example.org/a', 'title': '<script>title</script>', 'content': 'Annual report'},
            {'url': 'https://example.org/a', 'title': 'duplicate'}, {'url': 'file:///etc/passwd'}, {'url': 'http://127.0.0.1'}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await search('http://search.internal', 'forecasting', client)
    sources = asyncio.run(run())
    assert seen == [('search.internal','/config'),('search.internal','/search')]
    assert len(sources) == 1
    assert sources[0]['url'] == 'https://example.org/a'
    assert sources[0]['text'] == 'Annual report' and sources[0]['retrieved']


def test_search_failure_is_not_fabricated_evidence():
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as client:
            await search('http://search', 'q', client)
    with pytest.raises(SearchUnavailable):
        asyncio.run(run())


def test_container_has_no_host_mounts_network_or_privileges():
    cmd = docker_command('crew-python-test')
    assert cmd[cmd.index('--network')+1] == 'none'
    assert cmd[cmd.index('--user')+1] == '65532:65532'
    assert '--read-only' in cmd and '--cap-drop' in cmd and 'no-new-privileges' in cmd
    assert not set(cmd) & {'--privileged', '--volume', '--mount', '-v', '--gpus', '--env-file'}
    assert '--memory' in cmd and '--pids-limit' in cmd


@pytest.mark.parametrize('payload', [{'code': '1', 'files': [{'name': '../secret', 'data': 'YQ=='}]},
    {'code': '1', 'files': [], 'image': 'evil'}, {'code': '', 'files': []},
    {'code': '1', 'files': [{'name': 'a', 'data': 'not-base64'}]}])
def test_runner_rejects_paths_and_extra_privilege_inputs(payload):
    with pytest.raises(ValueError):
        validate(payload)
