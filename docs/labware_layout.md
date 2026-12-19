# Labware projection and saved presentation

Bloom publishes `bloom.labware/v2` at `GET /api/v1/labware/graph`. Its DAG page
and Kahlo render this same owner-issued projection. The graph requires a
persisted `start_euid`. The HTTP node budget `max_nodes` accepts 1–10000
(default 2000). Existing Bloom saved radius definitions retain their 2000-node
ceiling. Native tenant, domain and deployment issuer scope apply.

## What does opening a plate load?

| Action | Parameters on the graph read | Scope |
| --- | --- | --- |
| Open a plate or rack | `start_euid`, `parent_depth=0`, `depth=0` | The root, persisted fixed positions and visible contents. |
| Select a position | Same inputs plus its `focus_euid` | The map remains visible. Selection alone does not traverse to related records. |
| Expand lineage | Set `parent_depth` and `depth` individually, each 0–12 | Follow parents and children separately from the focus, or from the root when no focus is specified. |
| Replay | Include `as_of` with an ISO timestamp and UTC offset | Apply the cutoff to native recordings before traversal. Descriptive fields remain current. |
| Open an existing radius | Supply only `depth` and the usual root and budget | Existing undirected radius semantics, with default depth 12. |

One level means one persisted lineage relationship. A native parent lookup
follows the child endpoint to the parent. A child lookup follows the opposite
direction. Neither changes direction at a shared plate or pool. Context nodes
do not become search roots. A well's holding therefore costs one level when
walking through it even if that material was already visible in the map.

```mermaid
flowchart LR
  plate[Starting plate] -->|contains| selected[Selected well]
  plate -->|contains| other[Other well]
  selected -->|HOLDS_MATERIAL| material[Portion in map]
  other -->|HOLDS_MATERIAL| peer[Other portion in map]
  material -->|next native relationship| next[Downstream work at depth 2]
```

The diagram shows **native parent → child** relationships for traversal.
The display convention for provenance arrows is documented below. Context
shares the node budget. The root and selected position take precedence over
the remaining map, then expansion uses the remaining budget. A bound may
leave some positions unloaded. Inspect `meta.truncated` and the chosen frame.

Directional reads expose physical inventory, QC, runs, transfers and scoped
evidence. They omit worksets, bench contexts, command bodies, arbitrary
metadata and commercial links. `meta.operation_identity=receipt_euid` means
the event group key is the recorded operation receipt. Unattributed events
remain distinct. `meta.request_access=unavailable` means Bloom cannot prove a
viewer’s access to an ORDER.request. Supplying `request_euid` returns HTTP 403
without disclosing a request, membership or count. No wider search is issued.

A selected lab-action receipt can also serve as the root. At zero depth it
shows the receipt identity. One downstream level follows the receipt’s
`operation_output` relationships to authorized physical outputs. Further
levels follow the usual native inventory edges. The action body, business
labels and upstream command context stay outside this projection. Asking
for upstream on a receipt reports `action_context_unavailable`. An output
edge documents what an action produced, separate from material derivation.

A crossing in `external_references` originates in a typed, same-target-tenant
TapDB assertion to Ekman, Ursa or Dewey. It carries `source_euid`,
`parent_euid`, `child_euid`, `external_reference_euid`, `lineage_euid`,
`relationship_type`, `created_at`, `target_service_id`, `target_tenant_id`,
`target_euid` and `target_euid_spec_version`. The source is the parent and
the reference is the child. This edge consumes one outgoing level. The
reference is terminal in Bloom. Reading the target requires its owner’s
authorization. A copied EUID or opaque identifier cannot create a crossing.

## Which material supports one authorized request?

Bloom proves the physical contribution. Atlas separately decides which
ORDER.requests the signed-in viewer may see for that exact tube and original
portion. The authorization decision stays with Atlas.

```mermaid
sequenceDiagram
  participant K as Kahlo
  participant B as Bloom
  participant A as Atlas
  K->>B: Selected plate, well, recorded cutoff and node budget
  B-->>K: At most one physical pair with dated native relationships
  K->>A: Exact physical pair, same cutoff and viewer delegation
  A-->>K: Authorized request choices
  K->>B: Selected pair and position, optional material focus, depths and cutoff
  B-->>K: Scoped plate geometry and individual contribution
```

1. Call `GET /api/v1/labware/contributions` with `start_euid` (plate),
   `focus_euid` (permanent well), optional `as_of` and the graph's `max_nodes`.
   Existing Bloom read authorization applies. No commercial identity or
   asserted viewer header is accepted as authority.
