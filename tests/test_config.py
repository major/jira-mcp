"""Check Cloud-only configuration without exposing credentials."""

import json
import subprocess
from unittest.mock import patch

import pytest

from jira_mcp.config import ConfigError, Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Isolate configuration tests from the invoking shell."""
    for name in (
        "JIRA_URL",
        "JIRA_EMAIL",
        "JIRA_API_TOKEN",
        "JIRA_SECRET_TOOL_ATTRIBUTES",
        "JIRA_TIMEOUT",
        "JIRA_ENABLE_ISSUE_CREATION",
        "JIRA_ENABLE_ISSUE_EDITS",
        "JIRA_ATTACHMENT_DIRECTORIES",
        "JIRA_ATTACHMENT_MAX_BYTES",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults_and_secret_repr(monkeypatch):
    """Normalize the site URL and exclude the secret from repr."""
    monkeypatch.setenv("JIRA_URL", "https://example.atlassian.net/")
    monkeypatch.setenv("JIRA_EMAIL", "reader@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "hidden-secret")

    settings = Settings.from_env()

    assert settings.url == "https://example.atlassian.net"
    assert settings.timeout == float("30")
    assert settings.enable_issue_creation is False
    assert settings.enable_issue_edits is False
    assert settings.attachment_directories == ()
    assert settings.attachment_max_bytes == 10 * 1024 * 1024
    assert "hidden-secret" not in repr(settings)


@pytest.mark.parametrize(("value", "enabled"), [("TRUE", True), ("false", False)])
def test_edit_setting(cloud_env, monkeypatch, value, enabled):
    """Parse the edit gate independently and case-insensitively."""
    monkeypatch.setenv("JIRA_ENABLE_ISSUE_EDITS", value)

    settings = Settings.from_env()

    assert settings.enable_issue_edits is enabled


def test_invalid_edit_setting_is_safe(cloud_env, monkeypatch):
    """Report an invalid edit setting without its value."""
    monkeypatch.setenv("JIRA_ENABLE_ISSUE_EDITS", "secret-value")

    with pytest.raises(ConfigError) as error:
        Settings.from_env()

    assert "JIRA_ENABLE_ISSUE_EDITS" in str(error.value)
    assert "secret-value" not in str(error.value)


@pytest.fixture
def cloud_env(monkeypatch):
    """Provide valid Cloud credentials so each test changes only the setting under test."""
    monkeypatch.setenv("JIRA_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "reader@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "hidden-secret")


@pytest.mark.parametrize(("value", "expected"), [("true", True), ("TRUE", True), ("false", False), ("FaLsE", False)])
def test_issue_creation_setting(cloud_env, monkeypatch, value, expected):
    """Accept only explicit case-insensitive boolean issue creation settings."""
    monkeypatch.setenv("JIRA_ENABLE_ISSUE_CREATION", value)

    settings = Settings.from_env()

    assert settings.enable_issue_creation is expected


@pytest.mark.parametrize("value", ["", "yes", "1", "test-secret", " true "])
def test_invalid_issue_creation_setting_is_safe(cloud_env, monkeypatch, value):
    """Reject ambiguous settings without echoing their values."""
    monkeypatch.setenv("JIRA_ENABLE_ISSUE_CREATION", value)

    with pytest.raises(ConfigError, match="JIRA_ENABLE_ISSUE_CREATION") as error:
        Settings.from_env()

    assert "test-secret" not in str(error.value)
    assert "hidden-secret" not in str(error.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.atlassian.net",
        "https://user:secret@example.atlassian.net",
        "https://example.atlassian.net/?secret=yes",
        "https://example.atlassian.net/#secret",
        "https://jira.example.com",
        "https://example.atlassian.net/rest/api/3",
        "https://api.atlassian.com/ex/jira",
        "https://api.atlassian.com/ex/jira/id/extra",
        "https://example.atlassian.net:8443",
        "https://[broken",
    ],
)
def test_invalid_cloud_urls(monkeypatch, url):
    """Reject unsupported URLs without repeating their contents."""
    monkeypatch.setenv("JIRA_URL", url)
    monkeypatch.setenv("JIRA_EMAIL", "reader@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "secret")

    with pytest.raises(ConfigError, match="JIRA_URL") as error:
        Settings.from_env()

    assert "secret" not in str(error.value)


@pytest.mark.parametrize("timeout", ["0", "-1", "nan", "inf", "nope"])
def test_invalid_timeout(monkeypatch, timeout):
    """Accept only finite positive request timeouts."""
    monkeypatch.setenv("JIRA_URL", "https://example.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "reader@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "secret")
    monkeypatch.setenv("JIRA_TIMEOUT", timeout)

    with pytest.raises(ConfigError, match="JIRA_TIMEOUT"):
        Settings.from_env()


def test_missing_settings():
    """Name required variables without leaking their values."""
    with pytest.raises(ConfigError, match=r"JIRA_URL.*JIRA_EMAIL.*JIRA_API_TOKEN"):
        Settings.from_env()


def test_secret_tool_fallback(cloud_env, monkeypatch):
    """Look up custom attributes as literal arguments only when the token is blank."""
    monkeypatch.setenv("JIRA_SECRET_TOOL_ATTRIBUTES", '{"service":"my jira","account":"-work"}')
    with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout="keyring-token\n")) as run:
        assert Settings.from_env().token == "hidden-secret"  # noqa: S105 - Fixture value.
        run.assert_not_called()
        monkeypatch.setenv("JIRA_API_TOKEN", " ")
        settings = Settings.from_env()

    assert settings.token == "keyring-token"  # noqa: S105 - Fixture value.
    assert "keyring-token" not in repr(settings)
    assert run.call_args.args == (["secret-tool", "lookup", "--", "service", "my jira", "account", "-work"],)


@pytest.mark.parametrize("attributes", ["not-json", "{}", "[]", '{"":"x"}', '{"key":1}', '{"key":"\\u0000"}'])
def test_invalid_secret_tool_attributes(cloud_env, monkeypatch, attributes):
    """Reject unusable lookup attributes before starting a process."""
    monkeypatch.delenv("JIRA_API_TOKEN")
    monkeypatch.setenv("JIRA_SECRET_TOOL_ATTRIBUTES", attributes)
    with patch("subprocess.run") as run, pytest.raises(ConfigError, match="JIRA_SECRET_TOOL_ATTRIBUTES"):
        Settings.from_env()
    run.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError("private"),
        subprocess.CalledProcessError(1, "private"),
        subprocess.TimeoutExpired("private", 5),
        None,
    ],
)
def test_secret_tool_failure(cloud_env, monkeypatch, failure):
    """Keep lookup failures and empty results actionable without exposing details."""
    monkeypatch.delenv("JIRA_API_TOKEN")
    monkeypatch.setenv("JIRA_SECRET_TOOL_ATTRIBUTES", '{"account":"private"}')
    with (
        patch("subprocess.run", side_effect=failure, return_value=subprocess.CompletedProcess([], 0, stdout="\n")),
        pytest.raises(ConfigError, match="secret-tool") as error,
    ):
        Settings.from_env()
    assert "private" not in str(error.value)


def test_attachment_settings(cloud_env, monkeypatch, tmp_path):
    """Load explicit roots and the per-file limit without requiring roots to exist."""
    roots = [str(tmp_path / "missing"), str(tmp_path / "other")]
    monkeypatch.setenv("JIRA_ATTACHMENT_DIRECTORIES", json.dumps(roots))
    monkeypatch.setenv("JIRA_ATTACHMENT_MAX_BYTES", "1")
    settings = Settings.from_env()
    assert settings.attachment_directories == tuple(roots)
    assert settings.attachment_max_bytes == 1


@pytest.mark.parametrize(
    "value", ["test-secret", "{}", "[1]", '[""]', '["relative"]', '["/"]', '["//"]', '["//."]', '["/x/../test-secret"]']
)
def test_invalid_attachment_roots_are_safe(cloud_env, monkeypatch, value):
    """Reject unsafe root configuration without echoing its contents."""
    monkeypatch.setenv("JIRA_ATTACHMENT_DIRECTORIES", value)
    with pytest.raises(ConfigError, match="JIRA_ATTACHMENT_DIRECTORIES") as error:
        Settings.from_env()
    assert "test-secret" not in str(error.value)


@pytest.mark.parametrize("value", ["0", "-1", "104857601", "test-secret", "1.5"])
def test_invalid_attachment_limit_is_safe(cloud_env, monkeypatch, value):
    """Reject invalid size limits without leaking configured values."""
    monkeypatch.setenv("JIRA_ATTACHMENT_MAX_BYTES", value)
    with pytest.raises(ConfigError, match="JIRA_ATTACHMENT_MAX_BYTES") as error:
        Settings.from_env()
    assert "test-secret" not in str(error.value)


def test_attachment_limit_upper_bound(cloud_env, monkeypatch):
    """Accept the maximum configured per-file limit."""
    monkeypatch.setenv("JIRA_ATTACHMENT_MAX_BYTES", "104857600")
    assert Settings.from_env().attachment_max_bytes == 100 * 1024 * 1024
