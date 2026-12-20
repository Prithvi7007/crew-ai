"""Project-scoped, user-editable memory. Stored content never grants tools or authority."""
import json
import re
import time
from collections import Counter
from fastapi import HTTPException
from memory_grounding import durable_quote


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


MAX_RECALLED = 8
MAX_GLOBAL_PREFERENCES = 2
STOP_WORDS = frozenset("""what is the for this that a an do you our my me of to and or how should we i
please use make get can will could would your it all from with in on by be as at are was were
have has had not no yes also then after before into about need want now test task run current
actual only every each step first next same perform directly using results result""".split())


def terms(text):
    # Word boundaries avoid substring hits (e.g. "pr" inside "production").
    return set(re.findall(r"[\w]+",str(text).casefold().replace("_"," "))) - STOP_WORDS


def inventory(query):
    return bool(re.search(r"^\s*(?:what (?:do you |did you )?remember|(?:list|show)(?: me)? (?:all |my |the )?(?:saved |project )?(?:memories|memory|notes))\b",query,re.I))


def lexical_scores(rows,query):
    q=terms(query)
    if not q:return {}
    # Discount terms appearing in most notes. Shared repository/project words
    # cannot by themselves qualify every related historical instruction.
    tokens={r['id']:terms(r['key']+' '+r['text']) for r in rows}
    hits={i:q & words for i,words in tokens.items()}
    frequencies=Counter(t for words in hits.values() for t in words)
    return {i:sum(1/(1+frequencies[t])**.5 for t in words) for i,words in hits.items()}


def canonical(text):
    return ' '.join(re.findall(r'\w+',text.casefold()))


def recallable(row,c=None):
    # Legacy automatic captures may contain one-off task directives. Keep
    # them visible in memory management (no silent deletion), but do not
    # feed them into future prompts as a lasting preference. Explicitly
    # maintained manual notes remain eligible.
    if row.get('origin')!='automatic':return True
    text=row.get('text','')
    if not durable_quote(text):return False
    if c is not None and row.get('source_message_id') is not None:
        source=c.execute('SELECT * FROM messages WHERE id=?',(row['source_message_id'],)).fetchone()
        if source is not None:
            source=dict(source)
            if 'content' in source:
                # The source is examined locally for scope only. Never copy
                # another raw turn into retrieval or embedding payloads.
                if source.get('role')!='user' or source.get('conversation_id')!=row.get('source_conversation_id'):
                    return False
                return durable_quote(text,source['content'])
    return True


def bounded(rows,budget,limit=MAX_RECALLED):
    selected=[];seen=set()
    for row in rows:
        if not recallable(row):continue
        normalized=canonical(row.get('text',''))
        if normalized and normalized in seen:continue
        if len(context(selected+[row]).encode())<=budget:
            selected.append(row);seen.add(normalized)
        if len(selected)>=limit:break
    return selected


def recall(c,project_id,query,budget):
    pid=scope(c,project_id)
    if budget<2:return []
    rows=[dict(r) for r in c.execute('SELECT * FROM project_memories WHERE project_id=? ORDER BY updated DESC,id DESC',(pid,))]
    rows=[r for r in rows if recallable(r,c)]
    scores=lexical_scores(rows,query)
    ranked=sorted(rows,key=lambda r:(scores.get(r['id'],0),r['origin']=='manual',r['updated'],r['id']),reverse=True)
    if inventory(query):return bounded(ranked,budget)
    best=max(scores.values(),default=0)
    relevant=[r for r in ranked if scores.get(r['id'],0)>0 and scores[r['id']]>=best*.45]
    prefs=[r for r in ranked if r['kind']=='preference' and r not in relevant][:MAX_GLOBAL_PREFERENCES]
    return bounded(relevant[:MAX_RECALLED-len(prefs)]+prefs,budget)


def capture(c,project_id,conversation_id,message_id,candidates,user_text,expected_epoch):
    if epoch(c,project_id)!=expected_epoch:return []
    from memory_grounding import durable_candidates
    saved=[]
    clean=[{'key':x.get('key'),'quote':x.get('quote')} for x in candidates if isinstance(x,dict)]
    for item in durable_candidates({'memories':clean},user_text):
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
