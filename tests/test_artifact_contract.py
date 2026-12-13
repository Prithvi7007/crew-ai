"""Verify downloaded bytes and exercise the real graph's bounded repair gate."""
import asyncio
import base64
import hashlib
import io
import json
import zipfile

import pytest
from pypdf import PdfWriter

import artifact_contract
import model_backend
import python_tools
import research_chat
from test_research_api import research_client


def artifact(name, raw):
    return {'name':name, 'size':len(raw), 'sha256':hashlib.sha256(raw).hexdigest(),
            'data':base64.b64encode(raw).decode()}


def pdf():
    stream=io.BytesIO()
    writer=PdfWriter()
    writer.add_blank_page(width=612,height=792)
    writer.write(stream)
    return stream.getvalue()


def result(code='test', artifacts=None, exit_code=0):
    return {'code':code,'stdout':'finished','stderr':'','exit_code':exit_code,
            'timed_out':False,'truncated':False,'artifacts':artifacts or []}


def test_valid_pdf_and_fake_extension():
    good=artifact('report.pdf',pdf())
    fake=artifact('fake.pdf',b'%PDF-1.7\nnot a real document\n%%EOF')
    checked=asyncio.run(artifact_contract.inspect_result(result(artifacts=[good,fake]),['pdf']))
    assert checked['document_validation']=={'accepted':['pdf'],'rejected':['fake.pdf']}
    assert checked['artifacts']==[{**good,'verified_document':True}]
    assert artifact_contract.missing(['pdf'],{'python':[checked]})==[]


def test_hash_mismatch_failed_process_and_empty_output():
    good=artifact('report.pdf',pdf())
    bad={**good,'sha256':'0'*64}
    for output in (result(artifacts=[bad]),result(artifacts=[good],exit_code=1),result()):
        checked=asyncio.run(artifact_contract.inspect_result(output,['pdf']))
        assert not checked['artifacts']
        assert artifact_contract.missing(['pdf'],{'python':[checked]})==['pdf']
        assert 'could not' in artifact_contract.final_text(['pdf'],{'python':[checked]})


@pytest.mark.parametrize('kind,part,namespace,tag',[
    ('docx','word/document.xml','wordprocessingml','document'),
    ('xlsx','xl/workbook.xml','spreadsheetml','workbook'),
    ('pptx','ppt/presentation.xml','presentationml','presentation'),
])
def test_office_container_structure(kind,part,namespace,tag):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/'+part+'" ContentType="application/test"/></Types>')
        z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="'+part+'"/></Relationships>')
        z.writestr(part,'<'+tag+' xmlns="http://schemas.openxmlformats.org/'+namespace+'/2006/main"/>')
    assert asyncio.run(artifact_contract.validate_bytes(kind,buf.getvalue()))
    assert not asyncio.run(artifact_contract.validate_bytes(kind,b'PK fake zip'))


def chat(client):
    response=client.post('/api/chat',json={'model':'test','content':'Can you create a PDF?',
                         'execution_engine':'graph','tool_mode':'auto','context':8192})
    assert response.status_code==200,response.text
    return [json.loads(line) for line in response.text.splitlines()]


def test_missing_pdf_is_not_success(research_client,monkeypatch):
    client,_=research_client
    async def ready():return True
    async def run(code,files):return result(code)
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    out=chat(client)
    assert out[-1]['type']=='done',out
    assert 'could not generate' in ''.join(x['content'] for x in out if x['type']=='delta')
    assert any(x['type']=='workflow' and 'Repairing' in x['step'] for x in out)
    assert not any(x['result']['document_validation']['accepted'] for x in out if x['type']=='tool_result')


def test_repair_generates_verified_pdf_and_persists(research_client,monkeypatch):
    client,_=research_client
    attempts=[]
    async def ready():return True
    async def run(code,files):
        attempts.append(code)
        return result(code,[] if len(attempts)==1 else [artifact('itinerary.pdf',pdf())])
    async def stream(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
        if format_schema:
            yield {'type':'model_result','text':'{"memories":[]}','tool_calls':[],
                   'metrics':{},'done_reason':'stop'}
        else:
            yield {'type':'model_result','text':'Unverified intermediate assertion',
                   'tool_calls':[{'function':{'name':'run_python','arguments':{'code':'create_pdf()'}}}],
                   'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    out=chat(client)
    assert out[-1]['type']=='done',out
    assert len(attempts)==2
    text=''.join(x['content'] for x in out if x['type']=='delta')
    assert 'Created and structurally verified: PDF' in text
    assert 'Unverified intermediate assertion' not in text
    saved=client.get('/api/conversations/'+out[-1]['conversation_id']).json()['messages'][-1]
    assert saved['evidence']['python'][-1]['artifacts'][0]['verified_document']
    assert saved['content']==text


def test_repeated_no_artifact_respects_call_budget(research_client,monkeypatch):
    client,_=research_client
    attempts=[]
    async def ready():return True
    async def run(code,files):
        attempts.append(code)
        return result(code)
    async def stream(ollama,req,messages,*,tools=None,output_tokens=None,format_schema=None,think=None,on_progress=None):
        yield {'type':'model_result','text':'{"memories":[]}' if format_schema else '',
               'tool_calls':[] if format_schema else [{'function':{'name':'run_python','arguments':{'code':'pass'}}}],
               'metrics':{},'done_reason':'stop'}
    monkeypatch.setattr(python_tools,'ready',ready)
    monkeypatch.setattr(python_tools,'run',run)
    monkeypatch.setattr(model_backend,'stream_turn',stream)
    monkeypatch.setattr(research_chat,'MAX_CALLS',2)
    out=chat(client)
    assert out[-1]['type']=='done',out
    assert len(attempts)==2
    assert 'could not generate' in ''.join(x['content'] for x in out if x['type']=='delta')


def test_png_artifact_structural_validation():
    import struct,zlib
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data)&0xffffffff)
    raw=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('>IIBBBBB',1,1,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0\xff\0\0'))+chunk(b'IEND',b'')
    checked=asyncio.run(artifact_contract.inspect_result(result(artifacts=[artifact('chart.png',raw),artifact('bad.png',raw[:-2])]),['png']))
    assert checked['document_validation']=={'accepted':['png'],'rejected':['bad.png']}
    assert len(checked['artifacts'])==1
    assert 'PNG' in artifact_contract.final_text(['png'],{'python':[checked]})
