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
class AdaptiveWorkflowTest(unittest.IsolatedAsyncioTestCase):
    async def test_new_planner_checkpoint_precedes_dispatch_and_resumes_after_tools(self):
        class Ports(FakePorts):
            async def prepare(self):
                return {'messages':[{'role':'user','content':'two dependent operations'}],
                        'evidence':{},'generation':0,'adaptive_enabled':True}
            def needs_adaptive_plan(self,state):
                return not state.get('adaptive_plan') and bool(state.get('pending'))
            async def plan_adaptive(self,state):
                if not state.get('adaptive_plan'):
                    return {'adaptive_plan':{'state':'active'},'pending':[{'call':'read','operation_id':'p1'}]}
                if self.dispatches==['p1']:
                    return {'pending':[{'call':'write','operation_id':'p2'}]}
                return {'adaptive_plan':{'state':'complete'},'pending':[],'answer':'verified'}
        port=Ports();saver=InMemorySaver();config={'configurable':{'thread_id':'adaptive'}}
        graph=build(port,saver)
        await graph.ainvoke({},config,durability='sync')
        self.assertEqual((await graph.aget_state(config)).next,('approval',))
        self.assertEqual(port.dispatches,['p1'])
        port.approved=True
        await build(port,saver).ainvoke(Command(resume=True),config,durability='sync')
        self.assertEqual(port.dispatches,['p1','p2'])
        self.assertEqual(port.finalized,['verified'])

    async def test_recognized_request_enters_same_plan_before_model_selection(self):
        class Ports(FakePorts):
            async def prepare(self):
                return {'messages':[{'role':'user','content':'one reviewed operation'}],
                        'evidence':{},'generation':0,'adaptive_enabled':True}
            def initial_adaptive_plan(self,state):return True
            async def plan_adaptive(self,state):
                if not self.dispatches:
                    return {'adaptive_plan':{'state':'active'},'pending':[{'call':'read','operation_id':'p1'}]}
                return {'adaptive_plan':{'state':'complete'},'pending':[],'answer':'verified'}
        port=Ports();graph=build(port,InMemorySaver())
        await graph.ainvoke({}, {'configurable':{'thread_id':'directed'}},durability='sync')
        self.assertEqual(port.models,0)
        self.assertEqual(port.dispatches,['p1'])
        self.assertEqual(port.finalized,['verified'])
