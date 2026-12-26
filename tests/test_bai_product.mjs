import test from 'node:test';
import assert from 'node:assert/strict';
import product from '../static/bai-product.js';
const report='**Operation outcomes (backend receipts)**\n- provider: acknowledged.';
const text='Your presentation is available.\n\n'+report;
const receipt={rows:[{status:'acknowledged'}],report_sha256:'a'.repeat(64)};
const evidence={operation_outcome_receipt:receipt,operation_display:{report,report_sha256:receipt.report_sha256,review_required:false}};
test('moves only the exact server-owned receipt suffix into a disclosure',()=>{
  assert.deepEqual(product.splitAnswer(text,evidence),{answer:'Your presentation is available.',report,label:'Operation receipts · 1 recorded',reviewRequired:false});
  for(const [answer,proof,complete] of [[text,{},true],[text+'\nMore',evidence,true],[text,evidence,false],[text,{...evidence,operation_display:{report,report_sha256:'mismatch'}},true],['\n\n'+report,evidence,true],[text,{...evidence,operation_display:{...evidence.operation_display,review_required:undefined}},true]]){
    assert.equal(product.splitAnswer(answer,proof,complete).answer,answer);
  }
});
test('uses server outcome classification rather than guessing job success from acknowledgement',()=>{
  const unresolved={...evidence,operation_display:{...evidence.operation_display,review_required:true}};
  const result=product.splitAnswer(text,unresolved);
  assert.equal(result.label,'Operation receipts · review required');
  assert.equal(result.reviewRequired,true);
});
