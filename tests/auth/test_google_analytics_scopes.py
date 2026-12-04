import pytest

from stackos_connectors import auth

READ = "https://www.googleapis.com/auth/analytics.readonly"
FULL = "https://www.googleapis.com/auth/analytics"
EDIT = "https://www.googleapis.com/auth/analytics.edit"


@pytest.mark.parametrize(
    ("connector", "required", "granted", "expected"),
    [
        ("google-analytics", READ, {FULL}, True),
        ("google-analytics", READ, {READ}, True),
        ("google-analytics", FULL, {FULL}, True),
        ("google-analytics", FULL, {READ}, False),
        ("google-analytics", READ, {EDIT}, False),
        ("google-analytics", READ, {"openid"}, False),
        ("google-analytics", READ, set(), False),
        ("google-analytics", EDIT, {FULL}, False),
        ("google-analytics", "invented", {FULL}, False),
        ("google-search-console", READ, {FULL}, False),
        ("google-ads", READ, {FULL}, False),
        ("unknown", READ, {FULL}, False),
    ],
)
def test_analytics_scope_compatibility_is_one_way_and_provider_specific(
    connector, required, granted, expected
):
    assert auth.scope_satisfies(connector, required, granted) is expected
