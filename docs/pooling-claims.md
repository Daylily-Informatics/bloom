# Pooling claims and physical ownership

A queue entry records a request for work. Several requests can name the same
library. A proposal can include a portion that another operator has reserved.
Bloom checks the right to use it when the operator claims it or records the
physical action. The same rules apply to staff, automation and repeat attempts
by one person.

## Working from the queue

1. **Review the request.** Look at the request state, source location and
   reservation status separately. An available request can have a library
   already reserved for another activity.
2. **Choose the work.** *Claim library* reserves that portion using the same
   allocation as a bench item. *Claim draw* holds a resequencing request for
   use with an existing pool. The draw action identifies the actual pool,
   revision, tube, run and carrier. The original portions remain independent.
3. **Record the observation.** Select the claimed request for the action.
   The picker carries its original claim receipt. An operator can record one
   contribution serving several requests together when their source and
   purpose match. The action produces a single contribution and records each
   fulfilled request. Separate portions may be worked independently.
4. **Correct a selection before use.** The owner can release the exact claim,
   review the current request and make a new claim. Removing a selection from
   a draft leaves its reservation in place.

An unclaimed observation can still be recorded through the regular operation
when its sources are free. Reserving work grants no new approval, eligibility,
inventory or decision authority. A generic transfer cannot consume a pooling
claim. Existing permissions and proposal requirements continue to apply.

## Service contract

Use the authenticated tenant and the same audience throughout. A pilot exercise
requires `work_scope=pilot-exercise` and the nominated `pilot_workset_euid`.
Supply the corresponding `workset_euid` on writes. Every write includes the
standard `operation` and `operation_key`.

| Action | Bloom API | Input or result |
| --- | --- | --- |
| Review the queue | `GET /api/v1/labware/bench/pooling-queue` | Filter by platform, request kind and state. Follow `next_cursor` for another page. |
| Review one request | `GET /api/v1/labware/bench/pooling-demands/{euid}` | Inspect `state`, `readiness`, `reservation_status`, `claim`, `claim_owned_by_me` and `fulfillment`. |
| Reserve a portion | `POST /api/v1/lab-actions/labware/bench/pooling-demands/{euid}/claims` | Send `claim_kind=library`. The claim includes the allocation and library EUIDs. |
| Claim an existing pool draw | `POST /api/v1/lab-actions/labware/bench/pooling-demands/{euid}/claims` | Send `claim_kind=existing_pool` for a resequencing request. This holds the request only. |
| Release | `POST /api/v1/lab-actions/labware/bench/pooling-demands/{euid}/releases` | Send `claim_euid` from `claim.operation_receipt_euid`. |
| Save Plan selections | `POST /api/v1/lab-actions/labware/bench/plan-contexts/{euid}/selections` | Preserve `pooling_claim_euids` in `selection.pool` together with `pooling_demand_euids`. |
| Preview or propose | `POST /api/v1/labware/pools/preview` or `POST /api/v1/lab-actions/labware/pools/proposals` | Selection and proposal review leave allocations unchanged. The physical decision digest excludes claim identity. |
| Record a contribution | `POST /api/v1/lab-actions/labware/pools/compose` | Include the approved proposal, decision, actual source wells, selected demands and their active library claims. |
| Record a draw | `POST /api/v1/lab-actions/labware/pools/draws` | Include the actual pool and acquisition, selected demands and their active draw claims. |

For a composition or draw, `pooling_demand_euids` lists all selected requests.
`pooling_claim_euids` maps each **claimed** demand EUID to its exact claim
receipt EUID. Omit the map when all selected requests are unclaimed. The server
resolves the authenticated principal, active demand and physical allocation from
its own records. A copied receipt confers no rights.

On bench items, the reservation's `kind` distinguishes the two owners. A
`bench` reservation identifies the item and the active assignment lineage
EUID in `claim_euid`. A `pooling` reservation identifies the demand and the
claim receipt EUID in `claim_euid`, with `item_euid` set to null.

For `POST /api/v1/lab-actions/labware/transfers`, a bench transfer supplies
`bench_item_euid` and `bench_claim_euid` together. A two-part pick carries
the same assignment on both writes. Bloom resolves the intermediate's
origin and producing receipt through typed lineage and checks that the
original assignment remains active. Reclaiming the item cannot authorize
the second part of an older pick. Ordinary transfers omit both fields.

## Conflicts and recovery

| Result | What to do |
| --- | --- |
| `unreserved` | The portion has no current reservation. Review readiness before selection. |
| `reserved` | The active claim matches the portion. Its owner may use or release it. |
| `reserved_for_bench` or `reserved_for_pooling` | Another activity holds the portion. Leave the request open or choose an independent portion. |
| `existing_pool` | Complete the draw or release the demand before switching to a new contribution. |
| `needs_reconciliation` | Review the claim and its history. For an older demand-only claim, explicitly release its original receipt and reclaim under the new contract. For missing or conflicting physical links, stop and escalate for owner reconciliation. |
| HTTP 409 | Reload the affected request. A stale receipt cannot release or fulfill a later claim even when its owner is unchanged. |
| Unknown response | Retry the identical command with its original key and principal. The claim and release responses separate `command_receipt` from the current queue row. `command_receipt.replayed` describes that command only. |

Completed actions retain their original observations. A release cannot reopen
completed work or undo a physical event. Keep the original receipt and cite it
in the controlled correction process. Record genuinely new work as a separate
request. This API offers no forced takeover or silent expiry.

## How Bloom records ownership

The diagram follows Bloom's child-to-parent provenance convention. Edge labels
are the native relationship types.

```mermaid
flowchart LR
    Portion[Library portion] -->|requested_pool_library| Demand[Pooling request]
    Portion -->|bench_allocated_portion| Allocation[One allocation per portion]
    Claim[Claim receipt] -->|pooling_work_claim| Demand
    Claim -->|pooling_allocation_assignment| Allocation
    Bench[Bench item] -->|bench_allocation_assignment| Allocation
    Release[Release receipt] -->|released_pooling_work_claim| Claim
    Use[Physical receipt] -->|fulfilled_pooling_claim| Claim
    Use -->|fulfilled_by_pool_composition| Demand
```

Bench and pooling assignments are alternatives. Exactly one assignment can
be active on a reserved allocation. A draw claim has no library assignment.
Bloom serializes competing library assignments and direct writes on the same
tenant-scoped TapDB allocation. Even the first direct use acquires that
identity and advances its revision without leaving a reservation. A successful
claimed composition closes the assignment and fulfills its demands in the
physical write transaction. A failed transaction leaves the claim available
to its owner for recovery.
