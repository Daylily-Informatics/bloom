"""Verified material picks and the single durable start intent for an ordered Test."""

import json
from hashlib import sha256

from daylily_tapdb.factory import IdentityClaimOutcome, IdentityScope
from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.revisions import RevisionConflict, lock_records
from sqlalchemy import select

from bloom_lims.domain.atlas_verification_reference import ORDER_TEST_KIND
from bloom_lims.domain.bench_allocation import ITEM, update_state
from bloom_lims.domain.labware import DESTRUCTION_STATES, identity, properties

FULFILLMENT = "data/bench-work/fulfillment/2.2"
REQUIREMENT = "data/bench-work/source-selection/2.2"
TEST_ITEMS = "ordered_fulfillment_pick"
INPUT_GROUP = "ordered_input_requirement"
GROUP_ITEMS = "required_input_pick"
CURRENT_REVIEW = "source_verified_by_atlas"
ORIGINAL_HOLDER = "verified_input_holder"
STARTED_WITH = "start_requested_from_bench_pick"
SIGNED_REVIEW = "signed_atlas_verification_review"
DOMAIN_METHODS = {
    "verified_pick",
    "held_portion",
    "request_extraction_start",
    "request_quant_start",
    "adopt_plan",
    "withdraw_pick",
}


def key(namespace, *parts):
    encoded = json.dumps(parts, separators=(",", ":"), ensure_ascii=True).encode()
    return namespace + ":" + sha256(encoded).hexdigest()


def find(service, identity_key):
    return service.session.scalar(
        select(generic_instance).where(
            *service._scope(generic_instance),
            generic_instance.is_deleted.is_(False),
            generic_instance.identity_key == identity_key,
        )
    )


def claim(service, template, identity_key, name, initial):
    outcome = service.factory.claim_instance_by_identity(
        service.session,
        template_code=template,
        identity_key=identity_key,
        name=name,
        scope=IdentityScope.TENANT,
        tenant_id=service.tenant_id,
        properties=initial,
        command_evidence={"identity": identity_key},
        create_children=False,
    )
    created = outcome.outcome != IdentityClaimOutcome.EXISTING
    if created:
        service.created_objects.append(outcome.instance)
    lock_records(service.session, [outcome.instance])
    return outcome.instance, created


def active_edges(service, source, relation):
    return [
        edge
        for edge in service._lineages_from_parent(source, relation)
        if (properties(edge).get("labware") or {}).get("state") == "active"
    ]


def single_edge(edges):
    if len(edges) > 1:
        raise RevisionConflict("Multiple active relationships require reconciliation")
    return edges[0] if edges else None


def parent(service, obj, relation):
    edge = single_edge(service._lineages_to_child(obj, relation))
    return edge.parent_instance if edge else None


def incoming_active(service, target, relation):
    return [
        edge
        for edge in service._lineages_to_child(target, relation)
        if (properties(edge).get("labware") or {}).get("state") == "active"
    ]


def signed_review(service, item):
    edge = single_edge(incoming_active(service, item, CURRENT_REVIEW))
    return edge.parent_instance if edge else None


def atlas_ref(service, obj, tenant, euid, kind, relation):
    service.attach_reference(
        {
            "source_euid": obj.euid,
            "service_id": "atlas",
            "target_tenant_id": str(tenant),
            "target_euid": euid,
            "object_kind": kind,
            "relationship_type": relation,
            "assertion_authority": "bloom.bench/v1",
            "source_evidence": service.operation_id,
        }
    )


def adopted_workflow(service, context):
    receipt = parent(service, context, "adopted_workflow_plan")
    if receipt is None:
        return None
    return properties(receipt)["command"]["request"]["workflow_plan"]


def workflow_reference(service, obj, plan, relation):
    return service.attach_reference(
        {
            "source_euid": obj.euid,
            "service_id": plan["service"],
            "object_kind": plan["object_kind"],
            "target_euid": plan["euid"],
            "target_euid_spec_version": plan["target_euid_spec_version"],
            "target_tenant_id": plan["tenant_id"],
            "relationship_type": relation,
            "assertion_authority": "bloom.workflow/v1",
            "source_evidence": plan["revision"],
        }
    )


