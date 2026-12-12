import model_policy


def test_active_model_filters_without_removing_files(monkeypatch):
    models=[{'name':'qwen4:latest'},{'name':'qwen3.5:9b'}]
    monkeypatch.delenv('CREW_ACTIVE_MODEL',raising=False)
    assert model_policy.visible(models)==models
    monkeypatch.setenv('CREW_ACTIVE_MODEL','qwen4:latest')
    assert model_policy.visible(models)==[models[0]]
    assert len(models)==2
    monkeypatch.setenv('CREW_ACTIVE_MODEL','missing')
    assert model_policy.visible(models)==[]


def test_keep_alive_shared_integer_override(monkeypatch):
    monkeypatch.delenv('CREW_MODEL_KEEP_ALIVE',raising=False)
    assert model_policy.keep_alive('5m')=='5m'
    assert model_policy.keep_alive('15m')=='15m'
    monkeypatch.setenv('CREW_MODEL_KEEP_ALIVE','-1')
    assert model_policy.keep_alive('5m')==-1
    assert model_policy.keep_alive('15m')==-1
    monkeypatch.setenv('CREW_MODEL_KEEP_ALIVE','0')
    assert model_policy.keep_alive('15m')==0
