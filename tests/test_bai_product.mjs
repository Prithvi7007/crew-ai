import test from 'node:test';
import assert from 'node:assert/strict';
import product from '../static/bai-product.js';

const report='**Operation outcomes (backend receipts)**\n- provider: acknowledged.';
const text='Your presentation is available.\n\n'+report;
const receipt={rows:[{status:'acknowledged'}],report_sha256:'test-digest'};
const evidence={operation_outcome_receipt:receipt,operation_display:{report,report_sha256:receipt.report_sha256}};
test('moves only the exact backend receipt suffix into a disclosure',()=>{
  assert.deepEqual(product.splitAnswer(text,evidence),{answer:'Your presentation is available.',report,label:'Operation receipts · 1 recorded'});
  for(const [answer,proof,complete] of [[text,{},true],[text+'\nMore',evidence,true],[text,evidence,false],[text,{...evidence,operation_display:{report,report_sha256:'mismatch'}},true]]){
    assert.equal(product.splitAnswer(answer,proof,complete).answer,answer);
  }
});
test('unresolved operation is signaled on the disclosure, never passed off as success',()=>{
  const unresolved={...evidence,operation_outcome_receipt:{...receipt,rows:[{status:'unknown'}]}};
  assert.equal(product.splitAnswer(text,unresolved).label,'Operation receipts · review required');
});
