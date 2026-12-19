# Bloom labware model and API

Bloom stores typed objects and relationships through TapDB. Object category and
native mapped class establish type; a Meridian prefix is never a type test.
The [catalog](../config/tapdb_templates/bloom) supplies versioned template definitions.
Each installation uses its own authorized issuance profile and registries.
The [transfer contract](sequence-transfers.md) describes output identity and revisions.

## Provenance and physical location

Native lineage stores parent and child endpoints. Both viewers draw the arrow
from child to parent, making the arrow read “came from” or “belongs to.”

```mermaid
flowchart RL
    Portion[New material portion] -->|HOLDS_MATERIAL| Tube[Owning tube]
    Portion -->|DERIVED_FROM| Input[Input material portion]
    Tube -->|rack_placement active| Slot[Permanent rack slot]
    Slot -->|contains| Rack[Rack]
    WellMaterial[Well material portion] -->|HOLDS_MATERIAL| Well[Permanent plate well]
    Well -->|contains| Plate[Plate]
    WellMaterial -->|DERIVED_FROM| Portion
    Well -->|extraction_source_container| Tube
```

A plate well and a rack slot are permanent child objects. Assigned labware has
8 rows A–H and 12 columns 01–12; all 96 positions are instantiated by the native
factory, including empty positions. An unassigned rack has one permanent
multiple-occupant slot and no invented coordinates.

Geometry is stored in `json_addl.properties.geometry` on the plate or assigned
rack. The fixed position uses `json_addl.properties.position` on its well/slot,
with `row` and `column`. The unassigned slot has a null position. Physical
relationships remain authoritative lineage, not copied parent EUID properties.

Each portion has exactly one lifetime owning holder. Material transfer creates a
new portion plus material-derivation and holder-transfer edges. Moving a whole
tube preserves the tube and portion identities, closes its old slot placement,
and creates a new slot placement atomically. Historical placement edges remain
present. An assigned slot admits one active tube; the unassigned slot admits many.
Workset membership is organizational and does not confer physical ownership.

## API operations

All paths below start with `/api/v1`. The same published API operations drive GUI
mutations. Local layout, zoom, selection, tracing and playback are presentation
state until a named view is explicitly saved through the native saved-view API.

Every lab-action request requires `operation_key` and a readable `operation`.
An optional `workset_euid` associates newly created top-level objects with a
workset. The key is a caller-generated request identity, not an EUID. Native
identity claims persist the command and resulting receipt in the requested UUID
tenant. Repeating the exact command returns its recorded result. Reusing the key
for a different command returns a conflict. The receipt, created instances and
lineage commit in one database transaction.

| POST path | Action |
| --- | --- |
| `/lab-actions/labware/objects` | Create a typed tube, plate, rack, instrument, flowcell or workset; native recursive creation supplies fixed positions. |
| `/lab-actions/labware/materials` | Fill an empty holder with an actual portion and owning-holder edge. |
| `/lab-actions/labware/collection-tubes` | Atomically create a collection tube, optional material, canonical external references and receipt. |
| `/lab-actions/labware/transfers` | Create a new destination portion from one or more source holders; record both provenance paths. |
| `/lab-actions/labware/placements` | Move a whole tube to a permanent slot; requires the expected active placement EUID or explicit null. |
| `/lab-actions/labware/storage-placements` | Move a whole container into a box or freezer, preserving nested contents and native placement history. |
| `/lab-actions/labware/index-associations` | Link reagent well to library well and reagent portion to library portion. |
| `/lab-actions/labware/qc-results` | Link a typed QC result to the measured well and portion. |
| `/lab-actions/labware/runs` | Register a typed run with pool, flowcell and instrument relationships. |
| `/lab-actions/labware/properties` | Guarded partial JSON-property edit with expected revision, explicit clearing and correction reason. |
| `/labware/tubes/{euid}/receiving-disposition` | GET the current hold, destruction review, revision and physical outcome for one receiving tube. |
| `/lab-actions/labware/receiving-tube-dispositions` | POST a receiving hold, release or destruction referral for one tube. |
| `/lab-actions/labware/workset-members` | Add native membership relationships to a named workset. |
| `/lab-actions/labware/external-references` | Assert a canonical typed reference to an owning-service object. |
| `/lab-actions/labware/identifier-references` | Assert a tenant-scoped native external identifier using explicit namespace, kind, value, relationship and attribution; optional canonical URI. This does not create or update a record in the external system. |

