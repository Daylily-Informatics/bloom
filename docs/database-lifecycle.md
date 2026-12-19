# Native database lifecycle

Bloom uses the pinned TapDB release for configuration, PostgreSQL lifecycle,
schema, template seeding, identity allocation and constrained runtime access.
Bloom contains no shadow schema, prefix registry writer or direct-SQL migration
tool. These are explicit operator operations, never application startup actions.

Create the exact native configuration with `tapdb db-config init` before using
Bloom database commands. The Bloom configuration selects that existing absolute
file. The native configuration declares physical database/schema, runtime and
operator credentials, producer `client_id`, owner, tenant scope, registry paths
and issuance profile. Missing configuration fails; Bloom does not synthesize a
local target or claim prefixes.

## Issuance and existing identities

Supply the authorized site, registry revision, issuer, producer, tenant scope and
allocation policy explicitly. Keep the registry paths consistent between Bloom
and TapDB. The local Z profile in the test fixtures carries no deployment grant.
A reserved site requires separate holder authorization. With the public Meridian
reference implementation, site M uses the provisioned `MERIDIAN_M_RESERVED_HOLDER`
and the corresponding registry policy. That setting alone grants no write rights.

A source update leaves existing labels, stored versions, counters, lineage,
templates and audit history in place. Use the owning TapDB release's prescribed
transition for an existing installation. A package upgrade cannot transfer a grant.

## Native lifecycle commands

| Bloom command | Native operation |
| --- | --- |
| `bloom db build --target local` | Local PostgreSQL init/start, database creation, constrained-role bootstrap, schema application, then insert-only seed |
| `bloom db seed` | `tapdb db data seed --config <released template directory> --skip-existing` |
| `bloom db schema-apply` | `tapdb db schema apply` |
| `bloom db bootstrap-runtime` | `tapdb db runtime-principal bootstrap`; `--apply` requests application |
| `bloom db bind-runtime --receipt <absolute receipt path>` | Native runtime binding plan; use the same receipt with `--apply` to apply the reviewed plan |

The local builder accepts only a native configuration with engine `local`.
Runtime binding is separate so its native plan can be reviewed before application.
For Aurora, provision the logical database with the native CLI, then invoke the
explicit operator schema/bootstrap/seed/bind operations as authorized. Bloom
forwards its explicit attribution envelope and trusts the native return status.

Fresh seeding reads only `config/tapdb_templates` plus the pinned TapDB core
catalog. It preserves existing immutable template definitions. Historical packs
are excluded from this distribution. Changed semantics require a new
four-part template version. Removed Bloom wrappers `refresh-templates`,
`build --force`, `reset` and `nuke` have no compatibility aliases; separately
authorized destructive operations belong to the native lifecycle and its controls.

Container startup initializes the selected native context and requires the
released application and external-reference templates. It does not create a
database, change the schema, seed templates or bind a runtime principal. The old
Bloom runtime and database are unaffected by the new source or fresh seed.
