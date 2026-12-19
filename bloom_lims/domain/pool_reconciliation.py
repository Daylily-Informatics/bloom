"""Compare independently reported dataset members to a frozen Bloom pool scope."""

from collections import Counter, defaultdict

from daylily_tapdb.revisions import RevisionConflict, lock_records

from bloom_lims.domain.labware import LabwareService, properties
from bloom_lims.domain.sequencing_indexes import SEQUENCE_FIELDS, index_match


class PoolReconciliationService(LabwareService):
    supported_operations = LabwareService.supported_operations | {
        "reconcile_pool_scope"
    }

    def reconcile_pool_scope(self, request):
        intent = self._require(request["intent_receipt_euid"])
        metadata = properties(intent)
        snapshot = metadata.get("result") or {}
        if (
            metadata.get("state") != "complete"
            or metadata.get("command", {}).get("method") != "record_pool_scope"
            or snapshot.get("demux_scope") != request["demux_scope"]
        ):
            raise ValueError(
                "Reconciliation requires a frozen intended receipt for this demultiplexing scope"
            )
        platform = snapshot["platform"]
        run, instrument, carrier = (
            self._require(request[key])
            for key in (
                "observed_run_euid",
                "observed_instrument_euid",
                "observed_carrier_euid",
            )
        )
        if properties(run).get("registration_kind") != "observed-dataset" or [
            (item.category, item.type, properties(item).get("platform"))
            for item in (run, instrument, carrier)
        ] != [
            ("data", "sequencing-run", platform),
            ("equipment", "sequencer", platform),
            ("container", "flowcell", platform),
        ]:
            raise ValueError(
                "Use a real observed dataset run, instrument and carrier of the recorded platform"
            )
        pools = [self._require(row["pool_euid"]) for row in snapshot["pools"]]
        planned = (
            self._require(request["planned_run_euid"])
            if request.get("planned_run_euid")
            else None
        )
        replay = request["mode"] == "historical_replay"
        source_receipt = request.get("source_reconciliation_receipt_euid")
        if source_receipt and not replay:
            raise ValueError(
                "Only a historical replay can reference an earlier observed reconciliation"
            )
        if replay != bool(request.get("replay_mapping")) or (
            replay and planned is None
        ):
            raise ValueError(
                "Historical replay requires a pilot run and an explicit revision of the pilot-to-history mapping"
            )
        if not replay and any(
            row.get("replay_library_euid") for row in request["rows"]
        ):
            raise ValueError(
                "A physical reconciliation cannot assign library identities by a replay mapping"
            )
        if replay and any(row.get("file_membership") for row in request["rows"]):
            raise ValueError(
                "Physical file assignments cannot be inferred from a historical replay"
            )
        approved_sheet = metadata["command"]["request"]["approved_sheet"]
        if (
            not replay
            and request["actual_sheet"] != approved_sheet
            and request.get("actual_sheet_rows") is None
        ):
            raise ValueError(
                "Supply the actual sheet assignments when its identity or revision differs from the approved intent"
            )
        if planned is not None:
            if (
                planned.category,
                planned.type,
                properties(planned).get("platform"),
            ) != ("data", "sequencing-run", platform) or planned.uid == run.uid:
                raise ValueError(
                    "The planned run must be a distinct run registration for this platform"
                )
            planned_pools = {
                edge.parent_instance_uid
                for edge in self._lineages_to_child(planned, "run_pool")
            }
            if not {pool.uid for pool in pools} <= planned_pools:
                raise ValueError(
                    "The planned run must contain the frozen physical pools"
                )
            expected_instruments = self._lineages_to_child(planned, "run_sequencer")
            if len(expected_instruments) != 1:
                raise ValueError("A planned run must identify one intended instrument")
            expected_instrument = expected_instruments[0].parent_instance
            expected_carriers = self._lineages_to_child(planned, "run_flowcell")
            if replay:
                if (
                    properties(expected_instrument).get("operational_use") != "TESTING"
                    or (
                        expected_instrument.uid == instrument.uid and not source_receipt
                    )
                    or any(
                        edge.parent_instance_uid == carrier.uid
                        for edge in expected_carriers
                    )
                ):
                    raise ValueError(
                        "Use a distinct pilot carrier and a TESTING instrument. Reusing the instrument requires its observed reconciliation"
                    )
            elif expected_instrument.uid != instrument.uid or carrier.uid not in {
                e.parent_instance_uid for e in expected_carriers
            }:
                raise ValueError(
                    "The observed instrument or carrier differs from the registered plan"
                )

        lock_records(self.session, [run, instrument, carrier, *pools])
        if not replay:
            from bloom_lims.domain.forecast_scope import check_observed_hardware

            check_observed_hardware(self, pools, [carrier], instrument)
        prior = []
        for edge in self._lineages_from_parent(intent, "reconciles_pool_scope"):
            item = edge.child_instance
            old = properties(item).get("result") or {}
            if (
                old.get("observed_run_euid") == run.euid
                and old.get("mode") == request["mode"]
                and not self._lineages_from_parent(item, "revised_pool_reconciliation")
            ):
                prior.append(item.euid)
        supersedes = request.get("supersedes_receipt_euid")
        if set(prior) != ({supersedes} if supersedes else set()):
            raise RevisionConflict(
                "Reconciliation changed; name the current receipt being superseded"
            )
        if supersedes:
            self._edge(
                self._require(supersedes), self.receipt, "revised_pool_reconciliation"
            )
        existing_instruments = self._lineages_to_child(run, "run_sequencer")
        if existing_instruments and {
            edge.parent_instance_uid for edge in existing_instruments
        } != {instrument.uid}:
            raise RevisionConflict(
                "The observed run already names a different instrument"
            )
        if replay:
            # Replay reuses historical data. Never fill missing physical
            # relationships on an existing historical run using pilot evidence.
            if source_receipt:
                source, originals = self._bind_observed_replay(
                    request, metadata, planned, instrument, expected_carriers
                )
            self._edge(instrument, self.receipt, "historical_source_instrument")
            self._edge(carrier, self.receipt, "historical_source_carrier")
        else:
            self._link_once(instrument, run, "run_sequencer")
            self._link_once(carrier, run, "run_flowcell")
            for pool in pools:
                self._link_once(pool, run, "run_pool")
                self._link_once(pool, carrier, "flowcell_pool")
        self._edge(intent, self.receipt, "reconciles_pool_scope")
        self._edge(
            run,
            self.receipt,
            "historical_dataset_source" if replay else "observed_dataset_source",
        )
        if planned is not None:
            self._edge(
                planned,
                self.receipt,
                "pilot_replay_run" if replay else "planned_run_reconciled",
            )
        for key in ("actual_sheet", "demux_output", "replay_mapping"):
            if request.get(key):
                self._dewey_evidence(self.receipt, request[key], key)
        available = {}
        if any(row.get("file_membership") for row in request["rows"]):
            from bloom_lims.domain.sequence_transfers import available_prefix_revisions

            available = {
                (out["dewey_prefix_revision_euid"], out["transfer_euid"]): out
                for out in available_prefix_revisions(self, run)
            }
        result = self._attribute_members(request, snapshot, replay, available)
        if source_receipt:
            result.update(
                source_reconciliation_receipt_euid=source_receipt,
                source_reconciliation_key=source["data"]["operation_id"],
                planned_run_euid=planned.euid,
                planned_carrier_euid=expected_carriers[0].parent_instance.euid,
                workset_euid=self.workset.euid,
                replay_mapping=request["replay_mapping"],
                physical_continuity_claimed=False,
            )
            for member in result["members"]:
                if member["status"] == "replay_mapped":
                    member["source_library_euid"] = originals[member["row_keys"][0]]
        return result

    def _bind_observed_replay(self, request, intent, planned, instrument, carriers):
        """Attach the original attribution to this mapping, never to a new acquisition."""
        from bloom_lims.domain.forecast_scope import instrument_use
        from bloom_lims.domain.pool_history import _member_reconciliation

        if (
            self.workset is None
            or intent["command"].get("workset_euid") not in (None, self.workset.euid)
            or request["replay_mapping"]["object_kind"] != "file"
        ):
            raise ValueError(
                "Supply the current workset and a pinned Dewey replay mapping file"
            )
        if (
            properties(planned).get("registration_kind") != "planned"
            or len(carriers) != 1
            or instrument_use(self, instrument)[0] != "TESTING"
        ):
            raise ValueError(
                "Use a registered single-carrier plan and a declared TESTING source instrument"
            )
        receipt = self._require(request["source_reconciliation_receipt_euid"])
        source = _member_reconciliation(self, receipt)
        if not source or not source["current"] or source["mode"] != "observed":
            raise ValueError(
                "Select the current observed reconciliation for the original transfer"
            )
        prior = source["request"]
        if any(
            prior[key] != request[key]
            for key in (
                "observed_run_euid",
                "observed_carrier_euid",
                "observed_instrument_euid",
                "actual_sheet",
                "demux_output",
            )
        ):
            raise ValueError(
                "The selected run, hardware, sheet and demultiplexing output must belong to the source receipt"
            )
        originals = {
            key: member["library_euid"]
            for member in source["result"]["members"]
            if member["status"] == "attributed"
            for key in member["row_keys"]
        }
        rows = {row["row_key"]: row for row in prior["rows"]}
        for row in request["rows"]:
            key = row["row_key"]
            if key not in originals or any(
                row[field] != rows[key][field]
                for field in ("sheet_member_key", "sequencing_index", "dataset")
            ):
                raise ValueError(
                    "Map an attributed source row with its original sheet key, index and dataset revision"
                )
        self._edge(receipt, self.receipt, "historical_reconciliation_source")
        self._edge(self.workset, self.receipt, "pilot_replay_workset")
        self._edge(carriers[0].parent_instance, self.receipt, "pilot_replay_carrier")
        return source, originals

    def _attribute_members(self, request, snapshot, replay, available):
        members = {member["library_euid"]: member for member in snapshot["members"]}
        issues = defaultdict(set)
        for issue in snapshot["issues"]:
            affected = issue.get("library_euids") or (
                [issue["library_euid"]] if issue.get("library_euid") else []
            )
            for euid in affected:
                issues[euid].add(issue["code"])
        rows = request["rows"]
        actual_sheet = (
            request["actual_sheet_rows"]
            if request.get("actual_sheet_rows") is not None
            else snapshot["sheet_rows"]
        )
        actual_by_member = defaultdict(list)
        if not replay:
            named_rows = Counter(row["row_key"] for row in actual_sheet)
            for row in actual_sheet:
                actual_by_member[row["library_euid"]].append(row)
                if row["library_euid"] not in members:
                    for euid, member in members.items():
                        if index_match(
                            snapshot["platform"],
                            row["sequencing_index"],
                            member["sequencing_index"],
                        ):
                            issues[euid].add(
                                "unplanned_actual_sheet_member_shares_index"
                            )
            for euid, member in members.items():
                matches = actual_by_member[euid]
                if len(matches) != 1:
                    issues[euid].add(
                        "ambiguous_actual_sheet_member"
                        if matches
                        else "missing_actual_sheet_member"
                    )
                elif named_rows[matches[0]["row_key"]] > 1 or not index_match(
                    snapshot["platform"],
                    matches[0]["sequencing_index"],
                    member["sequencing_index"],
                ):
                    issues[euid].add("actual_sheet_assignment_differs")
        keys = Counter(row["row_key"] for row in rows)

        def member_dataset(row):
            assignment = row.get("file_membership")
            if assignment:
                # Multiple libraries can share a run prefix. Their explicitly
                # registered member sets must remain distinct.
                return ("set", assignment["file_set_euid"])
            return (
                "dataset",
                row["dataset"]["target_euid"],
                row["dataset"]["revision"],
            )

        datasets = Counter(member_dataset(row) for row in rows)
        from bloom_lims.domain.observed_membership import (
            file_conflicts,
            record_membership,
        )

        conflicts = file_conflicts(rows)
        attributed = defaultdict(list)
        unexpected = []
        for row in rows:
            if replay:
                selected = row.get("replay_library_euid")
                possible = [selected] if selected in members else []
            else:
                possible = [
                    euid
                    for euid, member in members.items()
                    if index_match(
                        snapshot["platform"],
                        row["sequencing_index"],
                        member["sequencing_index"],
                    )
                ]
            if len(possible) != 1:
                unexpected.append(
                    {
                        "row_key": row["row_key"],
                        "reason": "index_ambiguous" if possible else "unassigned",
                        "candidate_library_euids": possible,
                    }
                )
                for euid in possible:
                    issues[euid].add("index_ambiguous")
                continue
            euid = possible[0]
            if keys[row["row_key"]] != 1 or datasets[member_dataset(row)] != 1:
                issues[euid].add("duplicate_demux_row_or_member_dataset")
            if not replay and row["sheet_member_key"] not in {
                entry["row_key"] for entry in actual_by_member[euid]
            }:
                issues[euid].add("demux_member_label_differs_from_actual_sheet")
            attributed[euid].append(row)

        outcomes = []
        for euid, member in members.items():
            actual = attributed[euid]
            if member["lineage_issues"]:
                issues[euid].add("incomplete_member_lineage")
            if not replay and snapshot["platform"] not in SEQUENCE_FIELDS:
                issues[euid].add("index_format_unconfirmed")
            if len(actual) != 1:
                issues[euid].add("multiple_dataset_rows" if actual else "no_demux_row")
            outcome = {
                "library_euid": euid,
                "row_keys": [row["row_key"] for row in actual],
                "issues": sorted(issues[euid]),
            }
            if not issues[euid]:
                library = self._require(euid)
                document = actual[0]["dataset"]
                relation = (
                    "historical_replay_input" if replay else "demultiplexed_dataset"
                )
                link = self._dewey_evidence(library, document, relation)
                self._edge(
                    library,
                    self.receipt,
                    "replay_member_attributed"
                    if replay
                    else "observed_member_attributed",
                )
                outcome.update(
                    status="replay_mapped" if replay else "attributed",
                    dataset_revision=document["revision"],
                    dataset_reference_edge_euid=link["reference_edge_euid"],
                )
                if not replay:
                    outcome["contribution"] = member
                    outcome["file_membership"] = record_membership(
                        self,
                        library,
                        member,
                        actual[0],
                        snapshot["platform"],
                        available,
                        conflicts,
                    )
            else:
                outcome["status"] = "awaiting_reconciliation"
            outcomes.append(outcome)
        return {
            "contract": "bloom.pool-scope-reconciliation/v1",
            "mode": request["mode"],
            "intent_receipt_euid": request["intent_receipt_euid"],
            "observed_run_euid": request["observed_run_euid"],
            "demux_scope": request["demux_scope"],
            "members": outcomes,
            "unexpected_rows": unexpected,
            "platform": snapshot["platform"],
            "pools": snapshot["pools"],
            "observed_instrument_euid": request["observed_instrument_euid"],
            "observed_carrier_euid": request["observed_carrier_euid"],
        }
