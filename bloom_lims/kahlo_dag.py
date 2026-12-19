"""Tenant-scoped reads of Bloom's native TapDB DAG.

The standard TapDB mount uses the entire service principal's database scope.
These GETs use Bloom's own scoped read transaction and TapDB's native v2
builders. Every ORM read in this session, including aliased targets and
lineage loads, is limited before projection and pagination.
"""

from __future__ import annotations

from contextlib import contextmanager

from daylily_tapdb.models.instance import generic_instance
from daylily_tapdb.models.lineage import generic_instance_lineage
from daylily_tapdb.models.template import generic_template
from daylily_tapdb.security_context import Attribution
from daylily_tapdb.services.graph_payloads import (
    DagV2GraphContractError,
    GraphLineageReader,
    build_graph_v2_payload,
    build_object_detail_v2_payload,
)
from daylily_tapdb.services.object_lookup import find_object_by_euid
from daylily_tapdb.services.object_search import (
    search_external_reference_sources,
    search_objects,
)
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.security.utils import get_authorization_scheme_param
from sqlalchemy import and_, event, or_
from sqlalchemy.orm import with_loader_criteria
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from bloom_lims.attribution import (
    current_attribution,
    request_identity_id,
    verified_token,
)
from bloom_lims.auth.kahlo import KAHLO_PREFIX, registered_binding
from bloom_lims.auth.native import native_authorization
from bloom_lims.gui.web_session import public_origin
from bloom_lims.native_runtime import database_session


def _restrict(session):
    tenant = session.info["tenant_id"]
    domain = session.info["domain_code"]
    owner = session.info["owner_repo_name"]
    tenant_key = str(tenant)

    # Callable criteria bind to the actual mapper, including the separate
    # external_source and external_reference aliases used by native search.
    def local(model):
        return and_(
            model.tenant_id == tenant,
            model.domain_code == domain,
            model.issuer_app_code == owner,
            model.category != "actor",
            model.is_deleted.is_(False),
        )

    def assertion_instance(model):
        # TapDB stores tapdb_object identifiers in the shared registry. They
        # may contribute to an authorized assertion, never to a root or walk.
        return and_(
            model.domain_code == domain,
            model.issuer_app_code == owner,
            model.is_deleted.is_(False),
            model.category != "actor",
            or_(
                model.tenant_id == tenant,
                and_(
                    model.tenant_id.is_(None),
                    model.category == "reference",
                    model.type == "external_identifier",
                    model.subtype == "tapdb_object",
                    model.json_addl["properties"]["target_tenant_id"].astext
                    == tenant_key,
                ),
            ),
        )

    def assertion_template(model):
        # Native XRF projection validates the exact core template and revision.
        return and_(
            model.domain_code == domain,
            model.issuer_app_code == owner,
            model.is_deleted.is_(False),
            model.category != "actor",
            or_(
                model.tenant_id == tenant,
                and_(
                    model.tenant_id.is_(None),
                    model.category == "reference",
                    model.type == "external_identifier",
                ),
            ),
        )

    edge = generic_instance_lineage
    source = and_(
        edge.tenant_id == tenant,
        edge.domain_code == domain,
        edge.issuer_app_code == owner,
        edge.is_deleted.is_(False),
        edge.parent_instance.has(local(generic_instance)),
    )
    destination = edge.child_instance.has(local(generic_instance))
    asserted = and_(
        edge.json_addl["properties"]["approved_global_link"].astext == "true",
        edge.child_instance.has(assertion_instance(generic_instance)),
    )

    def criteria(instance, template, endpoint):
        return tuple(
            with_loader_criteria(
                model, predicate, include_aliases=True, propagate_to_loaders=False
            )
            for model, predicate in (
                (generic_instance, instance),
                (generic_template, template),
                (edge, and_(source, endpoint)),
            )
        )

    traversal = criteria(local, local, destination)
    assertions = criteria(
        assertion_instance, assertion_template, or_(destination, asserted)
    )

    @event.listens_for(session, "do_orm_execute")
    def tenant_only(state):
        if not state.is_select or not state.is_orm_statement:
            raise HTTPException(
                403, "Only tenant-scoped native DAG reads are permitted"
            )
        filters = assertions if session.info.get("dag_assertions") else traversal
        state.statement = state.statement.options(*filters)


@contextmanager
def _assertions(session):
    session.info["dag_assertions"] = True
    try:
        yield
    finally:
        del session.info["dag_assertions"]


class _TenantLineageReader(GraphLineageReader):
    def materialize(self, nodes, edges):
        # Only hydrate nodes and edges admitted by the tenant walk. Its
        # adjacency cache never sees registry rows, so a fresh native batch
        # projects the retained sources' assertions and exact core templates.
        with _assertions(self.session):
            references = GraphLineageReader(self.session)
            references.materialize(nodes, edges)
            self.outgoing = references.outgoing


def _kahlo_auth(request: Request):
    try:
        binding = registered_binding()
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from exc
    if binding is None:
        raise HTTPException(403, "Kahlo graph access is not enabled")
    _, token = get_authorization_scheme_param(request.headers["authorization"])
    tenant = binding.tenant_id
    request_id = request_identity_id()
    verifier = Attribution(
        "service",
        public_origin() + "/auth/api-token",
        "bloom-api-token-authenticator",
        "bloom",
        request_id,
        request_id,
    )
    try:
        with database_session(
            actor=verifier, tenant_id=tenant, read_only=True
        ) as session:
            credential = native_authorization(
                session, tenant_id=tenant
            ).validate_graph_token(token)
    except (LookupError, PermissionError, ValueError):
        raise HTTPException(
            403, "A current Kahlo graph grant for this tenant is required"
        ) from None
    request.state.auth_mode = "kahlo_dag"
    request.state.tenant_id = tenant
    verified_token(credential)


