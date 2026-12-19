# Bloom lab actions

`/lab-actions` is the browser form for the published
`/api/v1/lab-actions/labware` operations. The page obtains request fields from
OpenAPI and template choices from the persisted deployment catalog. Browser and
integration callers execute the same native operations. There is no separate
GUI action/workflow engine or spreadsheet executor.

Use only identifiers returned by an owning service. Placeholders such as
`<persisted-holder-euid>` in this document are explanatory, not example records.
The versioned catalog and relationship contract are described in
[Labware model and API](labware-api.md).

## Operation envelope

Each bench request supplies:

- `operation_key`: a caller-generated request identity, not an EUID;
- `operation`: a readable operation label for native attribution and replay;
- optional `workset_euid`: an existing workset receiving newly created top-level objects.

Native command identity and its receipt are committed with the operation.
Repeating the exact command with its original key returns the recorded result;
reusing that key for a different command conflicts. The GUI shows the submitted
request and returned receipt. Choose **New operation** for a different action.
Do not interpret equal timestamps as a shared operation or substitute node
modification times for edge history.

For example, this is the request shape for an empty generic tube:

```json
{
  "operation_key": "example:create-empty-tube:request-1",
  "operation": "Create collection tube",
  "tube_template_code": "container/tube/generic/2.1",
  "name": "Operator-supplied tube name",
  "content": null,
  "tube_written_details": {},
  "identifiers": [],
  "references": []
}
```

Submit it to `POST /api/v1/lab-actions/labware/collection-tubes` with an authorized
native tenant identity. A request shape is not an executed demonstration.

## Forms and endpoints

All POST paths in this table are relative to `/api/v1/lab-actions/labware`.

| Form | Path | Result |
| --- | --- | --- |
| Create collection tube | `/collection-tubes` | Generic or Mawi tube, optional initial specimen portion, physical identifiers and explicit owner references. |
| Create labware/equipment | `/objects` | Typed tube, plate, rack, flowcell or sequencer; native recursive creation supplies permanent positions. |
| Fill an empty holder | `/materials` | New portion and its one direct owning-holder relationship. |
| Transfer/extract/prepare/pool | `/transfers` | New destination portion plus biological input and source-container provenance. |
| Place or move tube | `/placements` | New slot placement, closing the old association in the same native operation. |
| Record QC | `/qc-results` | Typed result connected to the measured well and portion. |
| Associate reagent index/barcode | `/index-associations` | Reagent well → library well and reagent portion → library portion in native storage. |
| Register sequencing run | `/runs` | Typed run related to its actual pool, flowcell and sequencing instrument. |
| Create workset | `/objects` | Typed organizational workset from the selected workset template. |
| Add workset members | `/workset-members` | Native workset membership edges. |
| Attach external reference | `/external-references` | Canonical typed external identity plus an attributed source assertion. |
| Correct properties/status | `/properties` | Revision-guarded property/name/status changes and an explicit correction reason. |