Runtime template authoring, structured native editing, correction/history and
saved-query/view persistence use the released TapDB APIs. A newly authored
business definition participates in these labware operations by declaring
`json_addl.properties.labware_contract = "bloom.labware/v2"` and an appropriate
native mapped template/instance class. Creation always names exact coordinates;
there is no `latest` or wildcard selection.

The request envelope's operation key is also the native attribution operation
identity. Each created edge records that operation and its receipt EUID. Native
full-revision history records closure of a placement. Equal timestamps alone do
not imply that independent operations form a single playback step.

### Create and label multiple containers

On **Lab actions** open **Create and label multiple tubes, plates or racks**.
Choose a template from `GET /api/v1/labware/catalog`, enter one name per
line, and optionally choose an existing workset. Preview lists fixed positions
for each container. Creation issues real objects. Printing requires a separate
request after issuance.

| Action | Supported route | Result |
| --- | --- | --- |
| Preview | `POST /api/v1/labware/objects/preview` | Read permission. Template, name, geometry and number of fixed positions per accepted row. No object, label, reservation or operation receipt is created. |
| Create | `POST /api/v1/lab-actions/labware/objects/bulk` | Write permission. An independent native object command per row. Automation can submit directly. |
| Select a printer | `GET /api/v1/printing/status`, `/api/v1/printing/labs`, `/api/v1/printing/label-profiles`, `/api/v1/printing/printers?lab=…` | The configured provider reports dispatch availability and destinations. |
| Request labels | `POST /api/v1/printing/jobs` | Write permission. One request per successful row with its issued EUID, request UUID, lab, printer, profile and label fields. |
| Inspect a label request | `GET /api/v1/printing/jobs/{request_id}?euid=…` | Original provider result for the named object. Acceptance alone does not establish physical printing. |

Both container routes take a `rows` array of independent `ObjectRequest`
objects. Each needs `operation_key`, `operation`, `template_code` and
`name`. Optional fields include `properties` and `workset_euid`. Choose
exact empty tube, rack or plate templates. Repeating a key within the
request rejects every row with that key. Each response row has its
one-based `row` number and `status`. A `preview` has a `preview` object.
`created` and `replayed` return the issued `object`, position count,
`operation_receipt_euid` and `operation_receipt_euid_spec_version`.
`rejected` reports the row's error code and detail.

**Preview arithmetic** is optional and applies to accepted rows. Send
`planned_quantity` with `value`, `unit` (`ng` or `uL`) and `basis`
(`object` or `address`). Object estimates apply once per row. Address
estimates use the fixed positions with recorded coordinates in each
template. A tube or unassigned slot has no address. An address estimate
for that row returns a row error. The preview lists `addresses` in
template order and keeps `positions` as the total number of fixed children.

Optional `label_copies` uses the print job's range of 1 through 20 copies
per issued container. The preview's `totals` includes `objects`, `positions`,
`addressed_positions`, `planned_total` (decimal text and unit) and `labels`.
Absent estimates are null. Send only `rows` for creation. Preview figures
do not populate material, change inventory balances or submit print jobs.
The separate print action uses the selected copies on successful rows.

Rows commit separately. Invalid individual commands do not roll back peers.
An authorization or infrastructure failure stops the request. If the response
is missing, resume with the same keys and payload. The page retains those
pending commands for the operator in the current tab. After a completed
response, submit only corrected rows as new commands. Label submission stops
on the first error and links to the original request.

## Exact lookup, position and occupancy

