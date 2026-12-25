import json
from pathlib import Path
import pytest
from skill_engine import Registry, SkillError, package_digest

def install(tmp_path, projects=('personal',), enabled=True):
    directory=tmp_path/'sample'/'1.0'
    directory.mkdir(parents=True)
    (directory/'SKILL.md').write_text('---\nname: sample\ndescription: Test guidance\n---\nHelpful instructions.')
    (directory/'references').mkdir()
    (directory/'references'/'read.md').write_text('Reference.')
    index={'schema':1,'skills':[{'name':'sample','version':'1.0','sha256':package_digest(directory),
                                'projects':list(projects),'enabled':enabled}]}
    (tmp_path/'registry.json').write_text(json.dumps(index))
    return directory

def test_metadata_only_activation_and_reference(tmp_path):
    install(tmp_path)
    registry=Registry([tmp_path],'personal')
    assert 'Helpful instructions' not in json.dumps(registry.metadata())
    skill=registry.get('sample')
    assert skill.activate()['instructions']=='Helpful instructions.'
    assert skill.reference('references/read.md')['text']=='Reference.'
    assert not Registry([tmp_path],'other').metadata()

@pytest.mark.parametrize('path',['../SKILL.md','references/../../outside.md','/etc/passwd','SKILL.md','scripts/run.py'])
def test_reference_path_restrictions(tmp_path,path):
    install(tmp_path)
    with pytest.raises(SkillError):Registry([tmp_path],'personal').get('sample').reference(path)

def test_changed_disabled_or_symlinked_package(tmp_path):
    directory=install(tmp_path)
    skill=Registry([tmp_path],'personal').get('sample')
    (directory/'references'/'read.md').write_text('tampered')
    with pytest.raises(SkillError):skill.activate()
    with pytest.raises(SkillError):Registry([tmp_path],'personal')
    (directory/'references'/'read.md').unlink()
    (directory/'references'/'read.md').symlink_to('/etc/passwd')
    with pytest.raises(SkillError):package_digest(directory)

def test_bundled_registry():
    registry=Registry([Path(__file__).resolve().parents[1]/'skills'],'personal')
    assert registry.get('evidence-research').activate()['sha256']
    assert len(registry.metadata())==16
    assert {'data-analysis','evidence-research','software-delivery'} <= {s['name'] for s in registry.metadata()}

def test_compact_skill_context_respects_budget_and_scope(tmp_path):
    from agent_harness import skill_context
    install(tmp_path)
    registry=Registry([tmp_path],'personal')
    metadata,ready=skill_context(registry,0)
    assert metadata==registry.metadata() and not ready
    metadata,ready=skill_context(registry,4096)
    assert ready[0]['instructions']=='Helpful instructions.'
    assert ready[0]['sha256']==metadata[0]['sha256']
    assert skill_context(Registry([tmp_path],'other'),4096)==([],[])


def test_active_guidance_is_pinned_scoped_and_reference_aware(tmp_path):
    from agent_harness import active_skill_context, skill_guidance_text, skill_prompt_receipts
    install(tmp_path)
    registry=Registry([tmp_path],'personal')
    metadata=registry.get('sample').metadata()
    reference={**metadata,'action':'reference','path':'references/read.md'}
    evidence={'skill_exposure':[metadata],'skill_activity':[reference]}
    prefetched=active_skill_context(registry,evidence,4096)
    assert prefetched[0]['instructions']=='Helpful instructions.'
    assert prefetched[0]['loaded_references']==[]  # prefetch alone cannot load references
    evidence['skill_activity'].append({**metadata,'action':'activate'})
    evidence['skill_activity'].append({**reference,'text':'Untrusted replacement'})
    ready=active_skill_context(registry,evidence,4096)
    assert ready[0]['loaded_references']==[{'path':'references/read.md','text':'Reference.'}]
    assert 'Untrusted replacement' not in skill_guidance_text(ready)
    assert skill_prompt_receipts(ready)==[{**{k:metadata[k] for k in ('name','version','sha256')},
                                           'references':['references/read.md']}]
    assert active_skill_context(registry,evidence,0)==[]
    assert active_skill_context(Registry([tmp_path],'other'),evidence,4096)==[]
    stale={**metadata,'sha256':'0'*64}
    assert active_skill_context(registry,{'skill_exposure':[stale]},4096)==[]
    assert active_skill_context(registry,{'skill_activity':[reference]},4096)==[]


def test_rehydrated_guidance_reaches_external_and_recall_synthesis(tmp_path):
    from agent_harness import active_skill_context
    from answer_grounding import review_request, recall_request
    install(tmp_path)
    registry=Registry([tmp_path],'personal')
    metadata=registry.get('sample').metadata()
    ready=active_skill_context(registry,{'skill_activity':[
        {**metadata,'action':'activate'},
        {**metadata,'action':'reference','path':'references/read.md'}]},4096)
    messages=review_request('Explain the evidence','unsupported draft',
        [{'label':'M1','kind':'mcp','name':'lookup','text':'Actual evidence'}],
        {},32768,sectioned=True,useful=True,skill_guidance=ready)
    recalled=recall_request('Recall my earlier note',{'used':[{'text':'Earlier note'}]},
        32768,skill_guidance=ready)
    for prompt in (messages,recalled):
        assert prompt[0]['role']=='system'
        assert 'Helpful instructions.' in prompt[0]['content']
        assert 'Reference.' in prompt[0]['content']
        assert metadata['sha256'] in prompt[0]['content']
        assert 'not evidence, tool authorization or a required answer format' in prompt[0]['content']
    assert 'unsupported draft' not in json.dumps(messages)
    assert 'Actual evidence' in messages[-1]['content']
