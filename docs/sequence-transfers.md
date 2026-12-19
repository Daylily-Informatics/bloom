# Sequencing outputs and transfers

Bloom owns the physical event and each OWY transfer attempt. Dewey owns the source and transferred data, including each immutable registered revision. Submitting an output never changes the physical run identity.

```mermaid
flowchart RL
    Run -->|instrument| Instrument
    Receipt -->|produced| Run
    Source[Dewey source revision] -->|source_revision| Receipt
    Attempt -->|has_transfer| Run
    Source -->|source_revision| Attempt
    Report -->|transfer_report| Attempt
    Copy[Dewey transferred revision] -->|transferred_revision| Attempt
```

Arrows point from child to parent. Each Dewey node above is reached through typed external references. A paired prefix assertion identifies the stable Dewey prefix. Each relationship is native TapDB lineage. Report evidence preserves the operation history. Counts of sequencing output belong to the original data. A new copy does not increase yield.

## OWY write contract

Use the token of the write-enabled service principal assigned to `BLOOM_OWY_REGISTRAR_EUID`. All actions are POSTs under `/api/v1/lab-actions/labware`. Supply an operation key and operation description. Reuse the original key and body for delivery retries. Use distinct keys for new operations.

| Action | Inputs and effect |
|---|---|
| `observed-runs` | Supply the physical run key with each OWY observation. The instrument, carrier and physical event remain distinct from storage and dataset revisions. |
| `sequence-outputs` | Supply `run_euid`, `source_revision` and `evidence`. Direct S3 arrival uses this operation with zero transfer attempts. |
| `sequence-transfers/begin` | Supply `run_euid`, `attempt_key`, `target_uri`, evidence and an optional source revision. The native transfer is `data/seq-data-xfer/owy/1.0`. Resume with the original key. A new attempt needs a new key. |
| `sequence-transfers/report` | Supply `transfer_euid`, `attempt_key`, consecutive `sequence` from 1, `state` and `evidence`. The copy completion requires `source_revision`. Only registration accepts and requires `transferred_revision`. |

Use the exact Dewey response from `GET /api/v1/prefix-revisions/{revision_euid}`. Bind its `prefix_euid` and `prefix_euid_spec_version` unchanged. Map `revision_euid`, `euid_spec_version` and `tenant_id` to `target_euid`, `target_euid_spec_version` and `target_tenant_id` respectively. Preserve the two separate identities and declarations even when the prefix predates its revision.

An attempt begins in `started`. It can report `copying` repeatedly, then `failed` or `copy_succeeded`. A completed copy awaits Dewey registration. Only `registered` makes the transferred revision available. Failures and registrations are terminal. Preserve local observations until Dewey issues a real revision.

## Resolve the OWY revision in Dewey

Configure the web service with the Dewey HTTPS origin in `dewey.base_url`.

### TESTING instruments

Set
`BLOOM_DEWEY_OWY_REVISION_RUNS_JSON` to a JSON object keyed by the exact
registered S3 run prefix, including the trailing slash. Dayhoff mounts each
private Dewey reader file at a distinct absolute path. A binding contains
only the platform, the owning tenant UUID and that mounted path.

| Instrument | Platform | OWY `run_type` | Bloom run subtype |
|---|---|---|---|
| `TESTING-ONT` | `ONT` | `ont` | `ont` |
| `TESTING-ILMN` | `ILMN` | `illumina` | `ilmn` |
| `TESTING-ULTIMA` | `ULTIMA` | `ultima` | `ultima` |

The following example shows two independently authorized runs. Replace the
example values with the exact deployment bindings. Keep tokens out of JSON.

```json
{
  "s3://example-bucket/basecalls/testing/site/TESTING-ILMN/2026/first/": {
    "platform": "ILMN",
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "token_file": "/run/secrets/dewey-first"
  },
  "s3://example-bucket/basecalls/testing/site/TESTING-ILMN/2026/second/": {
    "platform": "ILMN",
    "tenant_id": "11111111-1111-4111-8111-111111111111",
    "token_file": "/run/secrets/dewey-second"
  }
}
```

Include every authorized run in this map. An empty, malformed or ambiguous
map prevents resolution. Unlisted runs have no reader. A TESTING grant is
valid for just one registered run.

Use the exact lowercase `run_type` for these instruments when registering
an OWY observation by instrument identifier or EUID. A mismatch returns
HTTP 400 before Bloom claims the physical run key. Reuse the existing key
for a matching observation. Completed receipts remain replayable.

