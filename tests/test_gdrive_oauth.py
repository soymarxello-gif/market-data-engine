from __future__ import annotations

import pytest

from scripts import gdrive_sync
from scripts.gdrive_sync import oauth_credentials_from_env, oauth_service


def test_oauth_credentials_from_env_reads_required_variables():
    creds = oauth_credentials_from_env(
        {
            "GOOGLE_OAUTH_CLIENT_ID": "client-id",
            "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
            "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-token",
        }
    )

    assert creds.client_id == "client-id"
    assert creds.client_secret == "client-secret"
    assert creds.refresh_token == "refresh-token"
    assert creds.token_uri == gdrive_sync.OAUTH_TOKEN_URI
    assert "https://www.googleapis.com/auth/drive" in creds.scopes


def test_oauth_credentials_from_env_honors_custom_token_uri():
    creds = oauth_credentials_from_env(
        {
            "GOOGLE_OAUTH_CLIENT_ID": "client-id",
            "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
            "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-token",
            "GOOGLE_OAUTH_TOKEN_URI": "https://example.com/token",
        }
    )

    assert creds.token_uri == "https://example.com/token"


def test_oauth_credentials_from_env_requires_all_variables():
    with pytest.raises(RuntimeError, match="GOOGLE_OAUTH_CLIENT_ID"):
        oauth_credentials_from_env(
            {
                "GOOGLE_OAUTH_CLIENT_SECRET": "client-secret",
                "GOOGLE_OAUTH_REFRESH_TOKEN": "refresh-token",
            }
        )


def test_oauth_service_builds_drive_with_oauth_credentials(monkeypatch):
    fake_creds = object()
    build_args = {}

    monkeypatch.setattr(
        gdrive_sync,
        "oauth_credentials_from_env",
        lambda environ=None: fake_creds,
    )

    def fake_build(name, version, credentials, cache_discovery):
        build_args.update(
            name=name,
            version=version,
            credentials=credentials,
            cache_discovery=cache_discovery,
        )
        return "drive-service"

    monkeypatch.setattr("googleapiclient.discovery.build", fake_build)

    svc = oauth_service()

    assert svc == "drive-service"
    assert build_args == {
        "name": "drive",
        "version": "v3",
        "credentials": fake_creds,
        "cache_discovery": False,
    }