def ekman_plan_ref(service, obj, plan_id, workflow=None):
    if workflow is not None:
        if workflow["euid"] != plan_id:
            raise RevisionConflict("The signed fulfillment belongs to another workflow")
        return workflow_reference(service, obj, workflow, "bench_workflow_plan")
    service.attach_identifier_reference(
        {
            "source_euid": obj.euid,
            "namespace": "ekman",
            "kind": "plan-instance",
            "value": plan_id,
            "canonical_uri": None,
            "relationship_type": "bench_plan",
            "assertion_authority": "bloom.bench/v1",
            "source_evidence": service.operation_id,
        }
    )


def test_key(tenant, test):
    return key("bloom.ordered-test/v1", str(tenant), test)


def pick_key(tenant, test, portion, stage):
    return key("verified-pick/v1", str(tenant), test, portion, stage)


def context_for(service, item):
    return parent(service, item, TEST_ITEMS)


def group_for(service, item):
    return parent(service, item, GROUP_ITEMS)


def context_row(context):
    data = properties(context)
    return {
        "euid": context.euid,
        "euid_spec_version": identity(context)["euid_spec_version"],
        "tenant_id": str(context.tenant_id),
        **{
            k: data.get(k)
            for k in (
                "atlas_test_tenant_id",
                "atlas_test_euid",
                "atlas_review_tenant_id",
                "atlas_verification_euid",
                "state",
                "plan_id",
            )
        },
    }


def associate_group(service, context, group, item):
    service._link_once(context, item, TEST_ITEMS)
    service._link_once(group, item, GROUP_ITEMS)