| GET path | Result |
| --- | --- |
| `/labware/catalog` | Active contract-bearing definitions with their actual template EUIDs. |
| `/labware/objects/{euid}` | Native exact template, instance or lineage lookup. |
| `/labware/templates?template_code=...` | Exact four-part template lookup. |
| `/labware/instances?template_code=...` | Collection of instances matching that exact template. |
| `/labware/positions/{parent_euid}?row=B&column=01` | The permanent well/slot object; column `1` and `01` are equivalent. |
| `/labware/positions/{unassigned_rack_euid}` | Its one multiple-occupant slot; row/column are invalid. |
| `/labware/occupants/{holder_or_slot_euid}` | Collection of current occupants and supporting edge identities. |
| `/labware/graph?start_euid=...` | Versioned labware projection consumed by Bloom and Kahlo. |
| `/labware/graph?start_euid=...&parent_depth=0&depth=0` | Plate or rack map with authorized contents and no lineage expansion. |
| `/labware/contributions?start_euid=...&focus_euid=...` | Physical evidence for at most one original tube and portion from a selected well. |
| `/labware/pools/{pool_euid}/manifest?format=json` | Traceable pool manifest; `csv` and `tsv` are also available. |

A position lookup returns the same native mapped object as an EUID lookup, even
when it is empty. Invalid geometry, a missing fixed position and an empty
position are distinct outcomes. Reads never create missing positions. Occupancy
returns a collection of current occupants, even for a single-occupant slot.
The endpoint accepts no query parameters. It returns HTTP 422 if a caller
requests a historical answer. For recorded relationships, open **Labware DAG**,
load the root EUID and select **View options → Historical placements**.
The playback controls follow the graph's recorded changes. Opening an object
shows its current details.

For directional reads, supply both `parent_depth` (parents) and `depth`
(children), each 0–12. Each step follows one persisted native relationship.
Select a member well or rack slot with `focus_euid`. Only that selection
seeds expansion. Supply an offset-aware ISO timestamp as `as_of` to restrict
relationship history. The map and lineage share `max_nodes` (1–10000,
default 2000). A single depth retains existing radius semantics.

The response echoes `start_euid`, `focus_euid`, `parent_depth`, `depth`,
`max_nodes`, `as_of` and `request_access` under `meta`. See the
[projection contract](labware_layout.md) for per-frame occupancy, address
coverage, diagnostics and owner reference boundaries.

