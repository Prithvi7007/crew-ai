"""Legacy provider fixtures exercise one answer call; memory-specific tests opt into extraction."""
import pytest

@pytest.fixture(autouse=True)
def fixture_memory_mode(monkeypatch):
    monkeypatch.setenv('CREW_MEMORY_DEFAULT_MODE','explicit')
