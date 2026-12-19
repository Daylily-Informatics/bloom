# Bloom APIs

The FastAPI schema is `/openapi.json`; `/docs` provides its interactive view.
The embedded native APIs publish their own schemas under the `/tapdb` mount.
URL family `/api/v1` and payload contracts such as `bloom.labware/v2` are
independently versioned.

## Authentication, tenancy and attribution

Business APIs accept a verified browser session, a verified Cognito bearer
identity with explicit `custom:tenant_id`, or a native Bloom API credential.
All require an existing native principal and current group membership. There is
no default tenant, role inferred from an email domain, prefix-derived scope or
automatic grant on login. See [Native authentication](native-auth.md).

Business reads and writes constrain tenant, domain and deployment issuance owner.
The configured runtime principal's finite tenant allowance remains a separate
native limit. The service producer is `bloom`; the fresh deployment issuer is
`bloom-vlfg-7`. A canonical global reference may be exposed only through an
active authorized source assertion. Other global business records are rejected.

`bloom:read`, `bloom:write` and `bloom:admin` authorize their corresponding
operations. Credential scopes cap their owner's privileges. Native audit
attribution identifies the verified human or delegated credential; request data
cannot name a different authoritative actor.

## Labware reads

See [Ordered workflows and shared stock evidence](workflow-evidence.md)
for signed method revisions, Plan adoption, observed chronology, operator
assessments and per-Test stock use receipts.

All paths in this table are relative to `/api/v1` and require read permission.

| Method and path | Result |
| --- | --- |
| `GET /labware/catalog` | Persisted active contract-bearing templates and their exact native identities. |
| `GET /labware/objects/{euid}` | Exact native template, instance or lineage record, revision and properties; lineage responses include actual parent/child EUIDs. |
| `GET /labware/templates?template_code=...` | Exact category/type/subtype/version template. |
| `GET /labware/instances?template_code=...` | Active instances of that exact template. |
| `GET /labware/positions/{parent_euid}?row=B&column=01` | Permanent plate well or rack slot. Omit both coordinates for an unassigned rack. |
| `GET /labware/occupants/{euid}` | Current occupants with supporting edge EUID and revision. Query parameters return HTTP 422. Labware DAG presents recorded relationship history. |
| `GET /labware/graph?start_euid=...` | Owner-issued `bloom.labware/v2` projection. |
| `GET /labware/operations/{operation_key}` | Existing native operation receipt; a read never re-executes the operation. |
| `GET /labware/tubes/{euid}/identity` | Tube, physical identifiers, canonical references and current material occupants. |
| `GET /labware/worksets/{euid}` | Organizational workset and native membership. |
| `GET /labware/material-placements/{euid}` | Actual holder/material relationship and both persisted endpoints. |
| `GET /labware/materials/{euid}/provenance` | Native material ancestry. |
| `GET /labware/reference-sources` | Scoped sources for explicit service, target EUID, target tenant UUID and object kind; cursor pagination. |
| `POST /labware/owner-snapshot` | Read-only snapshot of explicitly selected native objects and lineage selectors. |
| `GET /labware/pools/{pool_euid}/manifest?format=json` | Traceable manifest; `csv` and `tsv` exports are also supported. |

No read creates a well/slot or assigns an inferred address. The position object
and its occupants are separate results. A multi-occupant slot always returns a
collection; empty, absent and ambiguous states are not collapsed into one value.
The library's single-occupant convenience applies only to declared capacity-one
holders.

The graph's direct API accepts depth 0–12 and `max_nodes` 1–10,000, default 2,000.
The browser and saved labware query contract use at most 2,000. Responses report
requested bounds and truncation. Native DAG v2 below has its own declared bounds.

## Lab operations

The write family is `/api/v1/lab-actions/labware`. Every request supplies
`operation_key`, a human-readable `operation`, and optionally `workset_euid`.
The native identity claim, operation receipt, produced objects and edges commit
together. An exact repeated command returns the recorded result; reuse of its
key for another command conflicts. The key is not a Meridian EUID.