class VerifiedBench:
    def verified_pick_by_identity(
        self, *, atlas_test_tenant_id, atlas_test_euid, source_material_euid, stage
    ):
        return self.by_key(
            pick_key(atlas_test_tenant_id, atlas_test_euid, source_material_euid, stage)
        )

    def _verified_input(self, request):
        source = self._require(request["source_material_euid"])
        holder = self._holder(request["verified_input_holder_euid"])
        lock_records(self.session, [holder])
        if self._content(holder).uid != source.uid:
            raise ValueError(
                "The signed input portion must still belong to its recorded holder"
            )
        if (holder.bstatus or "").lower() in DESTRUCTION_STATES:
            raise ValueError("This source tube has a recorded disposal")
        stage = request["stage"]
        if stage == "extraction" and (
            holder.type != "tube" or source.category != "material"
        ):
            raise ValueError(
                "A verified extraction pick needs an actual material portion in its original tube"
            )
        if stage == "quant" and (
            identity(source)["template_code"] != "material/sample/gdna/2.1"
            or holder.type not in {"tube", "well"}
        ):
            raise ValueError(
                "Direct quant needs received gDNA in its actual tube or well"
            )
        return source, holder

    def held_portion(self, request):
        tenant, test = request["atlas_test_tenant_id"], request["atlas_test_euid"]
        context = find(self, test_key(tenant, test))
        if context is None:
            raise LookupError(
                "A held portion requires an existing signed Test fulfillment"
            )
        lock_records(self.session, [context])
        source, holder = self._verified_input(request)
        current = properties(context)
        if any(
            str(current[key]) != str(request[key])
            for key in (
                "atlas_test_tenant_id",
                "atlas_test_euid",
                "atlas_verification_euid",
                "atlas_review_tenant_id",
            )
        ):
            raise RevisionConflict("The reserve belongs to a different verified Test")
        picked = {
            item.child_instance_uid
            for item in self._lineages_from_parent(context, TEST_ITEMS)
        }
        if any(
            edge.parent_instance_uid in picked
            for edge in self._lineages_to_child(source, "bench_original_biospecimen")
        ):
            raise RevisionConflict("This portion already contributed to the Test")
        for edge in self._lineages_from_parent(context, "signed_held_portion"):
            other = edge.child_instance
            prior = properties(other)["command"]["request"]
            if (
                prior["disposition_euid"] == request["disposition_euid"]
                or prior["source_material_euid"] == source.euid
            ):
                raise RevisionConflict(
                    "Replay the original hold or reconcile the existing disposition"
                )
        self._edge(context, self.receipt, "signed_held_portion")
        self._edge(self.receipt, source, "held_material")
        self._edge(self.receipt, holder, ORIGINAL_HOLDER)
        atlas_ref(
            self,
            self.receipt,
            tenant,
            request["atlas_verification_euid"],
            "commercial_plan_request",
            "bench_verification",
        )
        atlas_ref(
            self,
            self.receipt,
            request["atlas_review_tenant_id"],
            request["atlas_commercial_signed_review_euid"],
            "reconciliation_receipt",
            SIGNED_REVIEW,
        )
        workflow_reference(
            self,
            self.receipt,
            {
                "service": "atlas",
                "object_kind": "portion-disposition",
                "tenant_id": str(tenant),
                "euid": request["disposition_euid"],
                "target_euid_spec_version": request["disposition_spec_version"],
                "revision": request["disposition_revision"],
            },
            "signed_reserve_disposition",
        )
        return {"portion": identity(source), "status": "held"}

    def verified_pick(self, request):
        tenant = request["atlas_test_tenant_id"]
        test = request["atlas_test_euid"]
        stage = request["stage"]
        context, new = claim(
            self,
            FULFILLMENT,
            test_key(tenant, test),
            "Ordered Test " + test,
            {
                "state": "waiting",
                "atlas_test_tenant_id": tenant,
                "atlas_test_euid": test,
                "atlas_review_tenant_id": request["atlas_review_tenant_id"],
                "atlas_verification_euid": request["atlas_verification_euid"],
            },
        )
        # Hold and pick transactions take locks in the same order.
        source, holder = self._verified_input(request)
        if new:
            atlas_ref(self, context, tenant, test, ORDER_TEST_KIND, "bench_test")
        else:
            for edge in self._lineages_from_parent(context, "signed_held_portion"):
                if any(
                    link.child_instance_uid == source.uid
                    for link in self._lineages_from_parent(
                        edge.child_instance, "held_material"
                    )
                ):
                    raise RevisionConflict(
                        "A signed hold cannot be converted into an initial pick"
                    )
        role = request["input_requirement_key"]
        group, new_group = claim(
            self,
            REQUIREMENT,
            key("bloom.input/v1", context.euid, role),
            "Fulfillment input " + role,
            {
                "input_requirement_key": role,
                "required_platforms": sorted(request["required_platforms"]),
                "selection_revision": 0,
            },
        )
        if new_group:
            self._edge(context, group, INPUT_GROUP)
        elif properties(group)["required_platforms"] != sorted(
            request["required_platforms"]
        ):
            raise RevisionConflict(
                "The same required input already has different platform obligations"
            )
        work_key = pick_key(tenant, test, source.euid, stage)
        item_props = {
            "origin": "atlas_verification",
            "state": "ready",
            "stage": stage,
            "work_key": work_key,
            "atlas_test_tenant_id": tenant,
            "atlas_test_euid": test,
            "input_requirement_key": role,
            "biospecimen_euid": source.euid,
        }
        item, new_item = claim(
            self,
            ITEM,
            "bloom.bench.item/v1:" + work_key,
            stage + " · " + source.euid,
            item_props,
        )
        if new_item:
            self._edge(item, source, "bench_source_portion")
            self._edge(item, source, "bench_original_biospecimen")
            self._edge(item, holder, ORIGINAL_HOLDER)
            associate_group(self, context, group, item)
            if self.workset is not None:
                self._edge(self.workset, item, "member_of")
        elif group_for(self, item).uid != group.uid:
            raise RevisionConflict(
                "This physical pick already belongs to a different required input"
            )
        previous = signed_review(self, item)
        if previous is not None:
            prev = properties(previous)["command"]["request"]
            if prev == request:
                return {"item": self._row(item), "fulfillment": context_row(context)}
            if (
                properties(item)["state"] != "ready"
                or properties(context)["state"] != "waiting"
            ):
                raise RevisionConflict(
                    "Review changed after work began or was withdrawn; reconcile the original pick"
                )
        atlas_ref(
            self,
            self.receipt,
            tenant,
            request["atlas_verification_euid"],
            "commercial_plan_request",
            "bench_verification",
        )
        atlas_ref(
            self,
            self.receipt,
            request["atlas_review_tenant_id"],
            request["atlas_commercial_signed_review_euid"],
            "reconciliation_receipt",
            SIGNED_REVIEW,
        )
        old = single_edge(incoming_active(self, item, CURRENT_REVIEW))
        edge = self._edge(self.receipt, item, CURRENT_REVIEW)
        self._close_placement(old, edge)
        if holder.type == "tube":
            update_state(
                self,
                holder,
                ordered_disposition_revision=properties(holder).get(
                    "ordered_disposition_revision", 0
                )
                + 1,
            )
        update_state(
            self,
            item,
            atlas_verification_euid=request["atlas_verification_euid"],
            atlas_commercial_signed_review_euid=request[
                "atlas_commercial_signed_review_euid"
            ],
            atlas_review_tenant_id=request["atlas_review_tenant_id"],
            plan_id=properties(context).get("plan_id"),
        )
        return {"item": self._row(item), "fulfillment": context_row(context)}

    def request_extraction_start(self, request):
        return self._request_first_stage(request, "extraction")

    def request_quant_start(self, request):
        return self._request_first_stage(request, "quant")

    def _request_first_stage(self, request, stage):
        item = self._item(request["item_euid"])
        context = context_for(self, item)
        if (
            context is None
            or properties(item).get("origin") != "atlas_verification"
            or properties(item)["stage"] != stage
        ):
            raise ValueError("Select a verified " + stage + " pick")
        lock_records(self.session, [context, item])
        if properties(item)["state"] not in {"ready", "claimed"}:
            raise RevisionConflict("The selected verified pick is no longer available")
        state = properties(context)["state"]
        if state == "waiting":
            self._edge(context, item, STARTED_WITH)
            self._edge(context, self.receipt, "bench_start_requested_by_operator")
            update_state(
                self,
                context,
                state="requested",
                atlas_verification_euid=properties(item)["atlas_verification_euid"],
                atlas_review_tenant_id=properties(item)["atlas_review_tenant_id"],
            )
        return {"item": self._row(item), "fulfillment": context_row(context)}

    def start_intents(self, state, cursor, limit):
        template = self.template(FULFILLMENT)
        statement = select(generic_instance).where(
            *self._scope(generic_instance),
            generic_instance.template_uid == template.uid,
            generic_instance.is_deleted.is_(False),
            generic_instance.json_addl["properties"]["state"].as_string() == state,
        )
        if cursor:
            statement = statement.where(generic_instance.euid > cursor)
        rows = self.session.scalars(
            statement.order_by(generic_instance.euid).limit(limit + 1)
        ).all()
        return {
            "items": [context_row(obj) for obj in rows[:limit]],
            "next_cursor": rows[limit - 1].euid if len(rows) > limit else None,
        }

    def adopt_plan(self, request):
        context = self._require(request["intent_euid"])
        if identity(context)["template_code"] != FULFILLMENT:
            raise ValueError("Select an ordered Test start intent")
        lock_records(self.session, [context])
        p = properties(context)
        if p.get("plan_id") and p["plan_id"] != request["plan_id"]:
            raise RevisionConflict("Another Plan already owns this Test")
        picks = [
            e.child_instance
            for e in self._lineages_from_parent(context, TEST_ITEMS)
            if properties(e.child_instance).get("origin") == "atlas_verification"
            and properties(e.child_instance)["state"] not in {"cancelled", "abandoned"}
        ]
        if not picks:
            raise RevisionConflict("All verified material picks have been withdrawn")
        if p["state"] == "waiting":
            raise RevisionConflict(
                "An operator must start the first bench stage before a Plan adopts these picks"
            )
        workflow = request.get("workflow_plan")
        if p["state"] == "adopted" and workflow != adopted_workflow(self, context):
            raise RevisionConflict("The adopted workflow binding is immutable")
        if p["state"] != "adopted":
            if workflow is not None:
                for item in picks:
                    review = signed_review(self, item)
                    if review is None or not properties(review)["command"][
                        "request"
                    ].get("method"):
                        raise RevisionConflict(
                            "Every signed workflow pick needs its entry method revision"
                        )
                self._edge(self.receipt, context, "adopted_workflow_plan")
            ekman_plan_ref(self, context, request["plan_id"], workflow)
            update_state(self, context, plan_id=request["plan_id"], state="adopted")
            for item in picks:
                update_state(self, item, plan_id=request["plan_id"])
        return {
            "fulfillment": context_row(context),
            "item_euids": [item.euid for item in picks],
        }

    def withdraw_pick(self, request):
        item = self._item(request["item_euid"])
        context = context_for(self, item)
        if context is None or properties(item).get("origin") != "atlas_verification":
            raise ValueError("Select a pre-Plan verification pick")
        lock_records(self.session, [context, item])
        if (
            properties(context)["state"] != "waiting"
            or properties(item)["state"] != "ready"
        ):
            raise RevisionConflict(
                "Only an unstarted verification pick can be withdrawn"
            )
        update_state(self, item, state=request["disposition"], reason=request["reason"])
        self._edge(item, self.receipt, "withdrawn_by_operator")
        return {"item": self._row(item), "fulfillment": context_row(context)}
