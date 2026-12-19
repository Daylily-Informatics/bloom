# Label requests in Bloom

Open **Dashboard → Label request** or **Object details → Label request**.
The second path carries the record EUID into the form. Read the message
above the form before submitting a request.

- **Printing is disabled** means Bloom only acknowledges requests. The
  response shows `dispatched: false` and `queued: false`.
- **Select a printer and label profile** means the configured provider
  supports dispatch. The lab selection determines which printers appear.
  The selected printer supplies its actual `printer_euid` and the profile
  supplies `label_zpl_style`. Zebra Day owns printer management.

**Request** shows the API payload. **Operation result** shows the provider
response. A request acknowledgement alone cannot establish physical printing.

See [Printing API](../../docs/apis.md#printing).
