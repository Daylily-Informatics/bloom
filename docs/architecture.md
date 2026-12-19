# Bloom architecture

Bloom owns laboratory material, holders and their provenance. The `vlfg-7`
application is a focused FastAPI service over native TapDB objects, lineage,
identity, authorization, revisions, history and external references. The [package metadata](../pyproject.toml)
supplies the current dependency versions. Git supplies the package version.
The public source includes no installation credentials or tenant assignments.

Bloom reads an owner snapshot in one tenant-scoped `REPEATABLE READ`
transaction. The objects and their lineage must describe the same database
state. TapDB's independent batch reader opens a separate transaction per
selector, so Bloom keeps the snapshot and write-related locks on the request
session.

## Request and ownership boundaries

```mermaid
flowchart TB
    Browser[Authenticated browser] --> Pages[HTML page shells]
    Browser --> API[Published Bloom API]
    Caller[Authorized service caller] --> API
    Pages --> UI[OpenAPI and catalog-driven UI]
    UI --> API
    API --> Scope[Verified attribution and explicit tenant]
    Scope --> Labware[Native labware operations]
    Labware --> TapDB[TapDB object factory, lineage, revisions and history]
    TapDB --> DB[Configured Aurora/PostgreSQL target]
    API --> Projection[Read-only owner labware projection]
    Projection --> Viewer[Bloom viewer]
    Projection --> Kahlo[Kahlo read-only consumer]
    Browser --> Saved[Native saved-query and view APIs]
    Saved --> TapDB
    API --> Print[Replaceable Bloom print provider]
    Print --> Accepted[Accept-only acknowledgement]
    Print --> Zebra[Zebra Day when dispatch is enabled]
```

Page routes render HTML. Business writes occur only through the published API;
the renderer cannot create a physical relationship by dragging an object. The
same operations serve integrations and browser forms. Native administrative
routes have separate authorization from reader-facing business and saved-view
APIs.

| Owner | Responsibility |
| --- | --- |
| Bloom | Typed physical labware/material records, operation receipts, local provenance, QC/index/pool/run associations and owner projections. |
| TapDB | Generic typed models and casting, factory/template authoring, EUID allocation, native lineage, revision/history, external references, identity claims and infrastructure messaging. |
| Cognito/Dayhoff login | Verified authentication and explicit browser/service identity context. |
| Dayhoff | Deployment configuration, selected-service orchestration, network exposure and runtime credentials. |
| Atlas | Orders, accession context and customer-facing ownership. It references actual Bloom tubes/materials through the published contract. |
| Kahlo | Read-only source consumption and federation, plus Kahlo-owned saved queries and independent presentations. |
| OWY | Sequencing dataset transfer observations and registration intent. |
| Ursa | Analysis/job/controller identity and execution decisions. |
| Dewey | Durable artifact and storage-registration identity. |
| Print provider | The configured provider either acknowledges a request locally or sends the job to Zebra Day. The response identifies the outcome. |

Cross-service relationships use canonical typed external-reference objects plus
native assertion lineage. Copied service IDs/EUIDs are not an alternate graph.
The owner snapshot/provenance endpoints expose actual Bloom records; callers
must not recreate missing old identities against a new deployment implicitly.

## Typed physical model

The [active catalog](../config/tapdb_templates/bloom) stores versioned templates.
A new definition keeps the existing meanings and identity bindings of older records.
Retired examples are outside the seed tree.

The operator supplies the registered site, owner, tenant scope and issuance profile.
The [local test profile](../tests/support/meridian/issuance_profile.json) shows
the eight role selectors in an isolated test domain. The producer remains
`bloom`. TapDB assigns BX to templates, BE to lineage and BG to audit and
general records. Container selectors can choose BC, BT, BP, BR or BW.
Bloom resolves type from template coordinates and mapped classes. The
tenant UUID determines business scope. Existing identities keep their
original spelling, declared version and allocation history.

- Plates contain permanent well objects with recorded row/column addresses.
- Assigned racks contain permanent single-occupant slots with recorded addresses.
- An unassigned rack contains one permanent multiple-occupant slot with null position.
- A material portion has one direct lifetime owning holder and may have multiple biological inputs.
- Whole-tube movement retains tube/material identities and records placement changes.
- Material transfer creates a new portion and distinct material/container provenance.
- QC results reference both measured well and portion; index associations connect both reagent/library wells and their portions.
- Pools, flowcells, runs and instruments are typed objects linked through native lineage.
- Worksets organize members without asserting biological derivation or physical containment.

