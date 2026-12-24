# Methods and interpretation
- Profiling: check missingness by group, duplicates at the true grain, unexpected category values, incompatible units, and join multiplicity. Preserve the distinction between absence, zeros and nulls.
- Aggregation: confirm filters, date windows, currency/units and denominators. Ratios of sums and means of ratios answer different questions. Reconcile subtotal totals; do not double count.
- Modeling: define an outcome and baseline; use appropriate splits (chronological for forecasts, grouped for dependent observations), investigate leakage and residual structure, and report performance on held-out data. Distinguish model fit from causal evidence.
- Communication: show the actual numeric result with its unit and comparison basis. Label estimates and scenarios, avoid false precision, and explain the most important drivers and uncertainty. Do not claim validation was performed without a receipt.
