"""Bloom's replaceable print-provider boundary.

The deployment explicitly selects real transport. The provider owns destination
selection, dispatch and its documented outcome.
"""

from __future__ import annotations

from typing import Any, Protocol

from bloom_lims.config import get_settings
from bloom_lims.integrations.zebra_day.client import ZebraDayService


class PrintProvider(Protocol):
    def status(self) -> dict[str, Any]: ...
    def list_labs(self) -> list[str]: ...
    def list_printers(self, *, lab: str) -> list[dict[str, Any]]: ...
    def list_label_profiles(self) -> list[dict[str, Any]]: ...
    def submit_print_job(self, **request: Any) -> dict[str, Any]: ...
    def get_print_job(self, request_id: str) -> dict[str, Any] | None: ...


class AcceptOnlyPrintProvider:
    """An explicit no-dispatch implementation, not a transport fallback."""

    def status(self) -> dict[str, Any]:
        return {
            "provider": "accept-only",
            "dispatch_enabled": False,
            "message": "Printing is disabled. Requests are accepted without sending or queuing a print job.",
        }

    def list_labs(self) -> list[str]:
        return []

    def list_printers(self, *, lab: str) -> list[dict[str, Any]]:
        return []

    def list_label_profiles(self) -> list[dict[str, Any]]:
        return []

    def get_print_job(self, request_id: str) -> dict[str, Any] | None:
        return None

    def submit_print_job(self, **request: Any) -> dict[str, Any]:
        return {
            "success": True,
            "status": "accepted",
            "provider": "accept-only",
            "dispatched": False,
            "queued": False,
            "message": "Print request accepted. No job was sent to a printer service or queued for later delivery.",
            "request": request,
        }


class ZebraDayPrintProvider:
    def __init__(self, settings):
        self.service = ZebraDayService(settings)

    def status(self) -> dict[str, Any]:
        return {
            "provider": "zebra-day",
            "dispatch_enabled": True,
            "message": "Select a printer and label profile.",
        }

    def list_labs(self) -> list[str]:
        return self.service.list_labs()

    def list_printers(self, *, lab: str) -> list[dict[str, Any]]:
        fields = ("printer_euid", "lab", "printer_name", "label_profiles", "status")
        return [
            {key: row[key] for key in fields if key in row}
            for row in self.service.list_printers(lab)
        ]

    def list_label_profiles(self) -> list[dict[str, Any]]:
        return self.service.list_label_profiles()

    def submit_print_job(self, **request: Any) -> dict[str, Any]:
        for key in ("lab", "printer_euid", "label_zpl_style"):
            if not request.get(key):
                raise ValueError("Select a lab, printer and label profile")
        label_fields = request.pop("label_fields")
        return self.service.submit_print_job(**request, **label_fields)

    def get_print_job(self, request_id: str) -> dict[str, Any]:
        return self.service.get_print_job(request_id)


def get_print_provider() -> PrintProvider:
    settings = get_settings()
    if settings.zebra_day.dispatch_enabled:
        return ZebraDayPrintProvider(settings)
    return AcceptOnlyPrintProvider()
