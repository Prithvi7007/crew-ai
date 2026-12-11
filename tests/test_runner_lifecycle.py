import asyncio

import pytest

import python_runner as runner


def test_timed_out_daemon_cli_is_killed_and_reaped(monkeypatch):
    class Process:
        returncode = None
        killed = False
        waited = False
        async def communicate(self): await asyncio.Event().wait()
        def kill(self): self.killed = True; self.returncode = -9
        async def wait(self): self.waited = True
    process = Process()
    async def spawn(*args, **kwargs): return process
    monkeypatch.setattr(runner.asyncio, 'create_subprocess_exec', spawn)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(runner.command(['docker', 'image', 'inspect', 'fixture'], .01))
    assert process.killed and process.waited


def test_failed_removal_quarantines_next_run(monkeypatch):
    monkeypatch.setattr(runner, 'cleanup_failed', False)
    async def command(*args, **kwargs): return 1, None, b'daemon unavailable'
    monkeypatch.setattr(runner, 'command', command)
    with pytest.raises(ValueError, match='removal failed'):
        asyncio.run(runner.remove('crew-python-test'))
    assert runner.cleanup_failed
    with pytest.raises(ValueError, match='quarantined'):
        asyncio.run(runner.execute({'code': 'print(1)', 'files': []}))


def test_startup_reconciles_owned_orphans_before_ready(monkeypatch):
    monkeypatch.setattr(runner, 'cleanup_failed', True)
    calls = []
    async def command(args, timeout, capture=False):
        calls.append(args)
        return (0, b'abcdef123456\n', b'') if 'ps' in args else (0, None, b'')
    monkeypatch.setattr(runner, 'command', command)
    asyncio.run(runner.reconcile())
    assert calls[0][-1] == 'label=crew.ai.sandbox=true'
    assert calls[1] == ['docker', 'rm', '-f', 'abcdef123456']
    assert not runner.cleanup_failed


def test_missing_auto_removed_container_is_safe_but_other_failures_are_not(monkeypatch):
    monkeypatch.setattr(runner, 'cleanup_failed', False)
    async def command(*args, **kwargs): return 1, None, b'Error response from daemon: No such container: crew-python-test'
    monkeypatch.setattr(runner, 'command', command)
    asyncio.run(runner.remove('crew-python-test'))
    assert not runner.cleanup_failed


def test_cancel_during_create_waits_for_ownership_then_removes_without_start(monkeypatch):
    monkeypatch.setattr(runner, 'cleanup_failed', False)
    order = []
    async def scenario():
        entered, finish = asyncio.Event(), asyncio.Event()
        async def command(args, timeout, capture=False):
            if args[1] == 'create':
                order.append('create-entered'); entered.set()
                await finish.wait()
                order.append('created')
            elif args[1] == 'rm':
                order.append('removed')
            else:
                raise AssertionError('Unexpected daemon operation')
            return 0, None, b''
        async def forbidden(*args, **kwargs):
            raise AssertionError('Cancelled request must not start generated code')
        monkeypatch.setattr(runner, 'command', command)
        monkeypatch.setattr(runner.asyncio, 'create_subprocess_exec', forbidden)
        task = asyncio.create_task(runner.execute({'code': 'print(1)', 'files': []}))
        await entered.wait(); task.cancel(); await asyncio.sleep(0)
        assert not task.done() and order == ['create-entered']
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert order == ['create-entered', 'created', 'removed']
