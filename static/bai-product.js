/* Only collapse an exact server-owned receipt suffix. Never hide ordinary
   assistant text or infer an operation outcome from prose. */
(function(root){
  function splitAnswer(text,evidence,complete=true){
    const receipt=evidence?.operation_outcome_receipt, report=evidence?.operation_display?.report;
    if(!complete || !Array.isArray(receipt?.rows) || !receipt.rows.length ||
       typeof report!=='string' || !report.startsWith('**Operation outcomes (backend receipts)**\n') ||
       evidence.operation_display.report_sha256!==receipt.report_sha256 ||
       !text.endsWith('\n\n'+report)) return {answer:text,report:null,label:null};
    const states=receipt.rows.map(row=>row.status);
    const unresolved=states.some(state=>state!=='acknowledged');
    return {answer:text.slice(0,-report.length-2),report,
      label:unresolved?'Operation receipts · review required':'Operation receipts · '+states.length+' recorded'};
  }
  const product={splitAnswer};
  if(typeof module==='object' && module.exports)module.exports=product;
  else root.CrewProduct=product;
})(globalThis);
