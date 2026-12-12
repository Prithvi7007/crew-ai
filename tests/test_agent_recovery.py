import json,os
from pathlib import Path
import sqlite3
import subprocess
import sys
import pytest

PROBE=Path(__file__).with_name('agent_process_probe.py')

def run(path,phase):return subprocess.run([sys.executable,str(PROBE),str(path),phase],capture_output=True,text=True,timeout=30,env={**os.environ,'CREW_MEMORY_DEFAULT_MODE':'explicit','LANGSMITH_TRACING':'false'})

@pytest.mark.parametrize('phase,code',[('checkpoint',0),('receipt',43),('commit',44)])
def test_real_process_restart_reuses_tools_and_never_duplicates_committed_turn(tmp_path,phase,code):
    path=tmp_path/'chat.db';first=run(path,phase);assert first.returncode==code,first.stderr
    second=run(path,'resume');assert second.returncode==0,second.stderr
    with sqlite3.connect(path) as c:
        assert c.execute('SELECT count(*) FROM messages').fetchone()[0]==2
        assert c.execute('SELECT count(*) FROM run_commits').fetchone()[0]==1
        assert c.execute("SELECT state FROM analysis_runs WHERE id='run'").fetchone()[0]=='completed'
    trace=path.with_suffix('.trace').read_text().splitlines()
    assert trace.count('python')==1 and trace.count('model')==2

def test_unknown_tool_outcome_is_not_replayed_after_a_real_process_crash(tmp_path):
    path=tmp_path/'chat.db';first=run(path,'unknown');assert first.returncode==42,first.stderr
    second=run(path,'resume');assert second.returncode!=0 and 'UnknownToolOutcome' in second.stderr
    assert path.with_suffix('.trace').read_text().splitlines().count('python')==1
    with sqlite3.connect(path) as c:
        assert c.execute('SELECT count(*) FROM messages').fetchone()[0]==0
        assert c.execute("SELECT state FROM tool_operations").fetchone()[0]=='started'