def _object(session, euid):
    try:
        obj, kind = find_object_by_euid(session, euid)
    except ValueError:
        raise HTTPException(422, "Invalid object identifier") from None
    if obj is None or kind is None:
        raise HTTPException(404, "object_not_owned")
    return obj, kind


def _routes(manifest, authenticate):
    reader = FastAPI(
        openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False
    )
    limits = manifest.limits

    def _reader(request: Request, _identity=Depends(authenticate)):
        tenant = request.state.tenant_id
        selected = request.headers.getlist("X-DAYLILY-Tenant-ID")
        if selected and selected != [str(tenant)]:
            raise HTTPException(
                403, "The graph tenant must match the authenticated reader"
            )
        with database_session(
            actor=current_attribution(), tenant_id=tenant, read_only=True
        ) as session:
            _restrict(session)
            yield session

    @reader.get("/api/dag/manifest")
    def contract(_session=Depends(_reader)):
        return manifest.to_dict()

    @reader.get("/api/dag/v2/object/{euid}")
    def detail(euid: str, session=Depends(_reader)):
        obj, kind = _object(session, euid)
        try:
            outgoing = None
            if kind == "instance":
                lineage = _TenantLineageReader(session)
                lineage.materialize([obj], [])
                outgoing = lineage.outgoing[int(obj.uid)]
            return build_object_detail_v2_payload(
                obj,
                record_type=kind,
                service_id=manifest.service_id,
                outbound_lineages=outgoing,
            )
        except (DagV2GraphContractError, ValueError) as exc:
            raise HTTPException(409, f"invalid_local_graph_contract: {exc}") from exc

    @reader.get("/api/dag/v2/data")
    def graph(
        start_euid: str,
        depth: int = Query(0, ge=0, le=limits.max_depth),
        max_nodes: int = Query(limits.max_nodes, ge=1, le=limits.max_nodes),
        session=Depends(_reader),
    ):
        obj, kind = _object(session, start_euid)
        try:
            return build_graph_v2_payload(
                obj,
                record_type=kind,
                service_id=manifest.service_id,
                depth=depth,
                max_nodes=max_nodes,
                lineage_reader=_TenantLineageReader(session),
                tenant_scope=frozenset({str(session.info["tenant_id"])}),
            )
        except (DagV2GraphContractError, ValueError) as exc:
            raise HTTPException(409, f"invalid_local_graph_contract: {exc}") from exc

    @reader.get("/api/dag/v2/search")
    def search(
        request: Request,
        limit: int = Query(25, ge=1, le=limits.max_search_page_size),
        cursor: str = "",
        session=Depends(_reader),
    ):
        params = {
            key: value for key, value in request.query_params.items() if value != ""
        }
        params.pop("limit", None)
        params.pop("cursor", None)
        tenant = str(session.info["tenant_id"])
        if params.pop("tenant_id", tenant) != tenant:
            raise HTTPException(403, "Search is restricted to the authenticated tenant")
        external = {
            "external_service_id",
            "external_object_euid",
            "external_euid_spec_version",
            "external_namespace",
            "external_kind",
            "external_value",
            "external_relationship_type",
        }
        generic = {
            "q",
            "euid",
            "name_like",
            "euid_like",
            "text_strategy",
            "record_type",
            "category",
            "type",
            "subtype",
            "relationship_type",
        }
        options = {
            "service_name": manifest.service_id,
            "limit": limit,
            "cursor": cursor,
        }
        try:
            if external.intersection(params):
                if (
                    params.pop("record_type", "") != "instance"
                    or set(params) - external
                ):
                    raise ValueError(
                        "Use the instance filter with one exact external target"
                    )
                with _assertions(session):
                    result = search_external_reference_sources(
                        session, **options, **params
                    )
            else:
                if set(params) - generic:
                    raise ValueError("Unknown graph search filter")
                result = search_objects(
                    session,
                    **options,
                    tenant_id=tenant,
                    type_name=params.pop("type", ""),
                    **params,
                )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        for row in result["items"]:
            for key in ("system", "service", "kind"):
                row.pop(key, None)
            row["service_id"] = manifest.service_id
            row["href"] = f"/api/dag/v2/object/{row['euid']}"
            row["graph_href"] = f"/api/dag/v2/data?start_euid={row['euid']}"
        result["meta"] = {
            "contract": manifest.contract,
            "service_id": manifest.service_id,
            "ownership_proof": False,
        }
        return result

    return reader


class TenantGraphDispatch:
    """An explicit tenant narrows an existing native grant. It never selects the actor."""

    def __init__(self, app, *, manifest, native_auth):
        self.app = app
        self.dedicated = _routes(manifest, _kahlo_auth)
        self.native = _routes(manifest, native_auth)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            values = headers.getlist("authorization")
            credentials = [get_authorization_scheme_param(value) for value in values]
            dedicated = any(token.startswith(KAHLO_PREFIX) for _, token in credentials)
            graph = scope["path"].startswith("/api/dag/")
            if dedicated or (graph and "x-daylily-tenant-id" in headers):
                if (
                    len(credentials) != 1
                    or credentials[0][0].lower() != "bearer"
                    or scope["method"] != "GET"
                    or not graph
                ):
                    return await JSONResponse(
                        {
                            "detail": "Only authenticated tenant graph reads are permitted"
                        },
                        status_code=403,
                    )(scope, receive, send)
                reader = self.dedicated if dedicated else self.native
                return await reader(scope, receive, send)
        return await self.app(scope, receive, send)
