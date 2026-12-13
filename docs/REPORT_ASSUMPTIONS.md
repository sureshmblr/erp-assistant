# Fixed reports: guessed fields and assumptions

The reports were built from the admin's prompt documents and Excel formats, without access to the
live ERPNext site. Everything below should be checked once against real data.

## Custom field names to confirm (`config/field_map.json`)

If a field doesn't exist, the report still runs, leaves that column blank and lists the field in
its reply and *Notes* sheet. Correct the name in `config/field_map.json` and restart the app.

| Doctype | Meaning | Guessed field |
|---|---|---|
| Item | Part number | `custom_part_number` (falls back to item code) |
| Quotation | Probability | `custom_probability` |
| Quotation | Country | `custom_country` |
| Quotation | Expected closing date | `custom_expected_closing_date` |
| Quotation | Project | `custom_project` |
| Quotation Item | Margin % | `custom_margin_percent` |
| Quotation Item | Shipping % | `custom_shipping_percent` |
| Quotation Item | Customs duty % | `custom_customs_duty_percent` |
| Sales Order | Submission Date & Time | `custom_submission_date_time` (falls back to order date) |
| Sales Order Item | ETA History | `custom_eta_history` |
| Sales Invoice | Country | `custom_country` (falls back to the quotation's country) |
| Sales Invoice Item | Margin % | `custom_margin_percent` (falls back to the quotation) |
| Report "Batch-Wise Balance History" | column names | `item`, `warehouse`, `batch`, `balance_qty` |

## Business-rule assumptions (editable in `config/report_rules.json` unless noted)

**All reports**
- USD = company currency / 3.67.
- "Contains" exclusions are case-insensitive (companies, warehouses, customers, suppliers, sales persons).
- A document's sales person is the Sales Team row with the highest allocation.
- Team = TEAM_REF team of the sales person; PM = TEAM_REF product manager of the brand.

**Stock ageing & free stock**
- Ageing uses the batch manufacturing date; stock without a batch goes in a "No mfg date" bucket.
- Reserved = undelivered qty on open orders with status *To Deliver and Bill* (drafts excluded),
  spread over the buckets oldest first. Free = stock - reserved per bucket; any excess is *Backorder*.
- Ordered stock = open purchase orders (*To Receive and Bill*) qty - received.
- Unit price (USD) = stock value / stock qty / 3.67 over the included warehouses (per company on the
  company sheet).
- Team sheet: stock team comes from the TEAM_REF warehouse group (GENERAL shows as its own group);
  reserved comes from the order's team.

**Stock allocation**
- The customer's team is taken from the order's sales person (TEAM_REF), not from the customer master.
- Warehouse order: team warehouses, then GENERAL warehouses of the order's company, then other
  warehouses of that company, then any other warehouse not marked NOT IN USE.
- "Allocation against GRN" allocates incoming PO qty FIFO to the quantity still to deliver
  (*Bal to deliver*).
- ETA column is blank (no source field identified); ETA History is shown.
- PO ref follows one inter-company hop for internal suppliers (PO -> sales order whose Customer's
  Purchase Order is that PO -> its vendor PO).

**Sales target & performance**
- Only submitted invoices (docstatus 1), so drafts are excluded.
- SMART: when shipping % is below 15 it is treated as 13 and the margin moves by (shipping - 13),
  for invoices on/after 1 Apr 2026. Qatar: customs above 5% adds (customs - 5) to the margin.
- Fallback margins average only margins found on invoices or quotes (not other fallbacks); with no
  history the margin is 0 and the line is marked.
- "JC" exclusion: brands whose product manager code is JC, or sales person code JC.
- Targets are summed for the months inside the chosen period; duplicate rows in the target file
  are summed as they appear.
- The QUOTATION evaluation workbook for India (report 3 in the prompt) is not built yet; the India
  scope gives the invoice/margin view for PVT. LTD companies.

**Dashboard**
- Orders booked = submitted sales orders dated in the month (same exclusions as sales).
- Pipeline = open quotations at 75% whose expected closing date falls in the month.
- Invoiceable is a snapshot of today's allocation and is shown in the current month only.
- Expected closing = invoiced + invoiceable.

**Stock offer to customers**
- Free stock per warehouse = stock left after allocating open MEA orders.
- Brands map to categories using Category L1-L3 on the contact list's Index sheet.
- No e-mails are drafted or sent (read-only); the workbook gives BCC lists per category and per
  group of contacts with identical permissions.
