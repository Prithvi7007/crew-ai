/* The server owns the operation report and its outcome classification.
   Never classify outcomes from model prose or suppress the only answer. */
(function(root){
  function splitAnswer(text,evidence,complete=true){
    const unchanged={answer:text,report:null,label:null,reviewRequired:false};
    const receipt=evidence?.operation_outcome_receipt, display=evidence?.operation_display;
    const report=display?.report;
    if(!complete || typeof text!=='string' || !Array.isArray(receipt?.rows) || !receipt.rows.length ||
       typeof report!=='string' || !report.trim() || typeof display.review_required!=='boolean' ||
       !/^[a-f0-9]{64}$/.test(receipt.report_sha256) || display.report_sha256!==receipt.report_sha256 ||
       !text.endsWith('\n\n'+report)) return unchanged;
    const answer=text.slice(0,-report.length-2);
    if(!answer.trim()) return unchanged;
    return {answer,report,reviewRequired:display.review_required,
      label:display.review_required?'Operation receipts · review required':'Operation receipts · '+receipt.rows.length+' recorded'};
  }
  const product={splitAnswer};
  if(typeof module==='object' && module.exports)module.exports=product;
  else root.CrewProduct=product;
})(globalThis);
