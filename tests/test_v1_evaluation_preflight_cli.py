"""Exercise the actual harness entrypoint without any network/model calls."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import evaluate_v1
from scripts.v1_evaluation_checks import EMBED_ENV,EMBED_HEALTH,EMBED_ENDPOINT


class FailedProbe:
    def __init__(self):
        self.urls=[]

    def __enter__(self):return self
    def __exit__(self,*_):return False
    def get(self,url):
        self.urls.append(url)
        class WrongHealth:
            content=b'{}'
            def raise_for_status(self):pass
            def json(self):return {**EMBED_HEALTH,'device':'gpu'}
        return WrongHealth()
    def post(self,*_args,**_kwargs):
        raise AssertionError('Unexpected probe after invalid health')


class HarnessCLIPreflightTests(unittest.TestCase):
    def test_actual_full_harness_fails_closed_before_app_import(self):
        for suite in ('baseline-pair','indexed-knowledge'):
            with self.subTest(suite=suite),tempfile.TemporaryDirectory() as root:
                path=Path(root)/'receipt.json';probe=FailedProbe();configuration={}
                def client(**kwargs):
                    configuration.update(kwargs)
                    configuration['env']={key:os.environ.get(key) for key in EMBED_ENV}
                    configuration['host_secret_survived']='HOST_ONLY_TEST_SECRET' in os.environ
                    return probe
                argv=['evaluate_v1.py','--revision','a'*40,'--mode','smart','--layer','full',
                    '--suite',suite,'--lock-path',str(Path(root)/'no-real-lock'),'--output',str(path)]
                # Deliberately no app in the harness source root: an attempt to
                # import or run it after failed preflight cannot silently pass.
                with patch.dict(os.environ,{'HOST_ONLY_TEST_SECRET':'secret'}), \
                     patch.object(sys,'argv',argv), patch.object(sys,'path',list(sys.path)), \
                     patch('httpx.Client',side_effect=client):
                    self.assertEqual(evaluate_v1.main(),1)
                self.assertEqual(configuration,{'timeout':10,'trust_env':False,'follow_redirects':False,
                    'env':EMBED_ENV,'host_secret_survived':False})
                self.assertEqual(probe.urls,[EMBED_ENDPOINT+'/health'])
                receipt=json.loads(path.read_text())
                self.assertFalse(receipt['passed'])
                self.assertFalse(receipt['embedding_preflight']['verified'])
                self.assertTrue(all(row['reason']=='embedding_preflight' and row['state']=='not_started'
                                    for row in receipt['cases']))
                self.assertEqual(path.stat().st_mode & 0o777,0o600)


if __name__=='__main__':unittest.main()