For an individual physical trace, obtain a dated contribution from
`/labware/contributions` using the plate, well, optional `as_of` and
`max_nodes`. The result contains no request identifiers. Atlas handles
viewer authorization separately. To retrieve a restricted graph, supply
both `tube_euid` and `biospecimen_euid` for that well to the directional
read. Set `material_focus_euid` to the proven occupant to count hops from
the portion. The graph echoes the three physical keys under `meta`.
See [individual physical evidence](labware_layout.md#which-material-supports-one-authorized-request).

| HTTP status | Directional read condition |
| --- | --- |
| 400 | The budget cannot retain both a plate and its selected position. |
| 403 | An unauthorized read or any `request_euid` while per-viewer request authorization is unavailable. |
| 404 | The inventory root, selected member or requested contribution is unavailable in scope. |
| 422 | Invalid bounds, missing pair members, omitted directional depth with a focus or cutoff, or invalid timestamp. |

## Collection, QC, indexes and runs

The collection API defaults to the Generic tube. Content may be absent or blood,
saliva, buccal or gDNA. Mawi ISD-T-250 is an explicit alternative permitting empty
or generic buccal content. An empty tube can be filled later through the material
API. A manufacturer's expected use does not imply material is present.

Written-label information belongs only at
`json_addl.properties.tube_written_details`. Expected optional fields include
`given_name`, `family_name`, `full_name`, `date_of_birth`, `biological_sex`, `mrn`,
`collection_date_text` and `other_written_details`. Omitted fields survive partial
edits; `clear_paths` explicitly removes selected fields. Textual unknown dates and
date-only values retain their precision. Recording time never substitutes for
collection time. Person and order associations are separately asserted native
external references; neither overwrites written evidence.

A portion declaring `transfer_qc_assay` requires one linked passing QC result for
that assay before transfer. A missing, ambiguous or failed decision blocks that
transfer. QC outcomes and measurements remain on the QC result object.

ILMN reagent portions carry `sequencing_index.i7_id`, `i7_sequence`, `i5_id` and
`i5_sequence`; ONT reagent portions carry `barcode_id` and `barcode_sequence`.
Association requires filled fixed wells and matching platform identities. The
library retains both reagent-portion and reagent-well provenance.

A run has `run_pool`, `run_flowcell` and `run_sequencer` relationships, with the
pool, flowcell and instrument as native parents. `flowcell_pool` connects pool
parent to flowcell child. Registration does not claim sequencing execution or
physical flowcell loading. A physical loading transfer, when recorded, creates a
new portion owned by the flowcell.

Pool manifests resolve libraries, specimen ancestors, reagent identities, wells,
pool holder and associated runs through lineage, retaining supporting edge EUIDs.
Missing or ambiguous attribution is reported explicitly. They are traceability
manifests, not instrument-ready submission formats.

### One pool, two flowcells, two correct member lists

Suppose the lab combines libraries A and B in a tube and loads a first flowcell.
Three days later an operator adds C, D and E to the material still in that same
tube, then loads a second flowcell. These letters are example library labels.

| What happened | What Bloom records | What a reader should see |
| --- | --- | --- |
| Day 1, 09:00 — pool A and B | A physical tube and a distinct pool content, each with its own EUID. A and B are dated parents of the pool content. | Pool contents at 09:00 are A and B. |
| Day 1, 10:00 — load flowcell 1 | The physical loading relates the draw from this pool to flowcell 1 at 10:00. | **Flowcell 1 received A and B.** |
| Day 4, 09:00 — add C, D and E | The proposed five-member pool passes its index check. The tube and pool content keep their EUIDs. Three new parent-content edges record the additions. The original edges retain their dates. | **The pool now contains A, B, C, D and E.** |
| Day 4, 10:00 — load flowcell 2 | The second physical loading relates its draw from the same pool to flowcell 2. | **Flowcell 2 received A, B, C, D and E.** |

The easy mistake is to open flowcell 1, follow its pool link, and display all
five current parents as the inputs to its run. A flowcell view asks a different
question from a pool inventory view. For **as loaded**, use the actual draw as
the time boundary and enumerate the contribution edges valid then. A run
planned yesterday establishes intent. If the actual loading time or the order
of a relevant correction is unknown, show which membership is uncertain.

The lab can prefer a fresh tube for a newly composed pool. If staff really
add material to the original tube, Bloom can record the exception faithfully
through ordinary material operations, including one performed outside a
Blueprint. The operator records the addition and the load once each. Dated
lineage preserves the answer to a question the lab may ask only once.

## Authorization and transaction boundary

An authenticated native attribution and an explicit UUID tenant are required.
Bloom business reads constrain both tenant and deployment issuance owner even if
the native runtime principal is authorized for additional scopes. Canonical
cross-service reference objects may be native global identities; only a scoped,
authorized source assertion makes them reachable in a business graph.

The native session context supplies scope and attribution. The labware service
commits successful operations explicitly; request/session teardown only closes
or rolls back. It does not supply an operator identity. Template permissions,
revision guards, identity allocation, external-reference validation, audit,
history and messaging remain native TapDB responsibilities.

## Observed sequencing datasets

`POST /api/v1/lab-actions/labware/observed-runs` records an observed ILMN, ONT or
ULTIMA dataset through the same operation-key and native receipt transaction.
It requires the actual name, platform, source system, run type, storage URI,
dataset revision and source fingerprint. Instrument and flowcell observations
must name either an existing typed EUID or an actual identifier, its source
system and name. Native tenant identity claims reuse the same observed physical
instrument or flowcell. Missing observations are supplied explicitly as null
instrument or an empty flowcell collection; they do not create placeholder
objects. An optional pool EUID must resolve to a real material pool of the same
platform. No library, pool or specimen ancestry is inferred from a run folder.

The receipt includes the typed run with its tenant, actual related objects,
supporting edge EUIDs and `unresolved_relationships`. Cross-service assertions
use the same explicit `references` contract as other labware actions. The
Ultima supplement defines only flowcell, sequencer and sequencing-run objects;
observing a dataset does not establish a physical library or pool.

`GET /api/v1/labware/operations/{operation_key}` recovers the completed owning
operation receipt without writing. A missing receipt for an already persisted
consumer intent requires deliberate reconciliation. A fresh deployment does
not authorize recreating an old unresolved registration. Consumers use the
successful create receipt directly; no second object read is required.

## Bench pools and unpositioned storage (2.2)

The additive catalog defines a generic bottle, unpositioned box/freezer, gDNA
and saliva pools, and an ordinary documentation workset. These are normal native
objects. Names and descriptions can explain demonstration purpose; purpose does
not introduce a separate record lifecycle or authority. Existing definitions are
unchanged. Bottles are material holders with the same one-portion ownership rule.

`POST /api/v1/lab-actions/labware/storage-placements` accepts the ordinary action
envelope plus `container_euid`, `storage_euid`, and required
`expected_current_placement_euid` (null only when unplaced). The child is a tube,
bottle, rack, plate, or box; the parent is a box or freezer. Native
`storage_placement` lineage records the physical location. The old physical
placement, whether rack or storage, is closed in the same transaction. Fixed
wells and rack slots never move independently. Containment cycles are rejected.
Occupancy returns the currently contained objects and their supporting edges.

Both placement types participate in the existing projection's active and
historical placement collections. Nested box/freezer panels include their racks,
slots, tubes, and portions. Unpositioned visual spacing is not a recorded address.
All placement edits are available through the API-derived GUI forms.

The existing `transfers` operation with `kind=pooling` supports the 2.2 gDNA and
saliva pools. Their immutable template properties declare `pool_input_templates`
using exact four-part input definitions. Library pools retain their library and
platform rules. Each contribution creates material-derivation and source-holder
lineage; quantities are not inferred. Sequencing manifests continue to describe
indexed library pools, while bench pool ancestry is available in the graph.

## Physical bench work

The Bench page reads `GET /api/v1/labware/bench/items`. Each result identifies
a persisted obligation. Use the returned cursor to request the next page.
Claims, physical reservations and completion receipts are separate records.

### Choose a queue for a bench item

An obligation is one Bloom bench item with its own work key, source and
stage. Two branches of a Test can have distinct obligations. A queue defines
which items qualify. A selection puts one obligation on one worklist. A workset
can still group arbitrary objects for other purposes. A batch records intended
joint work. Only a member's physical evidence counts toward processed totals.

```mermaid
flowchart LR
  I[One bench item] --> F{Current facts}
  F --> A[Eligible list A]
  F --> B[Eligible list B]
  F --> C[Other eligible lists]
  A -->|Operator selects| D[One decision receipt]
  D -->|Plan work| R[Roster snapshot]
  D -->|Claim| P[Exclusive portion reservation]
  R --> H[One member held]
  R --> E[Five members with completion receipts]
  H -->|If investigation needed| K[Ekman Case]
```

1. An administrator opens **Bench queues**, selects the stage and chooses
   **New queue**. Set a name and the applicable criteria. A new definition
   has its own publication receipt, even if its name matches an older one.
   To replace one, publish the replacement and retire the old queue.
2. In **All work**, choose **Queues** on the item. Review eligible lists,
   current selection, blockers and history. Select one destination and give
   a reason. For a signed, adopted Test, copy the exact current Ekman task ID
   from Operations to link that decision. Staff and authorized services can use
   the same command. Selecting work leaves the material available.
3. Filter by **Assigned queue** to see the selected work. **Add to roster**
   records the choice that was displayed when building the batch. A scan or
   manually entered member can be recorded independently. This accommodates
   an observed mixed batch without attributing a queue choice to its operator.
4. **Claim** takes work and reserves the actual portion. Another item can be
   independently eligible yet use the same portion. Only the holder of the
   active claim can use that allocation. See [pooling claims](pooling-claims.md)
   for requests that compete for a library or use an existing pool.
5. **Release claim** frees the portion. The selection remains. Reassign ready
   work after a changed location, decision or input selection. Withdraw a
   selection to remove the item from the worklist. Select it again to resume.
   A current member hold blocks a new claim, even for direct work. A release
   or correction comes from the owning batch history. A queue edit cannot
   clear a hold or authorize an Ekman deviation.

| Owner operation | API and caller | Evidence |
| --- | --- | --- |
| List active definitions | `GET /api/v1/labware/bench/queues` with optional `stage`, read | Publication EUID, name, rule revision and selectors. A publication EUID identifies the exact immutable selector revision. |
| Publish or retire | `POST /api/v1/lab-actions/labware/bench/queues` or `/api/v1/lab-actions/labware/bench/queue-retirements`, admin | Publish `name`, `stage` and optional `origin`, `qc_state` and library-only `platform`. Retirement takes `queue_euid` and `reason`. Existing decisions remain inspectable. |
| Review one obligation | `GET /api/v1/labware/bench/items/{item_euid}/queues`, read | Current facts, eligible definitions, selected receipt, last decision, blockers, claim, reservation, roster outcomes and ordered decision history. |
| Record choice | `POST /api/v1/lab-actions/labware/bench/queue-assignments`, write | Supply `item_euid`, `action` (`select`, `reassign` or `withdraw`), `reason`, and `expected_event_euid` from `last_event_euid` including after withdrawal. Explicit null means no prior event. Supply a destination `queue_euid` except on withdrawal. Optional `workflow_task_id` requires the signed Test and adopted Plan. |
| List selected members | `GET /api/v1/labware/bench/items?queue_euid={queue_euid}`, read | Applied before pagination. Selection history remains available after completion and retirement. |
| Resolve a task | `GET /api/v1/labware/bench/queue-status?item_euid={item_euid}&workflow_task_id={task_id}`, read | Requires the current signed Test and adopted Plan. Only a matching latest decision or, in the absence of decisions, a current member observation can establish the task. Results omit peer identities, unrelated reservations and observations outside that scope. Ekman checks the live task and performer. |

Use the normal action envelope on every write. An identical retry with the
same authenticated principal and operation key returns the original receipt.
For HTTP 409, inspect the changed evidence. A new choice needs a new key
and the latest decision receipt. A missing or ambiguous physical source needs
owner reconciliation. Inspect the original operation receipt before acting.

On `claims`, supply `queue_assignment_euid` from the selected receipt as well
as the displayed `expected_location`. Direct claims remain available for items
that have never entered a queue. On `releases` and `transfers`, send
`claim_euid` from the current item's `reservation`. It identifies the specific
allocation assignment. A late command cannot act on a new reservation by the
same person. Direct native transfers that cite a bench item must pair
`bench_item_euid` and `bench_claim_euid`. Independent observations without a
bench claim still respect any existing reservation.

On `batches`, send `expected_assignments` for picks made from the list. Map each
item EUID to the shown selection receipt or explicit null for an unassigned
pick. A changed selection conflicts before any member is recorded. Omitted
members receive no queue attribution. A roster may span compatible lists.

### Match a batch to its owner evidence

LAB-SOP 1005 v1.0 §2.1 identifies five batch categories. This map describes
the available system evidence. The separation of eligibility and selection
is a software design decision.

| Batch category | Bloom evidence | What remains to establish |
| --- | --- | --- |
| Extraction | Extraction roster and each member's linked physical completion or hold | Which members were actually processed, including later corrections |
| Short-read library preparation | Library preparation roster and per-member platform, source, output and index evidence | Match each required member to its own completed preparation |
| Long-read library preparation | Same roster contract with the long-read platform and each member's evidence | A platform or batch label alone gives no completion credit |
| Short-read sequencing | Existing run, carrier, applicable pool draw and historical membership | Resolve the exact run and its observed members. A planned pool can change. |
| Long-read sequencing | Existing run and carrier records with their individual draws and historical members | Retain each run on a repeated draw. One library can contribute to several runs. |

For either sequencing category use `GET /api/v1/labware/pools/{pool_euid}/draws`,
`GET /api/v1/labware/pools/{pool_euid}/historical-membership?run_euid={run_euid}`
and `GET /api/v1/labware/libraries/{euid}/run-evidence`. Supply the specific
`carrier_euid` where needed. A missing run association or historical draw
is an evidence gap. The bench roster has no sequencing stage and creates
no second run identity. A run record alone cannot establish analysis,
release, delivery or recipient access.
