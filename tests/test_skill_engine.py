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
    assert len(registry.metadata())==3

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
