"""Project-scoped, user-editable memory. Stored content never grants tools or authority."""
import json
import re
import time
from fastapi import HTTPException


def schema(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS memory_versions (
            project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS project_memories (
            id INTEGER PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            key TEXT NOT NULL,text TEXT NOT NULL,origin TEXT NOT NULL,kind TEXT NOT NULL DEFAULT 'fact',version INTEGER NOT NULL DEFAULT 1,
            source_conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
            source_message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
            created REAL NOT NULL,updated REAL NOT NULL,UNIQUE(project_id,key));
        CREATE INDEX IF NOT EXISTS memories_scope ON project_memories(project_id,id);
        CREATE TABLE IF NOT EXISTS project_memory_vectors (
            memory_id INTEGER NOT NULL REFERENCES project_memories(id) ON DELETE CASCADE,
            model TEXT NOT NULL,version INTEGER NOT NULL,dimensions INTEGER NOT NULL,vector BLOB NOT NULL,
            PRIMARY KEY(memory_id,model));
        CREATE TRIGGER IF NOT EXISTS memory_vector_edit AFTER UPDATE OF text,version ON project_memories
        BEGIN DELETE FROM project_memory_vectors WHERE memory_id=OLD.id; END;
        CREATE TRIGGER IF NOT EXISTS memory_vector_delete AFTER DELETE ON project_memories
        BEGIN DELETE FROM project_memory_vectors WHERE memory_id=OLD.id; END;

        CREATE TABLE IF NOT EXISTS conversation_summaries (
            conversation_id TEXT PRIMARY KEY REFERENCES conversations(id) ON DELETE CASCADE,
            through_message_id INTEGER NOT NULL,from_message_id INTEGER NOT NULL,summary TEXT NOT NULL,model TEXT NOT NULL,updated REAL NOT NULL,metadata_json TEXT NOT NULL DEFAULT '{}');
        CREATE TRIGGER IF NOT EXISTS memory_insert_epoch AFTER INSERT ON project_memories
        BEGIN UPDATE memory_versions SET revision=revision+1 WHERE project_id=NEW.project_id; END;
        CREATE TRIGGER IF NOT EXISTS memory_update_epoch AFTER UPDATE ON project_memories
        BEGIN UPDATE memory_versions SET revision=revision+1 WHERE project_id=NEW.project_id; END;
        CREATE TRIGGER IF NOT EXISTS memory_delete_epoch AFTER DELETE ON project_memories
        BEGIN UPDATE memory_versions SET revision=revision+1 WHERE project_id=OLD.project_id; END;
    ''')


def scope(c,project_id):
    project_id=project_id or 'personal'
    if not c.execute('SELECT 1 FROM projects WHERE id=?',(project_id,)).fetchone():
        raise HTTPException(404,'Project not found')
    return project_id


def epoch(c,project_id):
    pid=scope(c,project_id)
    row=c.execute('SELECT revision FROM memory_versions WHERE project_id=?',(pid,)).fetchone()
    return row[0] if row else 0


def validate(key,text):
    if not isinstance(key,str) or not isinstance(text,str):raise ValueError('Memory key and text must be strings')
    key=key.strip().casefold();text=text.strip()
    if not key or len(key)>120 or not text or len(text)>4000:raise ValueError('Use a nonempty key (up to120 characters) and text (up to4000 characters)')
    return key,text


def save(c,project_id,key,text,*,origin='manual',conversation_id=None,message_id=None,kind='fact'):
    if not isinstance(kind,str) or kind not in {'fact','preference','decision','constraint'}:raise ValueError('Invalid memory kind')
    pid=scope(c,project_id);key,text=validate(key,text);now=time.time()
    c.execute('INSERT OR IGNORE INTO memory_versions(project_id) VALUES (?)',(pid,))
    if c.execute('SELECT 1 FROM project_memories WHERE project_id=? AND key=?',(pid,key)).fetchone():
        raise HTTPException(409,'This memory key already exists. Edit its current version instead.')
    mid=c.execute('''INSERT INTO project_memories
        (project_id,key,text,origin,kind,source_conversation_id,source_message_id,created,updated)
        VALUES (?,?,?,?,?,?,?,?,?)''',(pid,key,text,origin,kind,conversation_id,message_id,now,now)).lastrowid
    return get(c,pid,mid)


def get(c,project_id,identifier):
    pid=scope(c,project_id)
    row=c.execute('SELECT * FROM project_memories WHERE project_id=? AND id=?',(pid,identifier)).fetchone()
    if row is None:raise HTTPException(404,'Memory not found in this project')
    return dict(row)


def listing(c,project_id,*,query='',after=0,limit=50):
    pid=scope(c,project_id);limit=max(1,min(limit,100))
    rows=c.execute('''SELECT * FROM project_memories WHERE project_id=? AND id>?
        AND (instr(lower(key),lower(?))>0 OR instr(lower(text),lower(?))>0)
        ORDER BY id LIMIT ?''',(pid,after,query,query,limit+1)).fetchall()
    return {'items':[dict(r) for r in rows[:limit]],'next':rows[limit-1]['id'] if len(rows)>limit else None,'revision':epoch(c,pid)}


def edit(c,project_id,identifier,version,text,kind=None):
    item=get(c,project_id,identifier);_,text=validate(item['key'],text)
    kind=kind or item['kind']
    if not isinstance(kind,str) or kind not in {'fact','preference','decision','constraint'}:raise ValueError('Invalid memory kind')
    changed=c.execute('''UPDATE project_memories SET text=?,kind=?,origin='manual',source_conversation_id=NULL,
        source_message_id=NULL,version=version+1,updated=? WHERE project_id=? AND id=? AND version=?''',
        (text,kind,time.time(),item['project_id'],identifier,version)).rowcount
    if not changed:raise HTTPException(409,'Memory changed. Refresh before saving your correction.')
    return get(c,project_id,identifier)


def remove(c,project_id,identifier,version):
    get(c,project_id,identifier)
    if not c.execute('DELETE FROM project_memories WHERE project_id=? AND id=? AND version=?',
                     (project_id or 'personal',identifier,version)).rowcount:
        raise HTTPException(409,'Memory changed. Refresh before forgetting it.')


def clear(c,project_id):
    pid=scope(c,project_id)
    c.execute('INSERT OR IGNORE INTO memory_versions(project_id) VALUES (?)',(pid,))
    if not c.execute('DELETE FROM project_memories WHERE project_id=?',(pid,)).rowcount:
        # Clearing an empty collection must invalidate pending automatic captures too.
        c.execute('UPDATE memory_versions SET revision=revision+1 WHERE project_id=?',(pid,))


def context(items):
    return json.dumps([{'id':x['id'],'key':x['key'],'text':x['text']} for x in items],ensure_ascii=False,separators=(',',':'))


def recall(c,project_id,query,budget):
    pid=scope(c,project_id)
    if budget<2:return []
    stop={'what','is','the','for','this','that','a','an','do','you','our','my','me','of','to','and','or','how','should','we','i'}
    terms=[t for t in dict.fromkeys(re.findall(r'\w+',query.casefold())) if t not in stop]
    inventory=bool(re.search(r'\b(remember|memories|memory)\b',query,re.I))
    # json_each keeps SQL expression depth constant even for every word of a valid20K-character message.
    rows=c.execute("""WITH ranked AS (
        SELECT *, (SELECT count(*) FROM json_each(?) AS term
                   WHERE instr(lower(project_memories.key||' '||project_memories.text),term.value)>0) AS relevance
        FROM project_memories WHERE project_id=?)
        SELECT * FROM ranked WHERE relevance>0 OR kind='preference' OR ?
        ORDER BY relevance DESC,(kind='preference') DESC,updated DESC,id DESC""",(json.dumps(terms),pid,inventory))
    chosen=[]
    for row in rows:
        item=dict(row)
        if len(context(chosen+[item]).encode())<=budget:chosen.append(item)
    return chosen


def capture(c,project_id,conversation_id,message_id,candidates,user_text,expected_epoch):
    if epoch(c,project_id)!=expected_epoch:return []
    from memory_grounding import ground_candidates
    saved=[]
    clean=[{'key':x.get('key'),'quote':x.get('quote')} for x in candidates if isinstance(x,dict)]
    for item in ground_candidates({'memories':clean},user_text):
        original=next((x for x in candidates if isinstance(x,dict) and isinstance(x.get('key'),str) and x['key'].strip().casefold()==item['key'] and x.get('quote')==item['quote']),{})
        kind=original.get('kind','fact')
        if not isinstance(kind,str) or kind not in {'fact','preference','decision','constraint'}:kind='fact'
        try:key,text=validate(item['key'],item['quote'])
        except ValueError:continue
        old=c.execute('SELECT * FROM project_memories WHERE project_id=? AND key=?',(project_id or 'personal',key)).fetchone()
        if old:
            # A direct user correction outranks future automatic extraction.
            if old['origin']=='manual' or old['text']==text:continue
            c.execute('''UPDATE project_memories SET text=?,kind=?,source_conversation_id=?,source_message_id=?,
                version=version+1,updated=? WHERE id=?''',(text,kind,conversation_id,message_id,time.time(),old['id']))
            saved.append(get(c,project_id,old['id']))
        else:saved.append(save(c,project_id,key,text,origin='automatic',conversation_id=conversation_id,message_id=message_id,kind=kind))
    return saved
