"""Trusted PDF layout template; the model supplies bounded text, not executable code."""
import json
import re

TOOL={'type':'function','function':{'name':'render_pdf','description':'Create a polished downloadable PDF from the complete requested content. Supply title and sections of plain text. Use this instead of writing ReportLab code for ordinary itineraries, reports and guides. Include all substantive content; headings and page breaks are handled automatically.',
    'parameters':{'type':'object','properties':{'title':{'type':'string'},'sections':{'type':'array','items':{'type':'object','properties':{'heading':{'type':'string'},'paragraphs':{'type':'array','items':{'type':'string'}}},'required':['heading','paragraphs'],'additionalProperties':False}}},'required':['title','sections'],'additionalProperties':False}}}

def enabled(req,plan):
    return bool(getattr(req,'python',False) and 'python' in plan['enabled'] and
                plan.get('routing',{}).get('expected_artifacts')==['pdf'])

def document(args):
    def clean(value,limit):
        if not isinstance(value,str) or not value.strip() or len(value)>limit:
            raise ValueError('PDF text is empty or exceeds the section size limit')
        if any(ord(c)<32 and c not in '\n\t\r' for c in value):
            raise ValueError('PDF text contains unsupported control characters')
        return value.strip()
    if not isinstance(args,dict) or set(args)!={'title','sections'}:
        raise ValueError('PDF requires title and sections')
    title=clean(args['title'],200)
    sections=args['sections']
    if not isinstance(sections,list) or not 1<=len(sections)<=40:
        raise ValueError('PDF requires between 1 and 40 sections')
    output=[]
    for section in sections:
        if not isinstance(section,dict) or set(section)!={'heading','paragraphs'}:
            raise ValueError('PDF sections require heading and paragraphs')
        paragraphs=section['paragraphs']
        if not isinstance(paragraphs,list) or not 1<=len(paragraphs)<=30:
            raise ValueError('PDF sections require 1 to 30 paragraphs')
        output.append({'heading':clean(section['heading'],180),
                       'paragraphs':[clean(p,3000) for p in paragraphs]})
    payload={'title':title,'sections':output}
    if len(json.dumps(payload,ensure_ascii=False).encode())>40000:
        raise ValueError('PDF content exceeds 40,000 UTF-8 bytes')
    return payload

def code(args):
    data=document(args)
    filename=re.sub(r'[^a-z0-9]+','-',data['title'].lower()).strip('-')[:70] or 'document'
    # repr of a JSON string is a Python string literal, not model-authored code.
    return 'import json\nDATA = json.loads('+repr(json.dumps(data,ensure_ascii=True))+')\nFILENAME = '+repr(filename+'.pdf')+'\n'+TEMPLATE

TEMPLATE=r'''
from pathlib import Path
from xml.sax.saxutils import escape
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.enums import TA_LEFT

out=Path('/work/output')
out.mkdir(exist_ok=True)
navy=HexColor('#18334A')
teal=HexColor('#166D73')
gray=HexColor('#36485A')
light=HexColor('#DCE7EA')
title=ParagraphStyle('DocumentTitle',fontName='Helvetica-Bold',fontSize=27,leading=32,textColor=navy,spaceAfter=18,splitLongWords=1)
heading=ParagraphStyle('SectionHeading',fontName='Helvetica-Bold',fontSize=15,leading=20,textColor=teal,spaceBefore=13,spaceAfter=7,keepWithNext=True,splitLongWords=1)
body=ParagraphStyle('Body',fontName='Helvetica',fontSize=11,leading=16,textColor=gray,spaceAfter=7,splitLongWords=1,allowWidows=1,allowOrphans=1)

def text(value):
    return escape(value.replace('\r\n','\n').replace('\r','\n')).replace('\n','<br/>')

def decorate(canvas,doc):
    w,h=letter
    canvas.saveState()
    canvas.setFillColor(teal)
    canvas.rect(0,h-9,w,9,stroke=0,fill=1)
    canvas.setStrokeColor(light)
    canvas.line(48,42,w-48,42)
    canvas.setFillColor(gray)
    canvas.setFont('Helvetica',9)
    canvas.drawString(48,27,'CREW AI  |  Generated document')
    canvas.drawRightString(w-48,27,'Page '+str(doc.page))
    canvas.restoreState()

doc=SimpleDocTemplate(str(out/FILENAME),pagesize=letter,leftMargin=48,rightMargin=48,topMargin=49,bottomMargin=58,title=DATA['title'],author='CREW AI')
story=[Paragraph(text(DATA['title']),title),Spacer(1,5)]
for section in DATA['sections']:
    story.append(Paragraph(text(section['heading']),heading))
    for para in section['paragraphs']:
        story.append(Paragraph(text(para),body))
doc.build(story,onFirstPage=decorate,onLaterPages=decorate)
print('PDF rendered using the built-in document template.')
'''
