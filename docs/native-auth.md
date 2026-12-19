# Native tenant authentication

Bloom uses the `bloom` registration with the configured Login broker. The handoff
must include a verified workforce email, canonical user, explicit nonzero
`user.tenant_id` and a `staff_session` for that user and service. Direct
Cognito development mode uses verified `iss`, `sub` and `custom:tenant_id`.
The tenant-scoped native principal and its
`authorization_member` lineage to active Bloom groups supply authorization.
There is no default tenant, customer alias, development bypass, or automatic grant.

```mermaid
flowchart LR
  L[Login browser session] --> B[Current Bloom child and verified tenant]
  B --> P
  C[Verified Cognito identity and tenant UUID] --> P[Native tenant principal]
  P --> M[Persisted group membership]
  M --> A[Authorized Bloom operation]
  T[Native API credential] --> P
  T --> S[Credential scope cap]
  S --> A
```

Each broker sign-in has its own five-minute signed host-only cookie, preserving
the local destination across tabs. Sign out before switching subjects or
tenants. Old cookies without a current child require a fresh sign-in.

On each protected browser request, including mounted TapDB access, Bloom
uses its registered credential at `POST /auth/handoff/consume` with
`session.action` set to `introspect`, the child ID and canonical subject.
Login checks the parent and child before Bloom resolves current native roles.
An ended session clears only Bloom's cookie. Browser GETs offer sign-in,
while API and write requests return 401. Access denied returns 403. An
unavailable authority or rejected service credential returns 503.

`GET /auth/logout` asks for confirmation. Same-origin `POST /auth/logout`
clears pending attempts and local access and requests `revoke` on the same
child. Only sign-out sets the signed browser marker. Earlier sign-in responses
cannot restore access. New sessions and pending sign-ins survive the marker's
normal expiry. A failed revocation keeps a signed retry target until the child expires.
The signed-out page requires an explicit sign-in. Login owns broader session
controls through Account preferences.

Seed TapDB's required core catalog, the fresh Bloom catalog, and
`config/tapdb_templates/bloom/auth_2_1.json`. The two Bloom definitions are
`actor/group/bloom-access/2.1` and `actor/api-credential/bloom/2.1`; principals use
native `actor/user/system/1.0`. The issuance profile governs their actual EUIDs.

## Establish the first owner

An eligible administrator of any registered Dayhoff service can designate
an already verified Login Bloom administrator for an admitted tenant.
The appointing administrator must have a verified workforce identity in
`auth.access_admin_domain`. They can work from a different tenant and need no Bloom access.
They may name themselves if they meet Bloom’s recipient requirements.
The recipient must have a verified address in the same domain and the destination
as their active primary Login tenant and a current membership.

```mermaid
sequenceDiagram
    participant A as Appointing administrator
    participant L as Login
    participant B as Bloom
    participant R as Named recipient
    A->>L: Request designation for tenant and recipient
    L-->>A: One-use designation approval
    A->>B: Designate first owner
    B->>L: Consume approval as registered Bloom
    B-->>A: Attributed designation receipt
    R->>L: Explicitly accept recorded designation
    L-->>R: Separate one-use acceptance approval
    R->>B: Accept first owner
    B->>L: Consume approval and match recipient
    B-->>R: Native principal and administrator membership receipt
```

Login’s `POST /api/v1/me/admin-appointments` accepts a workforce access
token in the Authorization bearer header, its paired `X-DAYLILY-ID-Token`
and `X-DAYLILY-Provider` set to `Google` or `COGNITO`. The access token
requires `openid`. Use an authorized protected client and store the JSON
response in an owner-only file. Do not use a browser callback, copy a
browser session or expose the approval in a URL, command line or log.

1. The appointing administrator supplies `action=designate_first_owner`,
   a new `operation_id` UUID, the current `source_service`,
   `destination_service=bloom`, `tenant_id`, `recipient_email` and
   a nonsecret `reason`. Send the approval to Bloom’s designation endpoint.
   The receipt records the actor, source authority and recipient. This
   operation grants no membership.
