"""View-owned labware layout attributes; never rewrite producer records/history.

This host extension uses the released TapDB saved-view permissions and native
revision operations. The native view definition remains independently valid.
"""

from copy import deepcopy
from typing import Literal

from daylily_tapdb.gui.router import require_tapdb_gui_user
from daylily_tapdb.revisions import (
    RevisionConflict,
    apply_guarded_fields,
    lock_records,
    require_revision,
)
from daylily_tapdb.services.object_operations import ObjectSelector, resolve_object
from daylily_tapdb.services.saved_queries import SavedQueryService
from daylily_tapdb.web.runtime import get_db
from daylily_tapdb.web.saved_queries import _principal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Target(StrictModel):
    service_id: str = Field(min_length=1)
    euid: str = Field(min_length=1)


class Stage(StrictModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    display_at: AwareDatetime


class Lane(StrictModel):
    id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    y: float = Field(allow_inf_nan=False)


class Placement(StrictModel):
    target: Target
    stage_id: str
    lane_id: str
    order: int = Field(default=0, ge=0)
    x_offset: float = Field(default=0, allow_inf_nan=False)
    y_offset: float = Field(default=0, allow_inf_nan=False)


class OperationTime(StrictModel):
    service_id: str
    operation_id: str
    stage_id: str


class UngroupedChangeTime(StrictModel):
    """An explicitly selected native change that has no operation identity."""

    service_id: str
    operation_id: Literal[None]
    recorded_at: AwareDatetime
    stage_id: str


class Exposure(StrictModel):
    target: Target
    stage_id: str


class Presentation(StrictModel):
    contract: Literal["dayhoff.labware-presentation/v1"]
    clock: Literal["recorded", "example"]
    compact: bool
    stages: list[Stage]
    lanes: list[Lane]
    placements: list[Placement]
    operation_times: list[OperationTime | UngroupedChangeTime]
    exposures: list[Exposure]


class EditPresentation(StrictModel):
    expected_revision: int = Field(ge=0)
    presentation: Presentation | None


def presentation_router(*, config_path, executors):
    router = APIRouter(tags=["labware presentation"])

    @router.put("/api/dag-views/{euid}/labware-presentation")
    def edit(
        euid: str, payload: EditPresentation, user=Depends(require_tapdb_gui_user)
    ):
        try:
            presentation = payload.presentation
            if presentation is not None:
                stages = {item.id for item in presentation.stages}
                lanes = {item.id for item in presentation.lanes}
                if len(stages) != len(presentation.stages) or len(lanes) != len(
                    presentation.lanes
                ):
                    raise ValueError("Stage and lane identities must be unique")
                for item in [
                    *presentation.placements,
                    *presentation.operation_times,
                    *presentation.exposures,
                ]:
                    if item.stage_id not in stages:
                        raise ValueError(
                            "Every presentation assignment must name a declared stage"
                        )
                if any(item.lane_id not in lanes for item in presentation.placements):
                    raise ValueError("Every placement must name a declared lane")
            with get_db(config_path) as conn:
                conn.app_username = user["username"]
                principal = _principal(user, conn)
                with conn.session_scope(
                    commit=True, isolation_level="REPEATABLE READ"
                ) as session:
                    service = SavedQueryService(
                        session,
                        domain_code=conn._bundle.cfg["domain_code"],
                        owner_repo_name=conn._bundle.cfg["owner_repo_name"],
                        principal=principal,
                        executors=executors,
                    )
                    view = service.get("view", euid)
                    if not view["can_edit"]:
                        raise PermissionError(
                            "Only the view creator or a tenant administrator may edit"
                        )
                    obj, _ = resolve_object(
                        session, ObjectSelector(euid=euid, record_type="instance")
                    )
                    lock_records(session, [obj])
                    require_revision(obj, payload.expected_revision)
                    data = deepcopy(obj.json_addl)
                    if presentation is None:
                        data["properties"].pop("labware_presentation", None)
                    else:
                        data["properties"]["labware_presentation"] = (
                            presentation.model_dump(mode="json")
                        )
                    apply_guarded_fields(
                        session,
                        obj,
                        {"json_addl": data},
                        expected_revision=payload.expected_revision,
                    )
                    return service.get("view", euid)
        except RevisionConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc

    return router