2. The `bloom.labware-contributions/v1` response identifies the Bloom tenant,
   selected position, cutoff and budget. Each entry in `candidates` has
   `tube_euid`, `biospecimen_euid`, `occupant_euid`, `recorded_at`,
   `material_euids`, `node_euids`, `edge_euids` and `relationships`. Each
   relationship has its native EUID, parent and child EUIDs, relationship
   type and recorded time. The proof time is its last recorded relationship.
3. The selected well must have one holding. Follow typed `DERIVED_FROM`
   predecessors at their consumption times to an original specimen or
   received gDNA in its single tube. A cycle, pool, ambiguous branch or
   unavailable evidence produces no candidate. A short budget returns
   `truncated=true` and no candidate. An empty result does not establish
   that no request exists.
4. Keep the physical candidates private until the authorized intersection.
   The commercial request identifier goes only to the commercial owner.
   If viewer authorization is unavailable, stop the request view.
5. For one proven pair, call the directional graph with `tube_euid` and
   `biospecimen_euid`. Bloom derives the proof in the read's own scope.
   A mismatched or unprovable contribution returns 404. Never retry that
   selection by dropping the pair or broadening the graph.

At 0/0 a paired view includes the plate geometry, selected well and its
holding. It omits other positions. An outgoing step from the well reaches
the holding even when it is already visible. To traverse the portion
itself, set `material_focus_euid` to the proved `occupant_euid`. Each
incoming step now follows one actual material predecessor, ending with
the original holding relationship. Each outgoing step follows a proven
derivation. An individual contribution can reach a shared pool. Traversal
stops there, or earlier at an unresolved branch, with
`contribution_boundary`. No other inputs, commercial details or free-text
labels appear in a paired graph. The provenance describes a physical
contribution and makes no claim of exclusive use by a single request.

## Which positions are known empty?

Read `frames[index].position_states` by actual well or slot EUID. The
`occupant_euids` array contains visible holdings at that point in time.

| State | Meaning |
| --- | --- |
| `empty` | A complete outgoing occupancy read establishes no active holding. |
| `occupied` | Complete active holdings are present. A multi-occupant rack slot may have several tubes. |
| `unknown` | A boundary, unavailable position or missing closing revision prevents a determination. |
| `conflict` | Recorded claims disagree, for example duplicate addresses or multiple occupants of a single-occupant slot. |

`plate_coverage` distinguishes expected geometry from observed distinct
addresses. Its `complete` flag describes membership only. Contents have
their own states. An unassigned rack expects one addressless slot. Unknown
geometry yields null `expected`. A missing position has no invented EUID.

A single contribution has `scope=selected_position` and reports
`selected_position_complete` on the root plate. The full geometry remains
available as orientation. The other positions are outside this request.
Only a selected membership that has yet to appear in the replay produces
a pending notice here. Bounded reads still identify unloaded membership.

Each frame carries `diagnostics` with `code`, `message`, `service_id` and
an affected `euid` when available. `positions_pending` describes playback
before membership is established. `positions_unloaded` identifies bounded
membership. A current, fully read address discrepancy produces
`position_count_mismatch`. `occupancy_unloaded` describes partial contents.
Top-level diagnostics preserve traversal and audit issues. The plain-text
`warnings` list combines those messages with the last frame’s warnings.

## Identity, geometry and provenance

The projection contains native object/edge EUIDs, revisions, four-part template
coordinates, properties, native external-reference assertions, owning-object
links, geometry, and recorded relationship history. It does not allocate objects
or infer relationships from copied identifiers. `operation_output` and
`member_of` are organizational. Workset membership selects a cohort. Keep
receipt outputs distinct from biological provenance.

A plate/rack appears once as a grid with its real EUID/name/type at the upper
left. The header is the native edge endpoint. The grid itself is a `view:`
decoration, never a second object. Loaded permanent wells/slots are shown,
including empty positions. Missing geometry or a missing persisted position is explained;
no physical address or slot is created by a read.

Assigned racks have permanent single-occupant slots. An unassigned rack has one
permanent multi-occupant slot with no row/column address. The arrangement of its
tubes on screen is purely visual. Placement edges connect a tube to its actual
slot; historical edges continue to terminate at the original slots.

```mermaid
flowchart RL
  portion[Material portion] -->|held in| tube[Tube]
  tube -->|active placement| slot[Permanent rack slot]
  tube -. historical placement .-> previous[Previous permanent slot]
  slot -->|fixed membership| rack[Rack header and grid]
  newportion[New material portion] -->|derived from| portion
  newportion -->|held in| well[Permanent plate well]
  well -->|transfer source| tube
  well -->|fixed membership| plate[Plate header and grid]
```