2. The named administrator uses their own token pair and
   `action=accept_first_owner`. Use another `operation_id`, supply
   `designation_id` equal to the recorded designation operation UUID,
   omit `source_service` and keep the same tenant and recipient.
   Submit that approval to Bloom’s acceptance endpoint.
3. Bloom matches the configured Login issuer, canonical recipient subject,
   verified email and admitted tenant. It records both decisions on guarded
   revisions of the native administrator group. The accepted principal and
   `authorization_member` edge commit together. Only `BLOOM-ADMIN` is
   granted. Credential issuance and protected delivery remain separate.

Each Bloom endpoint is a POST under `/api/v1/admin/appointments`. Send
the issued `approval` in the `X-DAYLILY-Delegation` header and a JSON body
containing only `tenant_id` and `operation_id`. Only registered Bloom can
consume the corresponding approval through Login’s handoff API.

| Bloom action | CLI under `bloom users` | Result |
|---|---|---|
| `designate_first_owner` | `designate-first-owner` | One named recipient on the admitted tenant’s administrator group |
| `accept_first_owner` | `accept-first-owner` | First native administrator principal and membership edge |
| `appoint_admin` | `appoint-admin` | A later administrator only where an active native owner exists |

A Login `appoint_admin` request can establish the recipient’s scoped Login
entitlement separately. This does not bypass Bloom onboarding. Ordinary
sign-in never creates a native role. A previously populated tenant,
including one with no remaining active administrators, requires separate
recovery. Deactivating an account or removing its membership preserves
the original decision.

Approvals expire after at most 90 seconds. A consumed or expired proof
returns 401. Obtain a fresh proof with the original Login decision and
operation ID. Retry the same Bloom command after a lost response or
concurrent update. A completed operation returns the recorded result with
`replayed=true`. A mismatch returns 403. A conflicting decision returns
409. An unavailable authority returns 503. Never replace an original
operation ID to bypass a conflict.

## Native membership and credentials

