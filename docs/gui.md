# Bloom browser workspace

The fresh Bloom GUI is an API-driven labware workspace. Page handlers render
HTML; every business mutation and print request uses a published API. Object
identity, permissions, relationships, revisions and operation receipts are
native TapDB records. The screen does not infer relationships from copied EUIDs.

## Current pages

| Page | Route | Behavior |
| --- | --- | --- |
| Dashboard | `/` | Exact EUID lookup, persisted catalog, exact-template instance lookup, and plate/rack position plus occupant lookup. |
| Bench queues | `/bench` | Browse eligible work and inspect the recorded claims and owner receipts. |
| Lab actions | `/lab-actions` | Published-schema forms for creation, fills, transfers, placement, QC, indexing, runs, worksets, references, corrections and printing. |
| Object reader | `/objects/{euid}` | Authorized native template, instance or lineage detail, current revision, properties and actual edge endpoints. |
| Labware DAG | `/dindex2` | Shared owner projection, physical geometry, provenance playback, grouping, lanes, tracing and saved definitions. |
| Saved queries and views | `/dindex2#labware-saved` | Independently persisted query and view controls through `/tapdb/api`. |
| Help | `/help` | Current labware, provenance, persistence and printing behavior. |
| Native administration | `/tapdb/` | Native template/object/history administration for Bloom administrators. |
| Interactive API | `/docs` | Published API documentation; the schema is `/openapi.json`. |

The dashboard does not substitute zero counts for unavailable data. Catalog and
lookup errors are shown directly. Template selection uses exact
category/type/subtype/version coordinates; reads never create missing objects
or positions. Unassigned rack lookup omits both row and column and returns its
single permanent multiple-occupant slot.

## Identity and access

Login uses the configured Cognito or Dayhoff broker flow. Authentication routes
remain `/login`, `/auth/login`, `/auth/callback`, `/auth/daylily/callback`,
`/oauth_callback`, `/auth/error`, `/auth/logout` and `/logout`, with the methods
implemented by the auth router. Callback and public owner URLs come from explicit
service configuration.

Verified tenant identity and native group membership determine authorization;
see [Native tenant authentication](native-auth.md). A browser session never
creates its own tenant, principal or grant. Current role effects are:

| Role | Browser capability |
| --- | --- |
| `READ_ONLY` | Read authorized records, use the DAG and playback, and use tenant-shared saved query/view controls. |
| `READ_WRITE` | The reader capabilities plus business operations and print submission through the write APIs. |
| `ADMIN` | The preceding capabilities plus native administration and permitted identity management. |

Saved definitions have their own creator/admin editing rules. A reader may make
an independently owned variant; reading a graph does not confer permission to
edit its source objects. Native administration is restricted separately from
the native saved-query, DAG-view and executor API routes. Object links from the
DAG point to the reader-accessible `/objects/{euid}`, not the administration UI.
A canonical global reference is readable only through an authorized tenant's
source assertion; global business objects are not generally exposed.

Theme choices continue through the published `/api/v1/me/preferences` API. The
shared help affordance displays actual API routes, not undeclared CLI commands.

## Forms and operation results

The lab-action page reads the published OpenAPI request schemas and the active
persisted catalog. Required fields, choices, nested records and property JSON
come from those contracts. It displays the actual endpoint and JSON request
before submission and retains the submitted request with the owning response.
No server-side GUI route performs a separate business write.

Bench requests carry an operation key. An explicit **New operation** starts a
new request identity; the native command/receipt service owns repeat behavior.
Property correction requires the returned revision and a reason. Rack movement
requires the current placement edge or explicit null. Buttons that load those
inputs are user-requested reads, not post-write verification.

The label request form displays the configured provider’s status. When dispatch is
enabled it lists the available labs, printers and label profiles. The accept-only
provider skips discovery and reports that nothing was sent or queued.
See [Label requests](../bloom_lims/docs/printer_config.md).

