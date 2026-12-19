# Sequencing pool eligibility

Bloom owns the selected libraries, frozen proposal, scope approval and physical pool commit. Ekman Flow GoRules publishes and evaluates the internal rule. Dewey owns the detailed evaluation packet and the approved policy file.

| Published binding | Initial internal selection |
| --- | --- |
| Project | `dayhoff` |
| Release | `1.0.0` |
| Rule key | `daylily.pool-index-uniqueness` |
| Decoding profile | `daylily.sequencing-demux-identities/1` |

### What the rule evaluates

Bloom supplies every contributing library, original material, physically applied reagent, source plate and well, stock map, application edge, relevant revisions and contribution origin. For a new pool, these are the proposed picks. An addition freezes every previous member together with the new picks. A combined run scope freezes the selected physical pools with their revisions. A library omitted from a sheet still contributes its physical index.

| Observation | Decision effect |
| --- | --- |
| Two distinct libraries use the same effective index or ordered pair, including from different reagent plates | `FAIL`. Identify every affected library. |
| Two dual-index Illumina libraries share i7 and have different i5 values | The pair distinguishes them. A single-i7 library sharing that i7 blocks eligibility. |
| ONT or primary Ultima barcodes share their actual decoding sequence or normalized platform label | `FAIL`. Preserve both findings if both match. |
| The same library or material is selected twice, through an addition or through separate component pools | `FAIL`. Existing multiple ancestry paths within one pool alone can describe one real member. |
| Missing or ambiguous physical membership, applied index, compatible control, profile or supporting revision | `PENDING`. A concurrent proven collision still takes priority and retains the incomplete evidence. |
| Explicit physical material recording outside an eligible sequencing pool | `PENDING`, with disposition `not_applicable`. The sequencing gate confers no release authority on general labware recording. |
| All physical members are resolved, with distinct decoding identities within their scope | `PASS` at the rule's approved scope and revision. |

The profile consumes sequences in the platform's demultiplexing orientation. A changed orientation, chemistry, barcode definition, or tolerance for mismatches requires a separately specified profile. Each model evaluation returns all findings, their severity, and the affected native library and material identities.

### Who owns each step

```mermaid
flowchart LR
  UI[Bloom operator] --> E[Evaluate native proposal]
  BP[Ekman Plan task] --> E
  E --> P[Frozen Bloom graph and scope]
  P --> A[Read exact Dewey approval]
  A --> Z[Invoke the approved release in Ekman]
  Z --> D[Register detailed evaluation in Dewey]
  D --> B[Provider registers decision in Bloom]
  B --> C[PASS allows exact native commit]
  B --> R[Ekman trace links Bloom and Dewey outcomes]
```

Both entry points call `POST /api/v1/lab-actions/labware/pools/proposals/{euid}/evaluate` on the existing proposal. A repeat retrieves the original native result. The pinned approval and detailed rule input remain with the authorized services. Workflow tasks receive the recorded owner references and statuses. Registering physical material through unrelated labware commands stays available.

An addition uses the original pool-content EUID and tube. Bloom's commit applies just the accepted new contributions. Its dated content edges and object revision distinguish each state. A run retains its recorded draw and decision. A new physical addition or change to the frozen proposal needs its own decision.

### Bind a policy and run the provider

1. A rule steward publishes the decision in Ekman. The resulting rule-release EUID identifies the published rule set.
2. The laboratory pool-rule owner records a Dewey file under schema `daylily.pool-rule-approval/v2`. Include `status=approved`, `project=dayhoff`, the issued `release_euid`, `policy_scope=lab-approved`, the exact rule key, release and decoding profile in `rule_pin`, named `approved_by`, timezone-qualified `approved_at` and the `test_evidence` considered by the approver. Standalone bench and Ekman workflow proposals use this same approval for ordinary material custody.
3. Set that Dewey file and revision under the matching scope in `BLOOM_POOL_RULE_POLICIES_JSON`. Set `BLOOM_POOL_RULE_PROVIDER_CONFIG` to the absolute path of the private provider configuration. Set `service_domain` to the approved DNS suffix. Each HTTPS origin must begin with the corresponding service name and sit beneath that suffix. The other JSON fields are `bloom_origin`, `dewey_origin`, `ekman_origin`, `bloom_bearer_file`, `dewey_bearer_file`, `ekman_bearer_file` and `journal_directory`. The bearer files and journal are absolute paths. The Bloom bearer belongs to the principal named by `BLOOM_POOL_DECISION_PRINCIPAL_EUID`. The Ekman bearer belongs to the registered Bloom rules client.
4. Invoke the frozen proposal through its Bloom action. The request binds the approval's release EUID and uses the proposal’s stable request identity. Ekman returns its issued invocation and release, engine version, result and findings. Bloom links its native receipt to the invocation, release, Dewey evaluation and approval. A retry resumes the same proposal.

Bloom reports `awaiting_approval` when the policy lacks its matching approval and `awaiting_provider` when an owner operation fails. The native commit uses Bloom’s recorded outcome for the same proposal and scope.

After Bloom records the decision, its provider links the Bloom decision receipt and exact Dewey packet from the Ekman invocation. The response gives each link’s `linked` or `pending` status in `rule_outcome_links`. Invoking Evaluate again on the same recorded proposal can finish a pending link. The recorded pool disposition controls physical admission throughout.

### Approve individual physical pools

Send the selected pool and an explicit `rule_pin` to `POST /api/v1/labware/pools/preview`. Bloom returns the tenant and the proposal digest for those exact members, wells, revisions, destination and rule. Record those pairs in the Dewey approval’s `approved_proposals` list. Each entry contains `tenant_id` and `proposal_digest`.

The operator sets `BLOOM_POOL_PROPOSAL_APPROVALS_FILE` to the absolute path of a private, read-only mounted JSON registry. Key the outer mapping by tenant ID and the inner mapping by proposal digest. Each value contains the exact `rule_pin` and `approval_evidence` Dewey file reference. Publish changes to the file atomically. The bench and Plan both prepare the proposal with that explicit pin and use the normal provider evaluation and commit.

A changed snapshot always needs a new decision. An individual approval covers only the tenant and digest it names. If the new digest has no individual entry, Bloom checks the deployment-wide policy for the exact rule pin. A policy that lists `approved_proposals` must include the new tenant and digest. An approval for the whole scope can cover the new proposal without a separate signature.
