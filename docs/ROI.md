# ROI model (template, not a result)

No customer data exists for this project, so there is no measured ROI. Fill in with pilot data:

savings/month = (POs/month) x (minutes of manual validation per PO x auto-route rate) x (loaded cost per minute)
              + (defective POs caught/month) x (average cost of a defective PO)

| Input | Where to get it |
|---|---|
| POs per month, minutes per PO | customer interviews, week 0 |
| Auto-route rate and precision | measured on the customer's documents (week 4); synthetic value here is 90% at 100%, which will not transfer |
| Defects caught that humans missed | shadow report, "humans approved, system would reject" after review |
| Cost of a defective PO | finance team |
