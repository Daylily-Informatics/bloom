# Ordered workflows and shared stock evidence

Bloom owns physical records. Atlas supplies the signed Test and contribution.
Ekman owns the published workflow, its Plan and its decisions. A link records
what was used. Only the owner of an action can authorize it.

All routes below are private. Use a credential from the intended Bloom tenant.
A native Bloom API credential travels as a bearer token. Each write uses the
existing labware command fields `operation_key`, `operation` and, when applicable,
`workset_euid`. Replay the same command with the same key for its receipt.
A conflict requires reconciliation against the recorded state.

## Accept an ordered contribution

* The configured Atlas verification or Plan integration writes
  `POST /api/v1/lab-actions/labware/bench/verified-picks`. Include
  `method` with the exact `key` and `revision` selected for this contribution.
  The signed publication is retained by Bloom and carried forward through
  lineage. Bench item reads expose `method` and `signed_review_publication_euid`.
* After the operator requests a start, the Atlas Plan integration calls
  `POST /api/v1/lab-actions/labware/bench/plan-adoptions`. For a versioned
  workflow, supply `intent_euid`, the actual Ekman Plan EUID as `plan_id`
  and the full `workflow_plan` reference. Every active pick needs a signed
  method revision. A later adoption cannot change this binding.
* A Plan reference has `service=ekman`, `object_kind=plan`, the owning
  `tenant_id`, `euid`, `target_euid_spec_version`, and `revision` equal
  to the published workflow revision EUID. The Plan has its own identity.
  Previously issued instance identifiers remain attached to their history.

## Record a signed hold

Atlas records a hold with `POST /api/v1/lab-actions/labware/bench/held-portions`
through the same authorized integration as verified picks. Send the signed
Test and review references, original holder and portion, platform obligations,
pinned method, disposition identity, specification version and revision.
Reuse the same idempotency key on retry. Retain the returned operation receipt.
A hold associates existing evidence with the Test without creating a pick or
committing capacity. A selected contribution cannot also be a reserve.

For a reserve, include `reserve_portion_euid` in the evidence query below.
The response contains the signed disposition and hold receipt, the portion
revision and its current owner measurements. A missing hold in this Test and
platform scope is an error. Unknown evidence remains unresolved.

## Record and read recovery evidence

| Operation | Authority | Required information |
| --- | --- | --- |
| `POST /api/v1/lab-actions/labware/bench/run-chronology` | Configured OWY registrar with write permission | Registered `observed_run_euid`, actual `sequenced_at` with timezone and Dewey `evidence` |
| `POST /api/v1/lab-actions/labware/bench/library-viability` | Authenticated human operator with write permission | `library_euid`, `observed_run_euid`, `observed_receipt_euid`, `chronology_receipt_euid`, `assessed_at` with timezone, `method` with key and revision, `state` and Dewey `evidence` |
| `GET /api/v1/labware/bench/recovery-evidence` | Configured Atlas Plan integration with read permission | Query by `atlas_test_tenant_id`, `atlas_test_euid`, original `source_material_euid`, and one ordered `platform` from `ILMN`, `ONT`, `ULTIMA` |

The chronology and viability writes require `expected_previous_receipt_euid`. Send null for the first
statement, then the current receipt EUID when correcting it. Each Dewey reference
specifies `target_euid`, `target_euid_spec_version`, `target_tenant_id`,
`object_kind` and `revision`. An assessment belongs to one attributed
membership and chronology receipt. A replacement chronology or membership
requires a new assessment. Earlier statements remain in history.

The read returns these fields.

* `status` is `resolved` only for a unique most recent observed membership.
  `no_sequenced_library`, `chronology_unknown`, `ambiguous` and `unresolved`
  leave `selected` null. Missing timestamps never sort behind known ones.
  `unresolved` lists evidence gaps.
* `candidates` and `selected` carry the physical library, source portion,
  preparation receipt, observed membership, registered run, method and time.
  The `chronology` and `viability.receipt` fields are typed owner references
  when those receipts exist. A planned run or historical replay cannot
  establish current observed membership.
* A resolved identity can have `viability.state` of `unknown` or `pending`.
  Only an explicit operator statement yields `usable`, `unusable` or
  `exhausted` for the library. An older usable library cannot displace a
  more recent one.
* `retained` reports each distinct current source portion and its native
  measurement, QC, holder and reservation evidence. A positive measured
  quantity with a passing decision and custody supports `usable`. A recorded
  zero supports `exhausted`. Failure or disposal supports `unusable`.
  Incomplete evidence leaves `unknown`.

This read never reserves stock, submits a request, overrides a decision,
changes a customer obligation or proves delivery.

### Trace a recorded contribution

The response's `workflow_plan` is the typed Plan reference on the
adoption receipt, or null if no versioned workflow was adopted.
Each candidate is available independently of any viability decision.
It includes `observed_receipt` of kind `pool-reconciliation`, `observed_key`,
`scope_key`, `scope_receipt_euid`, `carrier_euid`, member `dataset` and
`registration`. The latter identifies the registered `observed_run_euid`,
`platform`, `dataset_uri`, physical `dataset_revision` and registration receipt.
`owy_state_status` is `registered` when the owner supplied `owy_state`, or
`awaiting_owy_state` while absent. Dataset registration and workflow
completion are different events. Follow the arrows from a child to its
recorded parents to reconstruct provenance. The edge names are native.

```mermaid
flowchart RL
  I[Signed bench item] -->|pooling_requested_for_bench_item| D[Plan demand]
  C[Composition receipt] -->|fulfilled_by_pool_composition| D
  C -->|library_contribution| L[Library]
  C -->|admitted_pool_proposal| P[Proposal]
  C -->|authorized_pool_commit| A[Decision]
  B[Pool] -->|contributes_to_pool| C
  S[Frozen scope] -->|eligibility_of_frozen_pool| C
  S -->|planned_scope_pool| B
```