| POST suffix | Behavior |
| --- | --- |
| `/objects` | Create typed labware, equipment or workset from exact catalog coordinates; parent creation supplies permanent fixed children. |
| `/materials` | Fill an empty holder with a newly identified material portion. |
| `/collection-tubes` | Create an empty or filled collection tube, its physical identifiers and explicit owner assertions. |
| `/transfers` | Transfer, extract, prepare or pool into a new portion with both material and holder provenance. |
| `/placements` | Atomically close the previous tube placement and create the new permanent-slot association. |
| `/index-associations` | Link library well to reagent well and library portion to reagent portion. |
| `/qc-results` | Attach an assay's pass/fail result and actual measurements to both well and material. |
| `/runs` | Register an actual typed run with pool, flowcell and sequencing instrument. |
| `/observed-runs` | Register actual dataset observations from ILMN, ONT or ULTIMA without inventing unobserved physical ancestry. |
| `/properties` | Correct properties, name or status with expected revision and correction reason. |
| `/workset-members` | Add native organizational membership. |
| `/external-references` | Attach a typed canonical external identity through an attributed assertion edge. |

Transfers require an unambiguous passing QC decision when the source portion
specifies a transfer QC assay. Rack changes require the expected current
placement EUID or explicit null. Property changes cannot override immutable
geometry, capacity, platform or the model contract. Biological inputs may be
multiple; direct material ownership remains one holder per portion.

Observed-run registration requires the actual source system, storage URI,
dataset revision and fingerprint. Known instruments/flowcells are explicit
native EUIDs or named source observations. Missing observations are null/empty,
not placeholders. Cross-service references carry actual owner and tenant scope.
See [Labware model and API](labware-api.md) and [Lab actions](lab_actions.md).

