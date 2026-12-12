"""Real offline sandbox document and analytics checks (required Docker CI)."""
import asyncio
import base64
import io
import os
import zipfile
from xml.etree import ElementTree

import pytest
from pypdf import PdfReader

import python_runner as runner

pytestmark = [
    pytest.mark.sandbox,
    pytest.mark.skipif(os.getenv('CREW_REQUIRE_SANDBOX') != '1',
                       reason='Real Docker suite runs in required CI'),
]


def execute(code):
    result = asyncio.run(runner.execute({'code': code, 'files': []}))
    assert result['exit_code'] == 0, result['stderr']
    assert not result['timed_out']
    assert not result['truncated']
    return result


def test_offline_document_generation_and_contents():
    result = execute("""from pathlib import Path
from reportlab.pdfgen import canvas
from pypdf import PdfReader
from docx import Document
from openpyxl import Workbook, load_workbook
import xlsxwriter
from pptx import Presentation
from pptx.util import Inches
from PIL import Image

out = Path('/work/output')
out.mkdir()
pdf = canvas.Canvas(str(out / 'itinerary.pdf'))
pdf.drawString(72, 720, 'Colorado itinerary')
pdf.save()
assert 'Colorado itinerary' in PdfReader(out / 'itinerary.pdf').pages[0].extract_text()
doc = Document()
doc.add_heading('Colorado itinerary', 0)
doc.save(out / 'itinerary.docx')
assert Document(out / 'itinerary.docx').paragraphs[0].text == 'Colorado itinerary'
wb = Workbook()
wb.active['A1'] = 'Colorado itinerary'
wb.active['B1'] = 42
wb.save(out / 'itinerary.xlsx')
assert load_workbook(out / 'itinerary.xlsx').active['B1'].value == 42
with xlsxwriter.Workbook(str(out / 'formatted.xlsx')) as other:
    other.add_worksheet().write('A1', 'Colorado itinerary')
assert load_workbook(out / 'formatted.xlsx').active['A1'].value == 'Colorado itinerary'
slides = Presentation()
slide = slides.slides.add_slide(slides.slide_layouts[6])
slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = 'Colorado itinerary'
slides.save(out / 'itinerary.pptx')
assert Presentation(out / 'itinerary.pptx').slides[0].shapes[0].text == 'Colorado itinerary'
Image.new('RGB', (24, 24), 'white').save(out / 'preview.png')
""")
    files = {a['name']: base64.b64decode(a['data'], validate=True)
             for a in result['artifacts']}
    assert set(files) == {'itinerary.pdf', 'itinerary.docx', 'itinerary.xlsx',
                          'formatted.xlsx', 'itinerary.pptx', 'preview.png'}
    assert files['itinerary.pdf'].startswith(b'%PDF-')
    assert 'Colorado itinerary' in PdfReader(io.BytesIO(files['itinerary.pdf'])).pages[0].extract_text()
    for name, part in [
        ('itinerary.docx', 'word/document.xml'),
        ('itinerary.xlsx', 'xl/worksheets/sheet1.xml'),
        ('formatted.xlsx', 'xl/sharedStrings.xml'),
        ('itinerary.pptx', 'ppt/slides/slide1.xml'),
    ]:
        with zipfile.ZipFile(io.BytesIO(files[name])) as archive:
            assert archive.testzip() is None
            assert '[Content_Types].xml' in archive.namelist()
            xml = ElementTree.fromstring(archive.read(part))
            assert 'Colorado itinerary' in ''.join(xml.itertext())
    assert files['preview.png'].startswith(b'\x89PNG\r\n\x1a\n')


def test_offline_statistical_and_visualization_libraries():
    result = execute("""import os
os.environ.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
import numpy as np
from scipy import stats
from sklearn.linear_model import LinearRegression
import statsmodels.api as sm
import seaborn as sns
import plotly.express as px
import matplotlib.pyplot as plt
from pathlib import Path
x = np.array([1.,2.,3.,4.])
y = 2*x + 1
assert abs(stats.linregress(x,y).slope-2)<1e-8
assert abs(LinearRegression().fit(x[:,None],y).coef_[0]-2)<1e-8
assert abs(sm.OLS(y,sm.add_constant(x)).fit().params[1]-2)<1e-8
out = Path('/work/output')
out.mkdir()
sns.lineplot(x=x,y=y)
plt.savefig(out / 'chart.png')
px.line(x=x,y=y).write_json(out / 'chart.json')
print('analytics verified')
""")
    assert result['stdout'].strip() == 'analytics verified'
    assert {a['name'] for a in result['artifacts']} == {'chart.png', 'chart.json'}


def test_native_pdf_four_day_itinerary():
    from native_pdf import code
    payload={'title':'Colorado four-day itinerary','sections':[
        {'heading':f'Day {i}: Colorado stop {i}','paragraphs':[
            'Red Rocks & Evergreen Lake <trail>.',
            'Scenic drive and afternoon exploration. '*25,
        ]} for i in range(1,5)]}
    result=execute(code(payload))
    assert len(result['artifacts'])==1
    raw=base64.b64decode(result['artifacts'][0]['data'],validate=True)
    reader=PdfReader(io.BytesIO(raw),strict=True)
    contents=' '.join(p.extract_text() or '' for p in reader.pages)
    for i in range(1,5):assert f'Day {i}: Colorado stop {i}' in contents
    assert 'Red Rocks & Evergreen Lake <trail>.' in contents
    assert len(reader.pages)>1
