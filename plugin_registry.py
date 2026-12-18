"""Versioned, declarative Python tools. Manifests are data; only the offline runner executes code."""
import hashlib
import json
import math
import re
import time

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

BUILTINS = [
    {'id':'files','name':'Files','version':'builtin','description':'Retrieve excerpts from explicitly selected files.','access':'Selected file text'},
    {'id':'web','name':'Web search','version':'builtin','description':'Search public information using private SearXNG. In Auto mode the model may select search when useful; Manual requires explicit selection.','access':'A model-selected or explicitly requested query is sent to search engines'},
    {'id':'python','name':'Python','version':'builtin','description':'Let the model run Python in the offline container.','access':'Selected file copies and generated code'},
    {'id':'github','name':'GitHub','version':'builtin','description':'Read allowlisted GitHub repositories when enabled for this project and message.','access':'Read-only GitHub API; repository excerpts may be retained in conversation evidence'}]


class Manifest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    schema_version: int = Field(default=1,strict=True)
    runtime: str = 'isolated_python'
    id: str = Field(pattern=r'^[a-z][a-z0-9_-]{0,47}$')
    name: str = Field(min_length=1,max_length=100)
    version: str = Field(pattern=r'^\d+\.\d+\.\d+$')
    description: str = Field(min_length=1,max_length=1000)
    parameters: dict
    code: str = Field(min_length=1,max_length=200000)


def schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS tool_plugins (
        id TEXT NOT NULL,version TEXT NOT NULL,manifest TEXT NOT NULL,digest TEXT NOT NULL,
        installed INTEGER NOT NULL,created REAL NOT NULL,PRIMARY KEY(id,version))''')


def validate_schema(parameters):
    if not isinstance(parameters,dict) or set(parameters)-{'type','properties','required','additionalProperties'}:
        raise ValueError('Plugin v1 accepts flat object parameter schemas only')
    if parameters.get('type')!='object' or not isinstance(parameters.get('properties'),dict):
        raise ValueError('Parameters must define an object with properties')
    if parameters.get('additionalProperties',False) is not False:
        raise ValueError('Additional parameters are not supported')
    properties=parameters['properties'];required=parameters.get('required',[])
    if not isinstance(required,list) or any(not isinstance(x,str) or x not in properties for x in required):
        raise ValueError('Invalid required parameters')
    for name, item in properties.items():
        if not re.fullmatch('[a-zA-Z_][a-zA-Z0-9_]{0,63}',name) or not isinstance(item,dict):
            raise ValueError('Invalid parameter name/schema')
        if set(item)-{'type','description','enum'} or item.get('type') not in {'string','number','integer','boolean'}:
            raise ValueError('Only primitive plugin parameters are supported')
        if 'description' in item and (not isinstance(item['description'],str) or len(item['description'])>1000):
            raise ValueError('Invalid parameter description')
        if 'enum' in item:
            if not isinstance(item['enum'],list) or not item['enum']:
                raise ValueError('Invalid parameter enum')
            for value in item['enum']:
                validate_arguments({'type':'object','properties':{name:{'type':item['type']}}},{name:value})


def validate_arguments(parameters, args):
    if not isinstance(args,dict) or set(args)-set(parameters['properties']) or set(parameters.get('required',[]))-set(args):
        raise ValueError('Plugin arguments do not match its schema')
    for name,value in args.items():
        item=parameters['properties'][name];kind=item['type']
        valid = (isinstance(value,str) if kind=='string' else type(value) is bool if kind=='boolean' else
                 type(value) is int if kind=='integer' else (type(value) is int or type(value) is float and math.isfinite(value)))
        if not valid or ('enum' in item and value not in item['enum']):
            raise ValueError('Plugin argument type or value is invalid')


def descriptor(row):
    m=json.loads(row['manifest'])
    return {**m,'key':m['id']+'@'+m['version'],'digest':row['digest'],'installed':bool(row['installed']),
            'access':'Selected file copies and validated arguments; offline Python only'}


def install(c, manifest):
    m=Manifest.model_validate(manifest).model_dump()
    if m['schema_version']!=1 or m['runtime']!='isolated_python' or m['id'] in {x['id'] for x in BUILTINS} or not m['code'].strip() or len(m['code'].encode())>200000:
        raise ValueError('Unsupported plugin identity, runtime or empty code')
    if len(json.dumps(m['parameters'],ensure_ascii=False,allow_nan=False).encode())>32768:
        raise ValueError('Parameter schema exceeds the 32 KiB tool metadata resource policy')
    validate_schema(m['parameters'])
    m['parameters']['additionalProperties']=False
    raw=json.dumps(m,sort_keys=True,ensure_ascii=False,allow_nan=False)
    digest=hashlib.sha256(raw.encode()).hexdigest()
    old=c.execute('SELECT digest FROM tool_plugins WHERE id=? AND version=?',(m['id'],m['version'])).fetchone()
    if old and old['digest']!=digest:
        raise HTTPException(409,'This plugin version already belongs to different code or metadata. Use a new version.')
    c.execute('INSERT INTO tool_plugins VALUES (?,?,?,?,1,?) ON CONFLICT(id,version) DO UPDATE SET installed=1',
              (m['id'],m['version'],raw,digest,time.time()))
    return descriptor(c.execute('SELECT * FROM tool_plugins WHERE id=? AND version=?',(m['id'],m['version'])).fetchone())


def resolve(c, enabled):
    if not isinstance(enabled,list) or any(not isinstance(x,str) for x in enabled) or len(set(enabled))!=len(enabled):
        raise ValueError('Invalid plugin selection')
    result=[];seen=set()
    for key in enabled:
        if key in {x['id'] for x in BUILTINS}:continue
        if '@' not in key:raise ValueError('Unknown plugin')
        identifier,version=key.rsplit('@',1)
        row=c.execute('SELECT * FROM tool_plugins WHERE id=? AND version=? AND installed=1',(identifier,version)).fetchone()
        if row is None:raise ValueError('An enabled plugin is no longer installed')
        if identifier in seen:raise ValueError('Select one version per plugin')
        seen.add(identifier);result.append(descriptor(row))
    return result


def tool_name(plugin):
    return 'plugin_'+plugin['id'].replace('-','_')+'_'+plugin['digest'][:8]


def tools(snapshot):
    return [{'type':'function','function':{'name':tool_name(p),'description':p['description'],
            'parameters':p['parameters']}} for p in snapshot]
