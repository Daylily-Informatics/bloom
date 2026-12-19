"""Shared native authorization transaction for admin/self-service endpoints."""

from contextlib import contextmanager
from dataclasses import replace

from daylily_tapdb.revisions import RevisionConflict
from fastapi import HTTPException

from bloom_lims.attribution import current_attribution
from bloom_lims.auth.native import native_authorization
from bloom_lims.native_runtime import database_session


@contextmanager
def authorization_for(user):
    try:
        with database_session(
            actor=current_attribution(), tenant_id=user.tenant_id
        ) as session:
            service = native_authorization(session, tenant_id=user.tenant_id)
            principal = service.resolve_principal(user.user_id)
            # A delegated token cannot recover its owner's uncapped privileges.
            actor = replace(principal, roles=user.roles, permissions=user.permissions)
            yield service, actor
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
