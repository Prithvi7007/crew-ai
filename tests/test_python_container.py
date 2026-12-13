"""Real disposable Docker execution. CI explicitly requires this suite."""
import asyncio
import base64
import os
import subprocess

import pytest

import python_runner as runner

pytestmark = [pytest.mark.sandbox, pytest.mark.skipif(os.getenv('CREW_REQUIRE_SANDBOX') != '1',
              reason='Real Docker suite runs in its required CI job')]


def run(code, files=None):
    return asyncio.run(runner.execute({'code': code, 'files': files or []}))


def test_real_csv_math_plot_and_download():
    out = run('''import pandas as pd
import matplotlib.pyplot as plt
from pathlib import Path
data=pd.read_csv('/work/input/data.csv')
print(int(data.amount.sum()))
assert Path('output').is_dir()
data.plot.bar(); plt.savefig('output/chart.png')
data.to_csv('output/result.csv',index=False)
''', [{'name': 'data.csv', 'data': base64.b64encode(b'amount\n20\n22\n').decode()}])
    assert out['exit_code'] == 0, out
    assert out['stdout'].strip() == '42'
    artifacts = {x['name']: base64.b64decode(x['data']) for x in out['artifacts']}
    assert artifacts['chart.png'].startswith(b'\x89PNG\r\n\x1a\n')
    assert b'22' in artifacts['result.csv']


def test_real_network_root_filesystem_socket_and_environment_isolation():
    out = run('''import os, socket
from pathlib import Path
assert os.getuid()==65532
assert not Path('/var/run/docker.sock').exists()
assert not Path('/etc/crew-ai.env').exists()
assert not any(k in os.environ for k in ('CREW_AI_PASSWORD','GITHUB_TOKEN'))
try:
 Path('/etc/crew-write-test').write_text('no')
 raise AssertionError('root filesystem writable')
except PermissionError: pass
except OSError: pass
try:
 socket.create_connection(('1.1.1.1',443),timeout=1)
 raise AssertionError('network available')
except OSError: pass
print('isolated')
''')
    assert out['exit_code'] == 0 and out['stdout'].strip() == 'isolated', out


def test_real_timeout_cleanup(monkeypatch):
    monkeypatch.setattr(runner, 'TIMEOUT', 2)
    result = run('import time; time.sleep(60)')
    assert result['timed_out'] is True
    assert not subprocess.check_output(['docker', 'ps', '-aq', '--filter', 'name=crew-python-']).strip()


def test_real_cancel_cleanup():
    async def cancel():
        task = asyncio.create_task(runner.execute({'code': 'import time;time.sleep(60)', 'files': []}))
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(cancel())
    assert not subprocess.check_output(['docker', 'ps', '-aq', '--filter', 'name=crew-python-']).strip()


def test_output_truncation_and_symlink_artifact_not_exported():
    out = run('''from pathlib import Path
Path('output').mkdir(exist_ok=True)
Path('output/leak').symlink_to('/etc/passwd')
print('x'*100000)
''')
    assert out['truncated'] and len(out['stdout']) == 65536
    assert out['artifacts'] == []


def test_real_versioned_forecast_plugin_and_saved_artifacts():
    import json
    from pathlib import Path
    from plugin_registry import Manifest, validate_schema, validate_arguments
    root=Path(__file__).resolve().parents[1]
    manifest=Manifest.model_validate_json((root/'examples/forecast-baseline.json').read_text()).model_dump()
    validate_schema(manifest['parameters']);args={'column':'attendance','horizon':3}
    validate_arguments(manifest['parameters'],args)
    out=run(manifest['code'],[
        {'name':'selected.csv','data':base64.b64encode((root/'examples/weekly-synthetic.csv').read_bytes()).decode()},
        {'name':'plugin-arguments.json','data':base64.b64encode(json.dumps(args).encode()).decode()}])
    assert out['exit_code']==0,out
    summary=json.loads(out['stdout']);assert summary['rows']==8 and summary['last']==140
    artifacts={x['name']:base64.b64decode(x['data']) for x in out['artifacts']}
    assert artifacts['forecast.csv'].decode().splitlines()==['step,forecast','1,140.0','2,140.0','3,140.0']
    assert json.loads(artifacts['summary.json'])==summary
