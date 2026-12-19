# Set up a Bloom deployment

## Prepare a local environment

Use Python 3.12 or newer and the Conda environment for this checkout. Supply
the actual absolute paths in your shell, including the checkout directory.
The deployment name must contain two to eight letters, digits or hyphens.

```bash
export BLOOM_DEPLOYMENT_CODE=bringup
export XDG_CONFIG_HOME=/absolute/path/to/operator-config
export BLOOM_CONFIG_PATH=/absolute/path/to/bloom-config-bringup.yaml
source /absolute/path/to/bloom/activate bringup
bloom --help
```

Activation installs this checkout in editable mode when it creates the environment.
It leaves database and configuration preparation to the operator.

## Supply a private configuration

Use `bloom config init` to render the template for a new installation, or install
a prepared configuration with `bloom config apply --input /absolute/path/to/prepared.yaml`.
Replacing an existing file requires `--replace-existing`. The explicit
`--config` option goes before the subcommand.

| Configuration | What the deployment supplies |
| --- | --- |
| `tapdb` and `storage` | Absolute paths to the selected TapDB configuration, domain registry, prefix ownership registry and upload directory. Supply the assigned owner, domain, schema and database. See [native lifecycle](database-lifecycle.md). |
| `aws.profile` | The local profile chosen for this installation. |
| `network.allowed_hosts` | Exact hosts or IPs for the service and allowed origins. For HTTPS domains where the apex and every subdomain are trusted, use `network.approved_domain_suffixes` with bare DNS names. |
| `auth.cognito_allowed_domains` | Exact verified staff email domains, for either sign-in mode. |
| `auth.access_admin_domain` | The one approved workforce domain eligible to administer access. Native tenant grants and the required human approvals still apply. |
| Direct Cognito | Explicit client, pool, bare Cognito host, region, HTTPS redirects and a shared private absolute path in `auth.cognito_transaction_db`. Use the registered `/auth/callback` route. |
| External broker | Register `bloom`, its `/auth/daylily/callback` URL, login and logout URLs, handoff exchange and private token under `auth.external_broker`. |
| `ui` | Optionally set the support address and repository URL for this installation. |

The server uses the same configured hosts for request and origin checks. A
workforce domain grants no access by itself. See [native authentication](native-auth.md).

## Tenant administration

Use the [first-owner procedure](native-auth.md#establish-the-first-owner)
to obtain separate private Login approvals without opening the GUI.
The CLI uses the registered HTTPS Bloom callback origin and sends each
approval to its corresponding Bloom API. Replace the paths and variables
with the actual protected files, tenant and Login operation UUIDs.

```bash
bloom users designate-first-owner --tenant-id "$TENANT_ID" --operation-id "$DESIGNATION_ID" --approval-file /absolute/path/to/designation.json
bloom users accept-first-owner --tenant-id "$TENANT_ID" --operation-id "$ACCEPTANCE_ID" --approval-file /absolute/path/to/acceptance.json
```

The designated person runs the second command with their own approval.
Once a native administrator exists, a new Login `appoint_admin` decision
can be applied with `bloom users appoint-admin` and the same three flags.
Do not use this command for recovery.

A current administrator can request `POST /api/v1/me/bloom-admin-handoff`
from Login with the same workforce headers. Supply `action`, `operation_id`,
`tenant_id` and the exact `request`. Store the response in a private file.
The CLI consumes this separate approval and checks current native permissions.

| Action | Request fields |
|---|---|
| `provision_identity` | `issuer`, `subject`, `email`, `name` and ordered `groups` |
| `issue_token` | `owner_euid`, `token_name`, `scope` and integer `expires_in_days` |

```bash
bloom users provision-identity --tenant-id "$TENANT_ID" --operation-id "$PROVISION_ID" --approval-file /absolute/path/to/member.json --issuer "$ISSUER" --subject "$SUBJECT" --email "$MEMBER_EMAIL" --name "$MEMBER_NAME" --group "$AUTHORIZED_GROUP"
bloom users issue-token --tenant-id "$TENANT_ID" --operation-id "$ISSUANCE_ID" --approval-file /absolute/path/to/issuance.json --owner-euid "$NATIVE_OWNER_EUID" --token-name "$TOKEN_NAME" --scope "$AUTHORIZED_SCOPE" --expires-in-days "$AUTHORIZED_DAYS" --credential-output /absolute/path/to/private/receiving-credential
```

Only use the issuing command after the receiving owner, group, scope and
lifetime have been independently authorized. Protected Atlas API routes
require `ENABLE_ATLAS_API` on the owner. A non-administrator also needs
`API_ACCESS` and the required read or write membership. First-owner
acceptance does not add those groups. Keep the protected output file out
of repositories and reports. Preserve only the native issuance receipt.
If issuance was interrupted, reconcile the original operation and existing
credentials before requesting another. Deliver the secret through the
authorized protected channel. Atlas owns the subsequent Site binding.

## Local database preparation

Only for an intentionally provisioned local database, after explicit config is complete:

```bash
bloom db build --target local
```

The implementation requires an existing explicit native configuration and delegates local PostgreSQL initialization/start, database/schema creation, template seeding and runtime-role bootstrap to TapDB. Runtime binding is a separate `bloom db bind-runtime --receipt <absolute receipt path>` plan followed by the same command with `--apply`. This command is not an Aurora migration procedure; `--target aurora` is rejected. `bloom db seed` delegates to native insert-only seeding. The obsolete `refresh-templates`, `build --force`, `reset` and `nuke` wrappers are removed. See the [native database lifecycle](database-lifecycle.md).

## Start an already-prepared local service

With explicit config and certificate settings in place:

```bash
bloom server start --port 8912 --cert "$TLS_CERT_FILE" --key "$TLS_KEY_FILE"
```

Registered lifecycle commands also include `server status`, `server logs` and `server stop`. A container uses `bloom_lims.container_entry`, requires explicit `HOST`/`PORT`, verifies existing TapDB requirements and starts the server in the foreground. Dayhoff owns the reverse proxy and production service promotion.

## Connect clients

Use `auth.external_broker` for browser handoff. In a shared deployment the
corresponding settings use `DAYLILY_AUTH_MODE` and the `DAYLILY_AUTH_BROKER_`
variables with suffixes `SERVICE_ID`, `LOGIN_URL`, `CALLBACK_URL`,
`HANDOFF_EXCHANGE_URL`, `LOGOUT_URL`, `SERVICE_TOKEN` and `CA_BUNDLE`.
Account preferences use `DAYLILY_AUTH_BROKER_USER_PREFERENCES_URL` with an
`{email}` placeholder, plus that service ID and token. Keep credential values private.

For ordinary transfer readers, configure `dewey.base_url` and the scoped grants
in [revision reads](sequence-transfers.md). The private file named by
`BLOOM_POOL_RULE_PROVIDER_CONFIG` has its own registered service origins and
bearer files. Its `service_domain` must be the approved bare DNS suffix for
those providers. Supply each full HTTPS origin explicitly. A provider host
begins with the service name and ends with that suffix. The operator chooses
the names, so the code has no assigned deployment or directory of public endpoints.

The source offers the `READ_ONLY`, `READ_WRITE` and `ADMIN` roles. See the
[native group mapping](native-auth.md#native-membership-and-credentials)
for separate credential scope and API access requirements. The authenticated
session's email domain alone does not grant a role.