Native storage retains parent/child columns. Display arrows always point
**child → parent**, while relationship stages run **older → newer** from left
to right. Whole-tube movement preserves both tube and contained material EUIDs.
Material transfer creates a new portion in its one direct owning holder, with
separate material and container provenance paths.

## Recorded relationship playback

`changes` groups edge creations and placement-closing revisions by actual
persisted operation attribution. Each event retains its precise native timestamp,
edge EUID and available audit reference. A group's display time is its last
recorded relationship timestamp; individual times are retained. Equal times do
not establish cross-transaction causal order. An unattributed edge change is a
separate identified event, with an explanation—not a fabricated operation.

Placement closing time comes from native audit before/after states. A missing
closing revision yields unknown historical occupancy. Object modification dates
never substitute for relationship history. Object descriptive fields are the
current native revision, explicitly identified as such. Directional playback
omits undated inventory from recorded frames. The selected plate may first
appear in a later frame. A graph with no events shows static inventory with
an explicit notice and no playback date.

Readers get play/pause, previous/next operation, scrub and reset. Realtime uses
the actual event intervals; −2× and −5× mean forward half/fifth speed, and +2×
and +5× mean forward twice/five times speed. Full timestamp strings and
sub-millisecond ordering are retained. Fit-on-step keeps newly visible objects
and edges in view. Active placement is cyan/solid/labeled; historical placement
is gray/dashed/labeled. Unavailable placement history has a separate dotted
style and explanation. Material derivation remains visible after later events.

## Interaction and persistence

The pane initially fills the page width, with controls below. Its lower-right
corner resizes it. A plate/rack drag moves its fixed positions, currently placed
tubes and material together. Parallel mode separates material into a content
lane while retaining its real owning-holder edge; material can be dragged
independently there. Group/lane movement preserves that independent adjustment.
Fixed wells/slots cannot be dragged out of their geometry. Double-click pulses
both ancestor and descendant paths. Clicking a node/edge opens its inspector
and the details panel with its real identity and owning-service link.

Dragging, visibility, zoom and replay preferences are local until **Save view**.
The shared controls call native saved-definition APIs under the explicitly
configured TapDB mount:

- Save Query uses `query/saved/generic/1.0` and the registered read-only
  `bloom.labware/v2` executor. Its specification is the root and traversal bounds;
  execution parameters are an empty object.
- Save View uses independent `view/dag/generic/1.0` objects with executable
  `tapdb.dag-view-definition/v2`. It stores group/node deltas, lane order and
  visibility, object/edge/type visibility, viewport, labels and replay preferences.
- Query binding and variants are native lineage. Creator/admin edits use native
  expected revisions; other tenant users can create their own variants.
- A view never stores replacement geometry, children, biological edges or history.
  Saving presentation does not change the query or physical placement.
- Existing v1 definitions remain readable through native history; execution
  requires an explicit complete v2 replacement or variant. There is no shim.

The API publishes its current strict schema at `GET /api/saved-query-executors`
relative to the configured native mount. The host registers
`labware_query_executors(domain_code=..., owner_repo_name=...)` when mounting the
native router. Page context supplies the projection path, native saved API base,
and owner origin explicitly. A missing configuration or incompatible contract
fails visibly rather than selecting another route.

## Pool traceability

`GET /api/v1/labware/pools/{pool_euid}/manifest?format=json` returns
`bloom.pool-manifest/v2`; `csv` and `tsv` are also supported. It follows material
inputs, direct holders, permanent plate membership, index/barcode associations,
QC release, pool/flowcell/run/instrument lineage, and canonical owner assertions.
Specimen roots include their original holder and supporting edge identities.
Missing or ambiguous relationships, including an absent associated run, appear
in `issues` and make `complete` false. These are traceable manifests, not
instrument-ready submission files or claims of sequencing execution.

The old template/demo writer is not an alternate route for the fresh catalog.
New specimens, timed QC/index events and cross-service demonstration references
must be created through the current lab-action API. No demonstration EUIDs or
history are invented by this projection.

## Browser operations and reader object pages

The dashboard at `/` reads `/api/v1/labware/catalog` and offers exact EUID,
template-coordinate and plate/rack-position lookups. Position lookup returns the
persisted well or slot and then its recorded occupants; an empty position is
reported explicitly. Unassigned racks omit both row and column.

`/lab-actions` renders request fields from the application's published OpenAPI
document, with persisted template choices from the catalog. It covers object and
collection-tube creation, holder fill, material transfer, rack placement, QC,
index association, run registration, workset creation/membership, typed external
references and revision-guarded property/status correction. Nested reference and
identifier records have repeatable fields; arbitrary metadata remains explicit
JSON. The page shows the actual request and owning API response. Every persisted
action is a POST to the published API; page handlers only render HTML.

