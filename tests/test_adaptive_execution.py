"""The active V2 progress boundary is based on state, not round counts."""
import unittest
from engine_v2.progress import observe


class AdaptiveExecution(unittest.TestCase):
    def setUp(self):
        self.state={'generation':0,'messages':[],'evidence':{
            'sources':[],'python':[],'tool_receipts':[]}}
        self.step()

    def step(self):
        result=observe(self.state)
        self.state['execution_observations']=result['execution_observations']
        return result

    def call(self,args,*,result=None):
        self.state['generation']+=1
        self.state['messages'].append({'role':'assistant','tool_calls':[{
            'id':str(self.state['generation']),'function':{'name':'lookup','arguments':args}}]})
        if result is not None:
            import json
            self.state['messages'].append({'role':'tool','tool_name':'lookup','content':json.dumps(result)})

    def test_repeat_and_repair_feedback(self):
        self.call({'key':'A'},result={'error':'not found'})
        self.assertFalse(self.step()['stop'])
        self.call({'key':'B'},result={'error':'not found'})
        self.assertFalse(self.step()['stop'])
        self.call('{"key":"A"}',result={'status':'duplicate_read_failed'})
        self.assertFalse(self.step()['stop']) # genuinely new diagnostic
        self.call({'key':'A'},result={'status':'duplicate_read_failed'})
        self.assertEqual(self.step()['reason'],'no_new_execution_state')

    def test_approved_write_is_new_work_even_with_identical_arguments(self):
        self.call({'key':'A'})
        self.assertFalse(self.step()['stop'])
        self.call({'key':'A'})
        self.state['evidence']['tool_receipts'].append({'status':'provider_acknowledged'})
        self.assertFalse(self.step()['stop'])

    def test_failed_python_not_mistaken_for_progress(self):
        self.call({'key':'A'})
        self.assertFalse(self.step()['stop'])
        self.call({'key':'A'})
        self.state['evidence']['python'].append({'exit_code':1,'stdout':'failed'})
        self.assertTrue(self.step()['stop'])

    def test_legacy_checkpoint_can_resume(self):
        self.state.pop('execution_observations')
        self.state['generation']=200
        self.assertFalse(self.step()['stop'])

    def test_actual_new_content_not_a_new_label_is_progress(self):
        self.call({'key':'A'})
        self.state['evidence']['sources'].append({'label':'M1','text':'v1','kind':'mcp'})
        self.assertFalse(self.step()['stop'])
        self.call({'key':'A'})
        self.state['evidence']['sources'].append({'label':'M2','text':'v2','kind':'mcp'})
        self.assertFalse(self.step()['stop'])
        self.call({'key':'A'})
        self.state['evidence']['sources'].append({'label':'M3','text':'v2','kind':'mcp'})
        self.assertTrue(self.step()['stop'])