The integration-oriented `/observed-runs` API separately registers actual
sequencing dataset observations; it does not infer pool or specimen ancestry.
Its contract is documented in [Observed sequencing datasets](labware-api.md#observed-sequencing-datasets).

## Working through the material graph

1. Create the selected workset and physical labware through the catalog. Fixed
   plate wells and rack slots are factory-created objects, including empty
   positions. An unassigned rack has one permanent multiple-occupant slot.
2. Create collection tubes with initial material, or fill a previously empty
   holder. Each portion has one direct lifetime owner. Patient-identifying
   writing/transcription stays in the authorized tube properties; physical
   identifiers and cross-service assertions use their native reference objects.
3. Resolve plate/rack positions through the dashboard or
   `GET /api/v1/labware/positions/{parent_euid}?row=B&column=01`. An unassigned
   rack lookup omits both coordinates. Query `/labware/occupants/{euid}` to get
   its occupant collection and supporting edge identities.
4. Transfer or extract material by naming source holder EUIDs, the destination
   holder and the exact material template. A transfer creates a new portion.
   Moving a whole tube between racks preserves tube and portion EUIDs; supply
   the current placement edge, or explicit null for an unracked tube.
5. Attach QC to each measured well. `measurement` requires the exact `assay`
   and `outcome` (`pass` or `fail`), and allows additional values and units.
   When a portion declares a transfer QC assay, the native transfer operation
   requires its unambiguous passing result. The GUI does not bypass this gate.
6. Create separate ILMN and ONT preparation plates and transfer into their
   wells. Fill distinct reagent wells with typed index/barcode portions, then
   associate each reagent well with its library well. ILMN reagent properties
   contain `sequencing_index.i7_id`, `i7_sequence`, `i5_id` and `i5_sequence`;
   ONT reagent properties contain `barcode_id` and `barcode_sequence` in the
   same namespace. Actual reagent identities remain authoritative.
7. Create a pool tube for each platform and use a pooling transfer from that
   platform's contributing library holders. Native lineage retains every input
   portion and source holder. Register its run with a typed matching flowcell
   and sequencing instrument.
8. Read `/api/v1/labware/pools/{pool_euid}/manifest?format=json`, `csv` or `tsv`
   for a traceable manifest. Missing or ambiguous relationships are reported.
   These exports do not claim instrument-ready submission or execution.

```mermaid
flowchart RL
    Library[Library portion] -->|derived from| DNA[gDNA portion]
    DNA -->|derived from| Specimen[Specimen portion]
    Library -->|held in| LibraryWell[Library well]
    DNA -->|held in| ExtractionWell[Extraction well]
    LibraryWell -->|transfer provenance| ExtractionWell
    Library -->|indexed with| Reagent[Reagent portion]
    LibraryWell -->|index source| ReagentWell[Reagent well]
    Pool[Pool portion] -->|derived from| Library
    Run[Sequencing run] -->|run pool| Pool
    Run -->|run flowcell| Flowcell[Flowcell]
    Run -->|run sequencer| Instrument[Sequencing instrument]
```

The arrows above follow the child → parent provenance convention used by both
viewers. Native parent/child columns retain their own declared orientation.
Workset membership is organizational, not biological or physical containment.

## Corrections and references

Property correction requires `expected_revision` from an authorized native
object read and a nonempty `correction_reason`. `clear_paths` removes explicitly
named properties. Fixed geometry, capacity, platform and ownership are not
editable metadata shortcuts. Use their owning operation or native correction
process where supported; do not rewrite copied EUIDs to move relationships.

An external reference supplies the owning `service_id`, actual `target_euid`,
explicit `target_tenant_id` (or null only for a global identity), object kind,
relationship type, assertion authority and source evidence. The native reference
and assertion edge are authoritative. The GUI does not discover or invent a
remote owner from an EUID string.

## Printing labels

Open **Lab actions → Submit a label request** and read the provider message.
Check the **Operation result** for the actual outcome. See [Label requests](../bloom_lims/docs/printer_config.md)
for the provider modes and [the API contract](apis.md#printing) for request fields.

## Retired wet-lab interfaces

The old extraction/QC/library batch wizard and its prefix-specific v1 template
matrix are retired from the fresh application. The following routes are not
mounted and have no compatibility aliases:

- `/api/v1/lab-actions/extraction-plates`, `/extraction-qc-plates`,
  `/seq-library-plates`, `/seq-library-pools` and `/seq-runs` under that family;
- `/api/v1/lab-actions/sets`, its member helpers and the generic run-set model;
- `/api/v1/lab-actions/plate-well-data`, `/spreadsheet-import`, `/print-euids`,
  legacy plate mapping CSV and run-set sample-sheet helpers.

The fresh APIs record individual native operations using the new catalog;
traceable pool manifests and the dedicated printing router provide their
current capabilities. CSV/XLSX action import and instrument-ready sample-sheet
submission are not current GUI features. Retiring source templates/UI does not
rewrite any old deployment's records. Historical ledgers and release notes keep
their original evidence and should not be read as current endpoint lists.