Use `pool_contributions` to find the actual fills for this candidate.
Each entry identifies a source well and `membership_edge_euid`, pool and
revision, purpose, request kind, typed `demand`, `composition`, `proposal`,
`decision`, and the authorized `workflow_action` when present. Bloom receipt
references carry the owner tenant, EUID specification and integer record
revision. Membership requires the signed item, fulfilled demand, actual
library contribution and the same pool revision and approval in the frozen
scope. A proposed selection, a standalone draw or another Test's demand
cannot supply those links. An empty array gives no such evidence.

In the Bench pooling panel, **Proposed amount** belongs to the selection
on `POST /api/v1/labware/pools/preview` and
`POST /api/v1/lab-actions/labware/pools/proposals`. Supply optional
`proposed_amounts` keyed by selected source well EUID. An amount carries
`value`, `unit` (`ng` or `uL`), `method` and `method_revision`. Editing
the proposal changes its binding. **Observed amount** is an independent
optional `actual_amounts` map on
`POST /api/v1/lab-actions/labware/pools/compose`. The physical contribution
and its membership edge retain both statements. Omitted observations remain
unknown even when a proposed amount exists. A recorded zero remains zero.

## Register an authorized supplemental demand

Only the Atlas Plan integration can submit a supplemental request against
a library owned by an adopted workflow. It uses the existing
`POST /api/v1/lab-actions/labware/bench/pooling-demands` contract. Alongside
the native request, supply the issued `workflow_action` reference with
`service=ekman`, `object_kind=action`, `tenant_id`, `euid`,
`target_euid_spec_version` and binding `revision` equal to the string `1`.
The `work_key` is `workflow-action:{tenant_id}:{euid}` using the action
tenant and identifier. One action can produce one demand receipt.

Bloom needs the registered private HTTPS origin in
`BLOOM_EKMAN_WORKFLOW_ORIGIN` and the absolute path to its dedicated
consumer token in `BLOOM_EKMAN_WORKFLOW_TOKEN_FILE`. Enroll the `bloom`
consumer at Ekman. These inputs apply only to workflow actions.

Bloom reads the exact action at `GET /api/v2/workflows/inbox/{action_euid}`
as the registered owner. Its `bloom.supplemental-demand` binding requires
a `REQUEST` decision for this Plan, Test, platform, library, chronology and
viability receipt. The receipt retains the decision basis as `forecast` or
`measured`. A shared pool does not confer a linked Test’s authorization.

After committing the request, Bloom reports the issued demand receipt to
`POST /api/v2/workflows/inbox/{action_euid}` using the same operation ID
on every delivery. A `workflow_acknowledgement.status` of `pending` leaves
the Bloom demand recorded. Resolve the reported issue and replay the same
request to deliver the existing receipt. A completed acknowledgement means
that a demand was registered. Actual contributions and draws retain their
own separate owner receipts.

## Share a preparation across ordered Tests

```mermaid
flowchart LR
  P[Preparation receipt] -->|operation_output| S[Bloom stock plate]
  S -->|prepared_by_plan| R[Ekman Plan reference]
  A[Assignment receipt] -->|operation_output| U[Use receipt]
  U -->|consumed_stock_plate| S
  U -->|consumed_stock_well| W[Well]
  U -->|indexed_library| L[Library]
  U -->|indexed_for_fulfillment| F[Bloom fulfillment]
  F -->|bench_test| T[Atlas Test reference]
  F -->|bench_workflow_plan| C[Consumer Plan reference]
```

1. Use `POST /api/v1/lab-actions/labware/index-stock/copies` with write
   permission. Include the independent `preparation_plan` reference when
   creating workflow stock. No Test is needed. Return `plates[].stock` to
   Ekman as the completion evidence. Each plate is one physical object.
2. An authorized assignment through
   `POST /api/v1/lab-actions/labware/index-stock/assignments` returns
   `assignments[].shared_use` for workflow stock. Each actual assignment
   has a distinct use receipt even in a batch. Bloom derives the consumer
   from the signed library work. The client cannot choose a different Test.
3. Read `GET /api/v1/labware/index-stock/uses/{euid}` with `bloom:read`
   in the stock tenant, using the issued use EUID. The response carries
   `stock`, `use`, `preparation_plan`, `consumer_plan`, `consumer_plan_id`,
   `test` with `tenant_id` and `euid`, `library_euid`, `stock_well_euid`,
   `preparation_receipt_euid` and `assignment_receipt_euid`.
   The Bloom object kinds are `index-stock-plate` and `stock-use`.
   Their revision pins are the preparation and assignment receipt EUIDs,
   respectively. Supply the two references to Ekman in that order.

The preparation count comes from the original plate and preparation receipt.
The use count comes from the individual use receipts. Each consumer keeps
its own Test, Plan and decisions.


## Retained portion evidence

The recovery evidence API returns `qc_receipt` and `measurement_receipt` on
each retained portion. Each reference carries its owner, kind, tenant,
issued identifier, specification version and current revision. An absent
record has no reference. A reserved portion can be usable while
`available` is false. This read makes no reservation and cannot authorize
a substitution. The purchasing service must apply the signed terms and
submit a separate owner command. An unresolved or ambiguous result stays
open for evidence.

## Ordered evidence for review

Each observed candidate includes a typed `library` reference alongside
`observed_receipt` and the matching `pool_contributions`. Use the actual
composition for that member and the original revision when citing an
observation. A later use of the same library has its own composition.