TESTING revisions require the platform in the table, `purpose=sequencing_qc`,
`data_use=testing` and `result_input_eligible=false` in Dewey's
`processing_context`. Use separate registered file revisions for product analyses.

### Ordinary instruments

Set `BLOOM_DEWEY_OWY_REVISION_PREFIXES_JSON` to a JSON object keyed by each
enrolled instrument root `s3://<bucket>/basecalls/<labcode>/<site>/<instrument_id>/`.
Use exactly these fields for every entry. Keep the dedicated reader value in
the private file mounted by Dayhoff.

| Field | Required value |
|---|---|
| `platform` | `ILMN`, `ONT` or `ULTIMA` |
| `instrument_id` | Native observed instrument identifier matching the root |
| `tenant_id` | Explicit tenant UUID shared by the enrolled Dewey and Bloom scopes |
| `token_file` | Distinct absolute path to the dedicated Dewey reader |
| `local_namespace` | Approved local namespace or JSON null for direct S3 only |
| `local_root` | Enrolled `host:/absolute/source/root/` or JSON null for direct S3 only |

The first S3 location is `<year>/<run_name>/` under the enrolled instrument
root. Only ILMN re-demultiplexing can use
`<year>/<run_name>__owy_revision_<dataset_revision>/`. The suffix must equal
the submitted revision in full, with 64 lowercase hexadecimal characters.
Both locations must share the original bucket, lab, site, instrument and
four-digit year. The physical run name excludes the reserved
`__owy_revision_` marker.

Keep the original physical key, name and Bloom run EUID when registering
a later observation. The first observation stays on the run. Bloom uses
the observation receipt for each subsequent S3 location and dataset
revision. A transfer selects its exact recorded destination. Direct arrival
requires a unique observed location for the supplied revision.

Bloom sends `X-DAYLILY-Service-ID: bloom` and the enrolled bearer to Dewey.
Ordinary `processing_context` contains exactly `platform` and
`purpose=sequencing_qc`. The `offwithyou` manifest must identify the
instrument, physical run name, lowercase run type and submitted
`evidence.dataset_revision`. The local source remains the exact
`<local_root><run_name>/` in the enrolled namespace and omits
`destination_uri`. The S3 registration has a null namespace and its
`destination_uri` equals its registered S3 location. Ordinary and TESTING
credentials are separate.

### Source, copy and availability receipts

Bloom resolves one active `run_sequencer` relationship and the observed
instrument identifier. Direct arrival uses the observed S3 `storage_uri`.
A copy uses its recorded `target_uri` to select one reader for the local
source and the transferred S3 revision. Dewey owns the registration and read
authority. A denied operation stops without trying another credential.

Supply the same `evidence.dataset_revision` on the completed copy and its
registration. The transfer result includes the target, attempt, sequence
and state. The completed copy names the local source. Registration binds
that active source from the completed report to the new transferred revision
and returns both owner-issued pairs. An earlier registered transfer keeps its
own revision pair. Its source cannot stand in for a different dataset revision.
Until registration, the local source and copy reports remain in history and
the copy is unavailable for analysis.

When writing a new binding, Bloom reads the authorized revision from
Dewey and takes both identities and their respective specifications from
that record. The OWY claim must match the record and the active Bloom
tenant. For transferred data, the S3 URI must equal the recorded transfer
target. A completed operation replay uses the original receipt.

An unavailable or out-of-scope revision returns HTTP 403. Conflicting
identities or a different transfer target return 409. A missing reader,
unavailable service or unusable response returns 503. Resolve the cause
and resume registration using the original operation key. Preserve the
copy receipt and the attempt history.

## Reader contract

`GET /api/v1/labware/objects/{euid}` on a sequencing run includes its own `euid_spec_version` and `available_prefix_revisions` from active lineage. Each entry includes Dewey prefix, revision, tenant and individual declarations. A direct output has a null `transfer_euid`. A transferred entry identifies the successful attempt. Consumers must bind an exact revision for analysis and must preserve custody.

Library reconciliation returns the assigned Dewey file set with its own
`file_set_euid_spec_version`, source output, typed reference edges, individual
files and library declaration. Runs with missing or ambiguous assignments
retain a per-library `awaiting_membership` result. A prefix registration alone
does not establish the files contributed by a library.