Existing native administrators can use `POST /api/v1/admin/identities`
and the group membership APIs. The CLI requires separate Login approval
for `provision-identity` or `issue-token`. See the [operator examples](how-tos.md#tenant-administration).

`BLOOM-READONLY`, `BLOOM-READWRITE`, and `BLOOM-ADMIN` grant their corresponding
roles. Clinical, R&D, auditor, API-access, Atlas API and Ursa API groups remain
independent native memberships.

API credentials are native objects linked to their owner principal through
`credential_for`. Only a hash is retained. The token carries a tenant-routing
UUID, but that untrusted routing component is insufficient for authentication:
the credential hash, its exact native owner, active membership, expiration,
revocation state and scope must all agree. Read-only credentials remain read-only
even when their owner is an administrator. Mutation audits identify the actual
credential EUID; the initial lookup identifies the Bloom verifier service.

The `bloom users issue-token` command writes the credential once to a
new owner-only file at `--credential-output`. Standard output contains only
the nonsecret issuance receipt. Keep the value out of the browser, logs
and evidence. Record secure delivery apart from issuance. Revocation takes
an expected native revision and reason.

Browser sessions retain `tenant_id`, `actor_issuer`, `actor_subject`, and
`principal_euid` in their native session context. Both browser and bearer paths
use `authenticate_request`; `authenticate_session` is available for session-only
callers. Every request resolves current native authorization. An old session or
credential missing its explicit identity binding is rejected and must be replaced.

## Canonical native DAG service access

Service-wide access to `/api/dag/manifest` and `/api/dag/v2/*` requires a
native `blm_` read API credential whose owning principal has explicit
`NATIVE_DAG_READER` membership. The native credential retains its owner, scope
cap, expiration and revocation controls. This service grant permits the native
DAG to cover the finite configured runtime service scope; it does not infer an
individual user's tenant from that allowance.

### Explicit tenant reads

An existing native reader can restrict each request by sending its
`Authorization: Bearer` credential and one `X-DAYLILY-Tenant-ID` header with
the exact tenant UUID returned by `GET /api/v1/auth/me`. Bloom requires
`NATIVE_DAG_READER`, effective `bloom:read` and a verified native credential.
The header grants no permissions. No extra identity or token is needed.
A missing header retains the existing service-wide scope, so a tenant client
must include it on **every** graph request, including discovery and pagination.
Bloom rejects conflicting or repeated tenant headers.

Use this contract on `GET /api/dag/manifest`, `GET /api/dag/v2/object/{euid}`,
`GET /api/dag/v2/data` and `GET /api/dag/v2/search`. The bounded reader
excludes combined searches and writes. Requests use the verified tenant,
domain and issuance owner for all returned records and traversal endpoints.
Authentication objects, unrelated tenants and global objects are outside
the returned graph. An active tenant assertion can project its canonical
reference to a same-tenant target. Looking up the registry object directly
does not grant access to it.

Ordinary browser tenant readers use the authorized
`/api/v1/labware/graph` projection instead. Its business reads constrain the
verified tenant, domain and deployment issuer, preventing a browser user from
reading across the runtime allowance through the service DAG route. Native
principal, operation-receipt and history permissions remain unchanged.

The old `bloom_dag_` hash credential and associated config are removed. Legacy
file-backed AI grants, implicit tenant credentials and credential fallbacks are
not accepted by the fresh Bloom application API.


## Kahlo tenant graph reader

For an existing Kahlo native reader with `NATIVE_DAG_READER`, use
[explicit tenant reads](#explicit-tenant-reads). The following procedure
applies only to a separately enrolled graph-only service credential.

The independent Bloom service can publish one tenant’s native graph to the
registered Kahlo service. The deployment owner supplies
`BLOOM_KAHLO_DAG_TENANT_ID`, `BLOOM_KAHLO_DAG_ISSUER` and
`BLOOM_KAHLO_DAG_SUBJECT` together using the original service registration.
The selected tenant must already be in Bloom’s runtime scope. Leave all three
unset to keep this reader disabled. Never infer these fields from an email,
an observability header, a credential or a service URL.

1. A native administrator reads `GET /api/v1/admin/graph-readers/kahlo` or
   uses `bloom users kahlo-graph-reader --admin-token-file` with the absolute
   private file of an existing administrator credential. This read reports
   `unconfigured`, `absent`, `incompatible`, `unassigned` or `enrolled`.
   It returns the native principal EUID when resolved, plus any active
   graph membership EUID and revision. Only `unassigned` needs enrollment.
   Missing or incompatible identities require the service owner’s decision.
2. An authorized human access administrator can use
   `POST /api/v1/admin/identities` with the exact existing registered
   `issuer`, `subject`, `name`, `email` and `groups=["KAHLO_DAG_READER"]`.
   The equivalent `bloom users provision-identity` command requires the
   same fields, one `--group KAHLO_DAG_READER`, the tenant, operation UUID
   and a fresh Login `provision_identity` approval file as described above.
   This action requires an active existing principal. It records only the
   native membership and returns the nonsecret enrollment receipt.
   A browser role, API access, a second membership or a newly created user
   is incompatible with this grant.
3. Separate credential authorization uses the enrolled owner EUID and
   `internal_ro` cap with `bloom users issue-token` and a fresh Login
   `issue_token` approval. Select an explicit validity, name and private
   output file. The issuance receipt names audience `kahlo`. The credential
   is bound to the membership revision. Supply it only in Kahlo’s dedicated
   Bloom DAG Authorization bearer header. Never reuse the health bearer.
4. The dedicated credential authorizes only `GET /api/dag/manifest`,
   `GET /api/dag/v2/search`, `GET /api/dag/v2/object/{euid}` and
   `GET /api/dag/v2/data`. Read-only native transactions limit graph
   nodes, both lineage endpoints, edges and search results to the selected
   tenant, domain and deployment issuer. Global records, authorization
   objects, business APIs, combined searches and writes are excluded.
5. To end an authorized grant, use the native group-membership removal API
   for `KAHLO_DAG_READER` with its recorded revision. Credential revocation
   remains a distinct administrator operation. A replacement membership
   cannot reactivate a prior credential.