Native operation keys are carried in bench-action requests. The GUI keeps the key
and payload available with the result and creates another key only for a new
operation. Reads which supply a placement precondition or correction revision are
explicit form actions, not additional post-write validation.

`/objects/{euid}` reads `/api/v1/labware/objects/{euid}` with the same tenant
authorization as other API reads. It shows the native revision, template
coordinates, properties and actual lineage endpoint EUIDs. Projection node and
edge owning-service links point here. Canonical global reference objects remain
readable only through an authorized tenant assertion. This page does not grant
native administrative access. The navigation exposes native administration only
to the persisted Bloom admin permission; DAG playback and saved-definition
controls remain available to readers.

## Label JSON and Zebra receipts

The printing router exposes `GET /api/v1/printing/labs`,
`GET /api/v1/printing/printers?lab=...`,
`GET /api/v1/printing/label-profiles` and `POST /api/v1/printing/jobs`.
The print form loads those explicit choices. It does not select a default lab,
printer or profile on the user's behalf.

A job carries one authorized persisted object EUID as its barcode, the explicit
lab/printer/profile, `copies`, and `label_fields` JSON containing `alt_a` through
`alt_f`. Bloom resolves the object under native tenant/deployment scope, then
submits through the existing `ZebraDayService`. The response is Zebra's unchanged
job receipt. There is no Bloom print-job store, cross-service atomicity promise,
automatic retry, post-submit probe or claim of physical label delivery. Printing
requires the published write permission; printer/catalog reads require read
permission. No print is submitted by rendering a page.

## Compact stages and example display timelines

A saved DAG view may also own `json_addl.properties.labware_presentation` using
`dayhoff.labware-presentation/v1`. The native `tapdb.dag-view-definition/v2`
remains unchanged. `PUT /tapdb/api/dag-views/{euid}/labware-presentation` accepts
an expected native revision and the presentation object (or explicit null to
clear it). The creator or a tenant administrator may update it; other readers
can create independent view variants. No producer records are changed.

The presentation declares named stages with `display_at` values, named lanes
with vertical coordinates, and placements selecting actual service/EUID pairs.
Compact placement reserves each plate's complete grid and moves its currently
contained objects together. A placement may specify a vertical order and offsets,
allowing stacked input tubes and a library plate above its reagent plate.
Federated opaque identifier boundaries use the placement of their actual native
reference EUID. Their display-only IDs never become saved native selectors.

`clock: recorded` preserves native relationship timing. `clock: example` maps
native operation identities to explicitly declared display stages and may reveal
existing federated records at view-only stages. The viewer labels this as an
**Example display timeline**. Each native operation remains a separate step,
including operations sharing a display time. Real timestamps, identities and
outcomes remain available in object/edge details; no node modification time is
substituted for relationship history. Timing and layout are saved only through
the explicit Save view action. The advanced JSON editor changes local
presentation until saved.

Positive-control stock and NTC are material control objects, using additive 2.3
templates. Pool manifests report these as controls, separately from clinical
specimen ancestors. A known HG002 stock does not acquire fictional clinical
specimen ancestry merely to make a manifest appear complete.

An ungrouped native change can be assigned an example stage with an explicit
`operation_times` entry containing `operation_id: null` and its exact timezone-aware
`recorded_at`. The viewer matches this timestamp at native precision. It does not
create an operation identity or modify recorded history. Grouped changes continue
to use their actual native operation ID.

## Object shapes and type colors

Both labware viewers use the same vector symbols and type palette. Plates have
a blue frame and round wells; assigned racks have an amber frame and rectangular
slots; unassigned racks have a mauve frame and their actual shared slot. These
colors identify the persisted labware type, not a platform inferred from its name.

Atlas kits use a handled-case shape, shipments a parcel, paperwork/documents a
folded sheet, orders and receiving sessions a clipboard, and subject references
a person symbol. Tubes have caps and a tapered body. A tube-scan artifact or its
native external reference receives a scan-frame symbol only when an actual
`tube_scan` relationship connects it to a tube. Other artifacts retain their
ordinary type styling. No filenames or EUID prefixes imply an object type.

The expandable **Object shapes and colors** key appears in View options. Native
material portions remain separate visible objects inside their holders; icons
do not imply a measured fill level. QC outlines, active/historical placement
styles, selection and pulsed tracing remain independent of type colors. Saved
views acquire these styles without changing their identities or native data.
