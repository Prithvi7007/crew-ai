"""Bounded local PPTX text inspection; never execute macros, links or XML entities."""
from io import BytesIO
import re
from zipfile import ZipFile, BadZipFile
from xml.etree import ElementTree as ET

P='http://schemas.openxmlformats.org/presentationml/2006/main'
A='http://schemas.openxmlformats.org/drawingml/2006/main'
R='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL='http://schemas.openxmlformats.org/package/2006/relationships'
SLIDE=re.compile(r'(?:/ppt/|)?slides/slide[1-9][0-9]*\.xml\Z')
MAX_XML=2*1024*1024
MAX_TOTAL=16*1024*1024

def inspect_pptx(data):
    budget=MAX_TOTAL
    try:
        with ZipFile(BytesIO(data)) as z:
            entries=z.infolist()
            if len(entries)>5000 or len({i.filename for i in entries})!=len(entries):
                raise ValueError('Invalid presentation archive.')
            def xml(name):
                nonlocal budget
                i=z.getinfo(name)
                if i.file_size>MAX_XML or i.file_size>budget:
                    raise ValueError('Presentation inspection exceeds the XML limit.')
                budget-=i.file_size
                with z.open(i) as f: raw=f.read(MAX_XML+1)
                # Accept UTF-8 only; reject declarations before parsing.
                decoded=raw.decode('utf-8-sig')
                if '\x00' in decoded or re.search(r'<!\s*(?:DOCTYPE|ENTITY)',decoded,re.I):
                    raise ValueError('Unsafe presentation XML.')
                return ET.fromstring(decoded)
            presentation=xml('ppt/presentation.xml')
            relationships=xml('ppt/_rels/presentation.xml.rels')
            ids=[el.get('{'+R+'}id') for el in presentation.findall(f'./{{{P}}}sldIdLst/{{{P}}}sldId')]
            if not 1<=len(ids)<=200 or len(set(ids))!=len(ids) or None in ids:
                raise ValueError('Invalid slide list.')
            targets={}
            for rel in relationships.findall(f'{{{REL}}}Relationship'):
                if not rel.get('Type','').endswith('/slide'):continue
                target=rel.get('Target','')
                if rel.get('TargetMode')=='External' or not SLIDE.fullmatch(target) or rel.get('Id') in targets:
                    raise ValueError('Invalid slide relationship.')
                targets[rel.get('Id')]=target.lstrip('/') if target.startswith('/') else 'ppt/'+target
            result=[]
            for index,rid in enumerate(ids,1):
                slide=xml(targets[rid])
                if slide.tag!=f'{{{P}}}sld':raise ValueError('Invalid slide XML.')
                snippets=[(el.text or '').strip() for el in slide.iter(f'{{{A}}}t')]
                text='\n'.join(t for t in snippets if t)
                result.append({'number':index,'text':text[:1200],'text_truncated':len(text)>1200,'has_text':bool(text)})
            return {'slide_count':len(result),'slides':result,'check':'local_slide_text_only'}
    except (KeyError, UnicodeError, ET.ParseError, BadZipFile, OSError, RuntimeError) as error:
        raise ValueError('Unable to inspect this presentation safely.') from error