For the bench contract, see [queue selection and claiming](labware-api.md#choose-a-queue-for-a-bench-item),
[batch evidence](labware-api.md#match-a-batch-to-its-owner-evidence) and
[shared physical allocations](pooling-claims.md). Queue assignment, portion
reservation, roster membership and completed work have separate receipts.

## Owner projection and manifests

`bloom.labware/v2` supplies persisted object/edge identities, permanent geometry,
active and historical placements, edge timestamps, operation grouping, layout
coordinates, native history boundary and explicit missing-history explanations.
Its provenance arrows are child → parent; stages progress older → newer.
Node descriptive fields represent the current native revision. Placement
transitions come from edge creation and native revisions, not node modification
dates. Unattributed changes do not become fabricated operation groups.

Bloom and Kahlo consume the same owner projection. Kahlo's labware proxy and
saved executor require a verified tenant UUID equal to the returned Bloom tenant;
a differently scoped configured credential fails explicitly. Kahlo does not
write Bloom business records. Its own federated queries/views are Kahlo-owned.

`bloom.pool-manifest/v2` follows contributing libraries, specimen roots and their
holders, index/barcode reagents, pool/flowcell/run/instrument edges and canonical
owner assertions. It includes supporting edge EUIDs. `issues` identifies absent
or ambiguous relationships and `complete` becomes false. JSON and delimited
exports are traceability artifacts, not instrument-ready submission files or
proof of sequencing execution.

## Native saved queries and independent views

Share `/dindex2?layout=labware&view_euid=<saved-view-euid>` with an authorized
tenant reader to open a saved DAG. The page runs the view's bound query and
applies its presentation automatically. It brings the DAG pane into view and
keeps loading or failure messages visible there; no manual Load view click is
required. Background list loading does not replace the graph's load status.
Sign-in redirects encode the entire return path, including the saved-view query
parameters, so the same link resumes after authentication or session expiry.

The mount at `/tapdb` exposes these native route families:

| Route | Native operation |
| --- | --- |
| `GET /tapdb/api/saved-query-executors` | Current query/view schemas and registered executor specifications. |
| `GET, POST /tapdb/api/saved-queries` | List/create native query definitions. |
| `GET, PUT, DELETE /tapdb/api/saved-queries/{euid}` | Read, guarded edit or native soft retirement. |
| `GET, POST /tapdb/api/dag-views` | List/create independent view definitions. |
| `GET, PUT, DELETE /tapdb/api/dag-views/{euid}` | Read, guarded edit or native soft retirement. |
| `POST .../{euid}/variants` | Create an independently owned variant of a query or view. |
| `GET .../{euid}/revisions/{revision}` | Native recorded revision. |
| `PUT /tapdb/api/dag-views/{euid}/query` | Revision-guarded lineage binding to the selected query. |
| `POST /tapdb/api/saved-queries/{euid}/run` | Execute a registered read-only query at the expected revision. |
| `POST /tapdb/api/dag-views/{euid}/run` | Execute the bound query with explicit view and query revisions. |

Definitions use native generic objects and lineage, not a separate table or
JSON relationship store. `tapdb.saved-query-definition/v1` selects a registered
executor, never arbitrary SQL. Bloom registers `bloom.labware/v2` with explicit
root/depth/maximum nodes and empty execution parameters.

`tapdb.dag-view-definition/v2` independently saves layout, content mode, lane
order/visibility, group/node display offsets, hidden objects/edges/relationship
types, viewport, labels and replay preferences. Selectors refer to actual native
identities; they do not assert containment or replace physical geometry. Query
bindings and variants are authoritative lineage. Old view v1 revisions remain
readable, but execution requires an explicit complete v2 definition.

Tenant members can read/run shared definitions. Creators and administrators can
edit them; members can create their own variants. Native administration remains
admin-only outside the saved-definition API families. Delegated `internal_ro`
credentials may GET and execute the specific saved-query/view POST `/run` routes;
they cannot create or edit definitions. Execution uses a native read-only,
repeatable-read transaction. Credentials are never stored in query/view JSON.

## Identity and preferences

The following are native tenant-authorized application APIs:

| Path family | Methods and scope |
| --- | --- |
| `/api/v1/auth/me` | GET current verified principal, tenant, roles, permissions and credential context. |
| `/api/v1/me/preferences` | GET/PUT authenticated preferences through the explicitly configured Dayhoff broker. |
| `/api/v1/user-tokens` | GET/POST current principal's permitted native credentials; DELETE `/{token_id}` requires revision/reason; GET `/{token_id}/usage` reports native mutation audit. |
| `/api/v1/admin/appointments/{action}` | POST [designation, first-owner acceptance or later appointment](native-auth.md#establish-the-first-owner) with a one-use signed human approval. |
| `/api/v1/admin/identities` | POST administrator-attributed identity provisioning. |
| `/api/v1/admin/graph-readers/kahlo` | GET the [registered tenant reader](native-auth.md#kahlo-tenant-graph-reader) as a native administrator. |
| `/api/v1/admin/groups` | GET groups; GET/POST `/{group_code}/members`; DELETE member with expected revision. |
| `/api/v1/admin/user-tokens` | Administrator GET/POST, revision-guarded revocation and native mutation-audit usage. |

Token issuance returns the secret once; persistent state retains its hash and
native owner relationship. Read calls do not manufacture per-request usage
objects. A credential cannot regain privileges excluded by its scope cap.

## Printing

Read `GET /api/v1/printing/status` for the configured provider and its
`dispatch_enabled` flag. The form at **Lab actions → Submit a label request**
uses this response. Both modes require write access and a valid, authorized
Bloom `euid` for `POST /api/v1/printing/jobs`. The request can include `copies`,
`request_id` and `label_fields` with `alt_a` through `alt_f`.

- **Accept-only** returns `dispatched: false` and `queued: false`. No discovery
  or remote submission takes place.
- **Zebra Day** requires `lab`, `printer_euid` and `label_zpl_style`. Use the
  published `/api/v1/printing/labs`, `/api/v1/printing/printers?lab=...` and
  `/api/v1/printing/label-profiles` endpoints. Bloom returns the provider response.
  A provider failure remains an error. It never switches to accept-only.

## Native DAG and operational surfaces

`GET /obs_services` advertises `GET /obs_documentation` to Kahlo. Both
require the same authenticated operator or service token. The
`dayhoff.documentation.v1` response contains only the release's selected
guides and glossary. It conveys no access to laboratory records.

The records engine reads `target.execution` once per process. Set one
process, four workers and a total pool of four with zero overflow. The
embedded graph uses a separate `admin.db_pool_size` of four and
`admin.db_max_overflow` of zero. Restart Bloom after changing a binding.
Actor attribution is attached to each transaction.

Native federation uses the advertised `dag:v2` contract:

- `GET /api/dag/manifest`
- `GET /api/dag/v2/object/{euid}`
- `GET /api/dag/v2/data`
- `GET /api/dag/v2/search`
- `GET /api/dag/combined/v1/capabilities`
- `POST /api/dag/combined/v1/search` for read-only searches

The application requires a successful native mount and advertisement at startup.
The native API is bounded to depth 12, 2,000 nodes and search pages of 100.
A native `blm_` credential with `NATIVE_DAG_READER` permits federation within
the configured service scope. To narrow that credential to its verified
tenant, send `X-DAYLILY-Tenant-ID` with the exact UUID on each of the first four
GETs. See [explicit tenant reads](native-auth.md#explicit-tenant-reads).
The data endpoint takes `start_euid`, `depth` and `max_nodes`. Search accepts
native filters, `limit` and `cursor`. For an exact external object use
`record_type=instance`, `external_service_id`, `external_object_euid` and
`external_euid_spec_version`. The returned source and its matched assertion
belong to the authenticated tenant. The dedicated `KAHLO_DAG_READER` credential
allows only the first four GETs in the enrolled tenant. The
[enrollment and recovery procedure](native-auth.md#kahlo-tenant-graph-reader)
covers the operator APIs and CLI. Neither service grant conveys a browser session.

Browser tenant readers use `/api/v1/labware/graph` with its explicit tenant,
domain and issuer authorization. They cannot use the canonical native surface
to read across the runtime tenant allowance. The old `bloom_dag_` hash credential
and its configuration are removed. Missing or failed contracts do not authorize
a legacy graph route, credential fallback or cross-tenant alias. Native principal,
receipt and history permissions remain in effect.

Health surfaces include `/health`, `/health/live`, `/health/ready`,
`/health/metrics`, `/healthz` and `/readyz`. Authenticated observability includes
`/obs_services`, `/api_health`, `/endpoint_health`, `/db_health`, `/my_health`,
`/auth_health` and `/api/anomalies`. Operational health is not a workflow,
preservation or user-acceptance receipt.

### Anomaly inventory

Authenticated `GET /api/anomalies` and `GET /api/anomalies/{anomaly_id}` use
the same v3 service identity and deployment environment as `GET /obs_services`.
Each native read is scoped to the caller’s tenant, domain and deployment issuer.
The observation and projection timestamps describe the completed inventory or
detail read, including an empty list. Each item retains its issued ID, original
`recorded_environment`, `first_seen_at` and `last_seen_at`. A historical runtime
mode remains visible in `recorded_environment` without rewriting the source record.

`count` is the returned page size. A nonzero offset or additional results make
`partial` true. Only a page with `has_more=false` and `partial=false` represents
the full inventory. The service never treats an event’s age as the age of the
inventory.

## Errors, retirement and removed routes

Published request validation reports 422. Business operation errors use 400 for
invalid operations, 401/403 for authentication/authorization, 404 for absent
records and 409 for native revision conflicts. Do not automatically rerun a
write after an ambiguous transport outcome. A known operation key can recover
its recorded receipt through the explicit read API when reconciliation is
needed; successful owning responses require no duplicate confirmation read.

The active v1 router no longer mounts legacy objects/containers/content/equipment,
subjects, generic lineage mutation, object-creation, execution/batch/async,
search-v2, tracking, external-specimen, Atlas/beta-lab bridge or old graph API
families. The old `/api/v1/lab-actions/*` batch wizard routes, spreadsheet import,
run-set sample sheets, plate mapping CSV and `/print-euids` are replaced by the
explicit contracts above, not kept as aliases. GUI helper APIs such as
`/api/graph/*`, `/api/object/{euid}` and `/api/lineage` are also retired. See the
exact [retired UI route table](gui.md#retired-ui-and-helper-routes).

Native soft retirement preserves identities, lineage and history. New catalog
versions do not mutate old template meanings or migrate previous deployments.


The observability contract suite reads the shared health schemas from
`DAYHOFF_OBSERVABILITY_SCHEMA_DIR`. Set this to the absolute directory
containing the selected Dayhoff release’s observability contracts.
