"""Imported-token grant evidence; approved simulated Google responses only."""

import asyncio
import json
import logging
import time

import httpx
import pytest

from stackos_connectors.connectors.google_analytics.integration import GoogleAnalyticsIntegration
from stackos_connectors.errors import IntegrationDownError
from stackos_connectors.probe import AuthMethodProbeContext

TOKEN = "ga-grants-secret-canary"
SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
TOKENINFO = f"https://oauth2.googleapis.com/tokeninfo?access_token={TOKEN}"
SUMMARIES = "https://analyticsadmin.googleapis.com/v1beta/accountSummaries?pageSize=1"


def _integration(client, method="oauth2_access_token"):
    return GoogleAnalyticsIntegration(
        payload=json.dumps({"access_token": TOKEN}).encode(),
        http=client,
        qps_override=1000.0,
        probe_context=AuthMethodProbeContext(auth_method_key=method),
    )


def _evidence(**changes):
    return {"scope": SCOPE, "expires_in": "3600", "exp": str(int(time.time()) + 3600), **changes}


@pytest.mark.asyncio
async def test_imported_token_reports_only_provider_grants(httpx_mock, caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    httpx_mock.add_response(url=TOKENINFO, json=_evidence(scope=f"{SCOPE}  openid {SCOPE}"))
    httpx_mock.add_response(url=SUMMARIES, json={"accountSummaries": [{"name": "accounts/1"}]})
    async with httpx.AsyncClient() as client:
        result = await _integration(client).test_credentials()
    assert result["evidence"] == {"grants": [SCOPE, "openid"]}
    assert result["account_count"] == 1
    assert TOKEN not in json.dumps(result) + caplog.text
    assert "accountSummaries" in caplog.text  # Unrelated HTTPX logging survives.
    requests = httpx_mock.get_requests()
    assert len(requests) == 2
    assert requests[1].headers["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": None},
        {"scope": []},
        {"scope": ""},
        {"scope": " "},
        {"scope": f"{SCOPE}\nopenid"},
        {"scope": f'{SCOPE} "bad"'},
        {"expires_in": 0},
        {"expires_in": True},
        {"expires_in": "1.5"},
        {"expires_in": None},
        {"exp": "1"},
        {"exp": True},
        {"exp": None},
    ],
)
@pytest.mark.asyncio
async def test_invalid_grant_evidence_fails_before_resource_request(httpx_mock, changes):
    httpx_mock.add_response(url=TOKENINFO, json=_evidence(**changes))
    async with httpx.AsyncClient() as client:
        with pytest.raises(IntegrationDownError, match="no valid grant evidence") as caught:
            await _integration(client).test_credentials()
    assert TOKEN not in str(caught.value) + repr(caught.value.data)
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("failure", ["redirect", "denied", "transport", "invalid_json"])
@pytest.mark.asyncio
async def test_tokeninfo_failures_do_not_leak_or_follow_redirects(httpx_mock, caplog, failure):
    caplog.set_level(logging.INFO, logger="httpx")
    logger = logging.getLogger("httpx")
    original_filters = list(logger.filters)
    if failure == "transport":
        httpx_mock.add_exception(httpx.ReadTimeout(TOKENINFO), url=TOKENINFO)
    elif failure == "invalid_json":
        httpx_mock.add_response(url=TOKENINFO, text=TOKEN)
    else:
        httpx_mock.add_response(
            url=TOKENINFO,
            status_code=302 if failure == "redirect" else 400,
            headers={"Location": f"https://elsewhere.test/{TOKEN}"},
            text=TOKEN,
        )
    async with httpx.AsyncClient(follow_redirects=True) as client:
        with pytest.raises(IntegrationDownError) as caught:
            await _integration(client).test_credentials()
    assert TOKEN not in str(caught.value) + repr(caught.value.data) + caplog.text
    assert caught.value.__suppress_context__ or failure != "transport"
    assert logger.filters == original_filters
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("method", ["oauth2_authorization_code", "oauth2", "service-account"])
@pytest.mark.asyncio
async def test_other_saved_methods_do_not_invent_probe_grants(httpx_mock, method):
    httpx_mock.add_response(url=SUMMARIES, json={"accountSummaries": []})
    async with httpx.AsyncClient() as client:
        result = await _integration(client, method).test_credentials()
    assert "evidence" not in result
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.asyncio
async def test_overlapping_probe_cancellation_retains_other_filter(httpx_mock, caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    logger = logging.getLogger("httpx")
    original_filters = list(logger.filters)
    entered = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()
    calls = 0

    async def held(request):
        nonlocal calls
        index = calls
        calls += 1
        entered[index].set()
        await release.wait()
        return httpx.Response(200, json=_evidence())

    httpx_mock.add_callback(held, url=TOKENINFO, is_reusable=True)
    httpx_mock.add_response(url=SUMMARIES, json={"accountSummaries": []})
    async with httpx.AsyncClient() as client:
        first = asyncio.create_task(_integration(client).test_credentials())
        await asyncio.wait_for(entered[0].wait(), 5)
        second = asyncio.create_task(_integration(client).test_credentials())
        await asyncio.wait_for(entered[1].wait(), 5)
        assert len(logger.filters) == len(original_filters) + 2
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert len(logger.filters) == len(original_filters) + 1
        release.set()
        assert (await second)["evidence"]["grants"] == [SCOPE]
    assert logger.filters == original_filters
    assert TOKEN not in caplog.text
