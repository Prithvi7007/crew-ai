import sqlite3
import pytest
import agent_ledger as l

def db(path):
    c=sqlite3.connect(path);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
    c.executescript("CREATE TABLE IF NOT EXISTS analysis_runs(id TEXT PRIMARY KEY); INSERT OR IGNORE INTO analysis_runs VALUES('r'); CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY); CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY);")
    l.schema(c);c.commit();return c

def test_completed_tool_result_survives_reopen_and_is_not_reexecuted(tmp_path):
    path=tmp_path/'receipts.db';c=db(path)
    with c:assert l.claim(c,'r','1:0',{'code':'print(42)'}) is None
    with c:l.complete(c,'r','1:0',{'stdout':'42','artifacts':[]})
    c.close();c=db(path)
    with c:assert l.claim(c,'r','1:0',{'code':'print(42)'})=={'stdout':'42','artifacts':[]}
    assert not l.unknown(c,'r')
    with pytest.raises(l.UnknownToolOutcome):l.claim(c,'r','1:0',{'code':'different'})
    c.close()

def test_missing_acknowledgement_blocks_resume_even_after_process_restart(tmp_path):
    path=tmp_path/'unknown.db';c=db(path)
    with c:l.claim(c,'r','1:0',{'code':'print(42)'})
    c.close();c=db(path)
    assert l.unknown(c,'r')
    with pytest.raises(l.UnknownToolOutcome):l.claim(c,'r','1:0',{'code':'print(42)'})
    with c:c.execute("DELETE FROM analysis_runs WHERE id='r'")
    assert c.execute('SELECT count(*) FROM tool_operations').fetchone()[0]==0
    c.close()
