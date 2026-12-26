"""Actual LangGraph integration, without model/connector network access."""
import unittest
try:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command
    from engine_v2.workflow import build
except ImportError:
    build=None


class FakePorts:
    def __init__(self):
        self.approved=False
        self.dispatches=[]
        self.finalized=[]
        self.models=0
    async def prepare(self):
        return {'messages':[{'role':'user','content':'test'}],'evidence':{},'generation':0}
    async def model(self,state):
        self.models+=1
        if state['generation']:
            return {'answer':'done','pending':[]}
        return {'generation':1,'pending':[{'call':'read','operation_id':'1'},{'call':'write','operation_id':'2'}]}
    async def dispatch(self,state,call):
        if call['call']=='write' and not self.approved:
            return {'waiting':{'operation_id':call['operation_id']}}
        self.dispatches.append(call['operation_id'])
        return {'message':{'role':'tool','content':call['call']}}
    async def assess(self,state):
        return {}  # this fixture tests approval/checkpoint behavior, not evidence synthesis
    async def finalize(self,state):
        self.finalized.append(state['answer'])


@unittest.skipIf(build is None,'LangGraph unavailable in SDK-only contract environment')
class TestWorkflow(unittest.IsolatedAsyncioTestCase):
    async def test_optional_run_ref_survives_approval_checkpoint(self):
        from crew_core.contracts import RunRef, Scope
        ref=RunRef(run_id='scope-test',scope=Scope(profile_id='primary',
            project_id='personal',actor_id='fixture',permission_version='fixture-review'))
        class ScopedPorts(FakePorts):
            async def prepare(self):
                return {**await super().prepare(),'run_ref_v1':ref.model_dump(mode='json')}
        ports=ScopedPorts();saver=InMemorySaver()
        config={'configurable':{'thread_id':'scope-test'}}
        graph=build(ports,saver)
        await graph.ainvoke({},config,durability='sync')
        saved=(await graph.aget_state(config)).values
        self.assertEqual(RunRef.model_validate(saved['run_ref_v1']),ref)
        ports.approved=True
        await build(ports,saver).ainvoke(Command(resume=True),config,durability='sync')
        self.assertEqual(ports.dispatches,['1','2'])
        self.assertEqual(RunRef.model_validate((await graph.aget_state(config)).values['run_ref_v1']),ref)

    async def test_interrupt_resume_does_not_replay_checkpointed_tool(self):
        ports=FakePorts()
        saver=InMemorySaver()
        config={'configurable':{'thread_id':'test'}}
        graph=build(ports,saver)
        await graph.ainvoke({},config,durability='sync')
        snap=await graph.aget_state(config)
        self.assertEqual(snap.next,('approval',))
        self.assertEqual(ports.dispatches,['1'])
        self.assertEqual(ports.finalized,[])
        # A forged resume value cannot authorize anything; only the port's
        # durable authorization state matters.
        await graph.ainvoke(Command(resume=True),config,durability='sync')
        self.assertEqual(ports.dispatches,['1'])
        self.assertEqual((await graph.aget_state(config)).next,('approval',))
        ports.approved=True
        await build(ports,saver).ainvoke(Command(resume=True),config,durability='sync')
        self.assertEqual(ports.dispatches,['1','2'])
        self.assertEqual(ports.finalized,['done'])
        self.assertEqual(ports.models,2)


@unittest.skipIf(build is None,'LangGraph unavailable in SDK-only contract environment')
class NativeWorkflowTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_model_decides_next_step_from_tool_receipt(self):
        class Ports(FakePorts):
            async def model(self,state):
                self.models+=1
                if not self.dispatches:
                    return {'generation':1,'pending':[{'call':'read','operation_id':'1'}]}
                if self.dispatches==['1']:
                    assert state['messages'][-1]['content']=='read'
                    return {'generation':2,'pending':[{'call':'write','operation_id':'2'}]}
                return {'answer':'verified','pending':[]}
            def initial_adaptive_plan(self,state):
                raise AssertionError('Retired planner must never run')
            def needs_adaptive_plan(self,state):
                raise AssertionError('Retired planner must never run')
        port=Ports();saver=InMemorySaver();config={'configurable':{'thread_id':'native'}}
        graph=build(port,saver)
        await graph.ainvoke({},config,durability='sync')
        self.assertEqual((await graph.aget_state(config)).next,('approval',))
        self.assertEqual(port.dispatches,['1'])
        port.approved=True
        await build(port,saver).ainvoke(Command(resume=True),config,durability='sync')
        self.assertEqual(port.dispatches,['1','2'])
        self.assertEqual(port.models,3)
        self.assertEqual(port.finalized,['verified'])