**Why dated lineage matters at the bench.** One pool can load a flowcell, gain
three libraries in the same tube, then load a second flowcell. The source pool
keeps its identity. Each flowcell still has a different answer to “which
libraries were loaded?” The [two-flowcell example](labware-api.md#one-pool-two-flowcells-two-correct-member-lists)
shows how a simple routine and an unusual physical operation coexist.

```mermaid
flowchart RL
    New[New portion] -->|DERIVED_FROM| Parent[Input portion]
    New -->|HOLDS_MATERIAL| Well[Permanent well]
    Well -->|contains| Plate[Plate]
    Well -->|transfer source| Tube[Tube]
    Parent -->|HOLDS_MATERIAL| Tube
    Tube -->|active rack_placement| Slot[Current permanent slot]
    Tube -. historical rack_placement .-> Old[Previous permanent slot]
    Slot -->|contains| Rack[Rack]
```

Both viewers use **child → parent** provenance arrows. The native lineage
columns retain their declared parent/child orientation. Explicit process or
impact diagrams may use input → output arrows, but must label that purpose.
Each lineage is a first-class native record with its own EUID and revision;
relationship history and messaging can refer to the assertion itself rather
than inferring a connection from copied node metadata.

## Authentication and native transactions

Verified authentication supplies canonical issuer, subject and a nonzero tenant
UUID. A persisted native principal and current authorization-membership edges
supply the roles. Browser sessions retain the verified tenant/principal binding;
API credentials link natively to their owner and cap effective privileges. Login
never creates a tenant or authorizes a user from their email address alone.

`database_session` accepts verified native `Attribution` and an explicit UUID.
It requires that tenant in the configured finite allowance, opens the native
runtime-role connection, and installs the existing native transaction context.
Business services also constrain tenant, domain and issuer. A canonical global
external identity is reachable only through a tenant-authorized assertion;
other global business objects are not admitted.

Transactions use `REPEATABLE READ`. Domain operations explicitly commit their
native receipt and changes; teardown only closes/rolls back unfinished work.
The old `BLOOMdb3` adapter, custom polymorphic compatibility layers and GUI-side
mutation engines are not the current request path.

A lab operation uses the native command identity service with its operation key.
The exact repeated command returns the recorded result; a changed command under
the same key conflicts. Revision-guarded edits use native expected revisions and
correction reasons. The application does not add a parallel history table,
identity allocator or write-reconciliation store.

## Projection, playback and persistence

`LabwareProjection` builds `bloom.labware/v2` from authorized native objects and
lineage within the native snapshot boundary. Geometry lives in parent
`properties.geometry`; fixed children carry `properties.position`. The same
read-only projection supplies both viewers.

The plate/rack header is its one real node; the grid is presentation decoration.
It contains the actual fixed positions, including empty ones. Active placement
controls where a tube is drawn. Historical edges retain their original slot
endpoints. Missing geometry/history is explained instead of synthesized.

Playback groups recorded relationship changes only by their actual operation
attribution. Native audit revisions close earlier placements; object modification
times never substitute for edge history. Each event keeps its precise recorded
time. Object descriptive fields are explicitly the current native revision,
not a fabricated reconstruction of every historical property.

The viewer supports full-width resizing, grouped containment dragging,
independent material offsets in parallel lanes, click details, pulsed ancestor/
descendant tracing, forward rates of 0.2×/0.5×/1×/2×/5× and optional fit-on-step.
Local movement changes display coordinates, not fixed positions or ownership.

Saved queries and independent views are native generic objects with native
lineage bindings/variants. Query definitions select registered read-only
executors; arbitrary SQL and stored credentials are not accepted. View v2 JSON
contains presentation-only selectors, lanes, offsets, visibility, viewport and
replay preferences. It cannot assert replacement relationships or geometry.
Creator/admin revision guards govern edits; tenant readers may run shared
queries and make their own variants. Read-only delegated credentials can use
the explicitly read-only saved execution routes.

Kahlo's Bloom labware read requires an explicit credential tenant matching the
returned projection. Its native federated DAG contract remains a separate
configured source read boundary. No cross-service tenant alias is inferred.
Kahlo owns its own federated saved definitions and never writes Bloom business
records through this viewer.

## Application composition and configuration

The app factory mounts the versioned labware/auth/printing APIs, current GUI
page shells, health/observability, static assets, native DAG v2 and the embedded
TapDB app. Native DAG mounting and its advertised contract are required at
startup. Native administration is restricted to admins; the saved-definition
API routes admit authorized readers under their native ownership rules.

Every deployment supplies `BLOOM_DEPLOYMENT_CODE`, an absolute
`BLOOM_CONFIG_PATH`, explicit config root, the native TapDB config and registry
paths, physical database/schema, domain/issuer/profile, finite tenant allowance,
auth/network settings and storage paths. The runtime does not discover another
service target after a failure.

`bloom config apply --input /absolute/path/to/prepared.yaml` installs a complete
explicitly supplied configuration at the selected destination. An existing
file requires `--replace-existing`. This command validates the supplied content
and installs it; it does not merge deployments, discover identities, seed a
database or restart a running service.

Container startup initializes the explicit Bloom/native CLI contexts and
requires the already prepared schema/templates. Native operator preparation is
separate: schema application, insert-only template seed, runtime-role bootstrap
and receipt-based scope binding have their own published commands and
permissions. `bloom db build --target local` is limited to a declared local
configuration and does not provision Aurora. Operator failures retain their
native return status; there is no raw-SQL or guessed-config fallback.

## Retired implementation and delivery boundary

The active service no longer includes the queue/workflow engine, generic object
CRUD wrappers, custom ORM adapter, old Atlas/beta-lab bridge, legacy graph helper
routes or spreadsheet action wizard. The removed UI/API surfaces are enumerated
in [GUI](gui.md) and [APIs](apis.md). Historical catalogs, release evidence and
old deployment data remain distinct from the fresh model.

Native soft retirement preserves history and lineage. A fresh deployment does
not imply deleting or rewriting the old database/container, migrating copied
identities, or accepting old references as new records. Final tagged image
builds and selected-service cutover are separate authorized deployment work.

See [sequencing outputs and transfers](sequence-transfers.md) for run identity, OWY reporting and Dewey revision bindings.
