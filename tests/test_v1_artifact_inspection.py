from io import BytesIO
import unittest
from zipfile import ZipFile
from artifact_inspection import inspect_pptx,P,A,R,REL


class SlideInspection(unittest.TestCase):
    def deck(self, target='slides/slide2.xml', body=None):
        f=BytesIO()
        with ZipFile(f,'w') as z:
            z.writestr('ppt/presentation.xml',f'<p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldIdLst><p:sldId id="1" r:id="r2"/><p:sldId id="2" r:id="r1"/></p:sldIdLst></p:presentation>')
            z.writestr('ppt/_rels/presentation.xml.rels',f'<Relationships xmlns="{REL}"><Relationship Id="r1" Type="{R}/slide" Target="slides/slide1.xml"/><Relationship Id="r2" Type="{R}/slide" Target="{target}"/></Relationships>')
            z.writestr('ppt/slides/slide1.xml',f'<p:sld xmlns:p="{P}" xmlns:a="{A}"><a:t>Second slide</a:t></p:sld>')
            z.writestr('ppt/slides/slide2.xml',body or f'<p:sld xmlns:p="{P}" xmlns:a="{A}"><a:t>First slide</a:t></p:sld>')
        return f.getvalue()

    def test_slide_order_comes_from_real_relationships(self):
        result=inspect_pptx(self.deck())
        self.assertEqual(result['slide_count'],2)
        self.assertEqual([x['text'] for x in result['slides']],['First slide','Second slide'])
        self.assertEqual(result['check'],'local_slide_text_only')

    def test_rejects_untrusted_target_and_xml(self):
        for deck in [self.deck(target='../secret.xml'), self.deck(body='<!DOCTYPE s [<!ENTITY x "test">]><s>&x;</s>'), self.deck(body='X'*(2*1024*1024+1)), b'not a zip']:
            with self.subTest(size=len(deck)),self.assertRaises(ValueError):
                inspect_pptx(deck)
