"""Bloom's HTTP adapter to the published ZebraDay printer and print-job API.

Contract: Daylily-Informatics/zebra_day, numeric release 9.0.2,
``zebra_day/client.py`` ZebraDayApiClient. Zebra owns printers and print receipts;
Bloom never sends to a printer socket or infers physical delivery.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from bloom_lims.config import BloomSettings, get_settings


class ZebraDayIntegrationError(RuntimeError):
    """The explicitly configured ZebraDay service cannot be used."""


class ZebraDayService:
    """Delegate to Zebra's canonical API without a server-package dependency."""

    def __init__(self, settings: BloomSettings | None = None):
        self.settings = settings or get_settings()
        self.config = self.settings.zebra_day

    def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        if not self.config.base_url:
            raise ZebraDayIntegrationError("zebra_day.base_url is not configured")
        if not self.config.token:
            raise ZebraDayIntegrationError("zebra_day.token is not configured")
        with httpx.Client(
            base_url=self.config.base_url.rstrip("/"),
            headers={
                "accept": "application/json",
                "authorization": f"Bearer {self.config.token}",
            },
            timeout=self.config.timeout_seconds,
            verify=self.config.verify_ssl,
            follow_redirects=False,
        ) as client:
            response = client.request(method, path, **kwargs)
            response.raise_for_status()
            return response.json()

    def list_labs(self) -> list[str]:
        return self._json("GET", "/api/v1/labs")

    def list_printers(self, lab: str) -> list[dict[str, Any]]:
        return self._json("GET", f"/api/v1/labs/{quote(lab, safe='')}/printers")

    def list_label_profiles(self) -> list[dict[str, Any]]:
        return self._json("GET", "/api/v1/label-profiles")

    def get_print_job(self, request_id: str) -> dict[str, Any]:
        return self._json("GET", "/api/v1/print/jobs/" + quote(request_id, safe=""))

    def submit_print_job(
        self,
        *,
        lab: str,
        printer_euid: str,
        label_zpl_style: str,
        euid: str,
        alt_a: str = "",
        alt_b: str = "",
        alt_c: str = "",
        alt_d: str = "",
        alt_e: str = "",
        alt_f: str = "",
        copies: int = 1,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return self._json(
            "POST",
            "/api/v1/print",
            json={
                "lab": lab,
                "printer_euid": printer_euid,
                "label_zpl_style": label_zpl_style,
                "uid_barcode": euid,
                "alt_a": alt_a,
                "alt_b": alt_b,
                "alt_c": alt_c,
                "alt_d": alt_d,
                "alt_e": alt_e,
                "alt_f": alt_f,
                "copies": copies,
                "request_id": request_id,
            },
        )