## DAG and saved presentation

`/dindex2` loads `GET /api/v1/labware/graph` with a persisted root, depth 0–12 and
up to 2,000 objects. Its owner origin comes from the explicit Bloom public URL.
The default pane spans the page width with controls below; dragging its lower
right corner resizes it.

The grid header is the one real plate/rack object. Permanent wells and rack
slots retain their geometry; earlier tube placements point to their actual old
slots. Active containment moves as a display group when its top-level header is
dragged. Parallel mode gives materials a separate lane and independent display
offsets. Those gestures do not move physical material.

Arrows point child → parent. Double-click pulses both ancestor and descendant
traces; selecting a node or edge shows its real EUID and owning-service link.
Playback is available to authorized readers and follows recorded relationship
changes, grouped by actual operation attribution. Realtime, half/fifth speed
and double/quintuple speed all advance forward. Fit-on-step keeps additions in
view; missing history is reported explicitly.

Queries select records. Independent native view v2 definitions save layout,
lanes, group/node offsets, visibility, viewport and replay preferences. Local
presentation changes persist only through explicit save actions. The complete
contract is in [Labware projection and saved presentation](labware_layout.md).

## Retired UI and helper routes

The fresh application does not mount the old operations router or graph-helper
handlers. These routes have no compatibility aliases or redirects in the new
workspace; old links do not migrate data or identities.

| Removed surface | Retired routes | Current capability |
| --- | --- | --- |
| Alternate home aliases | `/index2`, `/lims` | `/` |
| Legacy search and bulk upload | `/search`, `/bulk_create_containers` | Exact dashboard lookups; explicit API operations. Spreadsheet import is not a current feature. |
| Separate creation wizards | `/create_object`, `/create_from_template`, `/container-actions` | `/lab-actions` |
| Equipment/reagent/control inventory pages | `/equipment`, `/equipment_overview`, `/reagents`, `/reagent_overview`, `/controls`, `/control_overview` | Exact catalog/template lookup and reader object pages. |
| Queue/workflow pages | `/queue_details`; obsolete workflow templates | Worksets are organizational records; no workflow engine or queue execution UI. |
| Old object, plate and audit pages | `/euid_details`, `/plate_visualization`, `/plate_carosel2`, `/vertical_exp`, `/get_related_plates`, `/object_templates_summary`, `/database_statistics`, `/bloom_schema_report`, `/user_audit_logs` | Object reader, labware DAG, catalog, and authorized native administration/history. |
| Old user/admin screens | `/user_home`, `/admin`, `/admin/metrics`, `/admin/observability`, `/admin/anomalies`, `/admin/anomalies/{anomaly_id}` | Verified native identity APIs and authorized native administration. |
| Old graph helpers | `/dagg`, `/api/graph/data`, `/api/object/{euid}`, `/api/graph/external`, `/api/graph/external/object`, `/get_node_info`, `/get_node_property` | Owner labware projection and object APIs; native DAG v2 remains a separate consumer contract. |
| GUI mutations and generic action dispatch | `/ui/actions/execute`, `/api/lineage`, `DELETE /api/object/{euid}`, `/delete_by_euid`, `/update_object_name`, `/update_obj_json_addl_properties`, `/save_json_addl_key`, `/generic_templates`, `/query_by_euids` | Published typed lab-action APIs and native administration operations. |
| Old GUI preference and cost helpers | `/update_preference`, `/update_accordion_state`, `/set_filter`, `/calculate_cogs_children`, `/calculate_cogs_parents` | Published preferences API; no replacement cost-calculation UI. |

The associated retired templates, graph/action scripts and upload sample files
are removed from the active UI assets. The current login page, shared styling,
favicon, Cytoscape dependency, labware renderer and saved-definition client stay
in place. Dated release/deployment ledgers describe historical states; they are
not claims that removed routes still exist or that the fresh source is deployed.
