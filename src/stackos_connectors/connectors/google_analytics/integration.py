"""Google Analytics 4 integration wrapper."""

from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from stackos_connectors.errors import IntegrationDownError
from stackos_connectors.probe import AuthProbeEvidence
from stackos_connectors.shared.base import BaseIntegration, IntegrationCallResult
from stackos_connectors.shared.google.oauth import (
    google_access_token,
    google_bearer_headers,
    parse_google_oauth_payload,
)


class _TokenInfoLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # HTTPX logs request URLs at INFO; tokeninfo carries a secret query.
        return not any(
            isinstance(arg, httpx.URL)
            and arg.host == "oauth2.googleapis.com"
            and arg.path == "/tokeninfo"
            for arg in (record.args if isinstance(record.args, tuple) else ())
        )


class GoogleAnalyticsIntegration(BaseIntegration):
    """Wrapper for GA4 Admin and Data API read calls."""

    kind = "google-analytics"
    vendor = "google-analytics"
    default_qps = 1.0

    ADMIN_BASE_URL = "https://analyticsadmin.googleapis.com/v1beta"
    DATA_BASE_URL = "https://analyticsdata.googleapis.com/v1beta"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._oauth_payload = parse_google_oauth_payload(self.payload, provider=self.vendor)

    def _headers(self) -> dict[str, str]:
        return google_bearer_headers(
            self._oauth_payload,
            provider=self.vendor,
        )

    @staticmethod
    def property_path(property_ref: str) -> str:
        if property_ref.startswith("properties/"):
            return "/".join(quote(part, safe="") for part in property_ref.split("/"))
        return f"properties/{quote(property_ref, safe='')}"

    async def account_summaries_list(
        self,
        *,
        page_size: int | None = None,
        page_token: str | None = None,
    ) -> IntegrationCallResult:
        params: dict[str, Any] = {}
        if page_size is not None:
            params["pageSize"] = page_size
        if page_token:
            params["pageToken"] = page_token
        return await self.call(
            op="account_summaries.list",
            method="GET",
            url=f"{self.ADMIN_BASE_URL}/accountSummaries",
            params=params or None,
            headers=self._headers(),
        )

    async def metadata_get(self, *, property_ref: str) -> IntegrationCallResult:
        property_path = self.property_path(property_ref)
        return await self.call(
            op="properties.metadata.get",
            method="GET",
            url=f"{self.DATA_BASE_URL}/{property_path}/metadata",
            headers=self._headers(),
        )

    async def run_report(
        self,
        *,
        property_ref: str,
        request_body: dict[str, Any],
    ) -> IntegrationCallResult:
        property_path = self.property_path(property_ref)
        return await self.call(
            op="properties.run_report",
            method="POST",
            url=f"{self.DATA_BASE_URL}/{property_path}:runReport",
            json_body=request_body,
            headers=self._headers(),
        )

    async def run_realtime_report(
        self,
        *,
        property_ref: str,
        request_body: dict[str, Any],
    ) -> IntegrationCallResult:
        property_path = self.property_path(property_ref)
        return await self.call(
            op="properties.run_realtime_report",
            method="POST",
            url=f"{self.DATA_BASE_URL}/{property_path}:runRealtimeReport",
            json_body=request_body,
            headers=self._headers(),
        )

    async def _access_token_grants(self) -> list[str]:
        # Diagnostic only: https://docs.cloud.google.com/docs/authentication/token-types#user-access-tokens
        token = google_access_token(self._oauth_payload, provider=self.vendor)
        logger = logging.getLogger("httpx")
        log_filter = _TokenInfoLogFilter()
        logger.addFilter(log_filter)
        try:
            await self._bucket().acquire(1)
            response = await self._http.get(
                "https://oauth2.googleapis.com/tokeninfo",
                params={"access_token": token},
                follow_redirects=False,
                timeout=self._timeout or 30.0,
            )
        except httpx.HTTPError:
            raise IntegrationDownError(
                "Google token inspection failed.",
                data={"stage": "test", "reason_code": "tokeninfo_transport_error"},
            ) from None
        finally:
            logger.removeFilter(log_filter)
        if response.status_code != 200:
            raise IntegrationDownError(
                "Google token inspection failed.",
                data={"status": response.status_code, "stage": "test"},
            )
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}
        scope = data.get("scope")
        expires_in = data.get("expires_in")
        expiry = data.get("exp")
        # OAuth scope-token grammar (RFC 6749); never accept coercions or a
        # requested-scope fallback as evidence of a provider-returned grant.
        if (
            not isinstance(scope, str)
            or re.fullmatch(r"[\x21\x23-\x5B\x5D-\x7E]+(?: +[\x21\x23-\x5B\x5D-\x7E]+)*", scope)
            is None
            or type(expires_in) not in (str, int)
            or re.fullmatch(r"[0-9]+", str(expires_in)) is None
            or int(expires_in) <= 0
            or type(expiry) not in (str, int)
            or re.fullmatch(r"[0-9]+", str(expiry)) is None
            or int(expiry) <= time.time()
        ):
            raise IntegrationDownError(
                "Google token inspection returned no valid grant evidence.",
                data={"stage": "test", "reason_code": "invalid_tokeninfo_evidence"},
            )
        return sorted(set(scope.split(" ")) - {""})

    async def test_credentials(self) -> dict[str, Any]:
        grants = None
        if self.probe_context and self.probe_context.auth_method_key == "oauth2_access_token":
            grants = await self._access_token_grants()
        result = await self.account_summaries_list(page_size=1)
        data = result.data if isinstance(result.data, dict) else {}
        summaries_raw = data.get("accountSummaries")
        summaries = summaries_raw if isinstance(summaries_raw, list) else []
        return {
            "ok": True,
            "vendor": self.vendor,
            "account_count": len(summaries),
            "has_next_page": bool(data.get("nextPageToken")),
            **(
                {"evidence": AuthProbeEvidence(grants=grants).model_dump(exclude_none=True)}
                if grants is not None
                else {}
            ),
        }


__all__ = ["GoogleAnalyticsIntegration"]
