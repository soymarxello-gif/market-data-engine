from __future__ import annotations

from scripts import gdrive_sync
from scripts.gdrive_sync import download_prefix, prune_revisions


class _Request:
    def __init__(self, payload=None):
        self.payload = payload or {}

    def execute(self):
        return self.payload


class _Revisions:
    def __init__(self, revisions):
        self.items = list(revisions)
        self.deleted = []

    def list(self, **_kwargs):
        return _Request({"revisions": list(self.items)})

    def delete(self, *, fileId, revisionId):
        self.deleted.append((fileId, revisionId))
        return _Request()


class _Drive:
    def __init__(self, revisions):
        self.api = _Revisions(revisions)

    def revisions(self):
        return self.api


def test_prune_revisions_keeps_current_and_deletes_older_versions():
    drive = _Drive(
        [
            {"id": "old", "modifiedTime": "2026-08-18T22:00:00Z"},
            {"id": "current", "modifiedTime": "2026-08-20T22:00:00Z"},
            {"id": "middle", "modifiedTime": "2026-08-19T22:00:00Z"},
        ]
    )

    result = prune_revisions(drive, "file-1", keep=1)

    assert result == {
        "file_id": "file-1",
        "revisions_found": 3,
        "revisions_deleted": 2,
        "revisions_preserved": 1,
    }
    assert drive.api.deleted == [("file-1", "middle"), ("file-1", "old")]


def test_prune_revisions_never_deletes_keep_forever_revision():
    drive = _Drive(
        [
            {"id": "pinned", "modifiedTime": "2026-08-18T22:00:00Z", "keepForever": True},
            {"id": "current", "modifiedTime": "2026-08-20T22:00:00Z"},
        ]
    )

    result = prune_revisions(drive, "file-1", keep=1)

    assert result["revisions_deleted"] == 0
    assert drive.api.deleted == []


def test_prune_revisions_rejects_zero_retention():
    drive = _Drive([])

    try:
        prune_revisions(drive, "file-1", keep=0)
    except ValueError as exc:
        assert "at least 1" in str(exc)
    else:
        raise AssertionError("Expected ValueError")


class _Files:
    def list(self, **_kwargs):
        return _Request(
            {
                "files": [
                    {"id": "b", "name": "us_market_5y.db.zip.part001"},
                    {"id": "x", "name": "unrelated.txt"},
                    {"id": "a", "name": "us_market_5y.db.zip.part000"},
                ]
            }
        )


class _FilesDrive:
    def files(self):
        return _Files()


def test_download_prefix_orders_only_matching_parts(tmp_path, monkeypatch):
    downloaded = []

    def fake_download(_svc, _parent, name, destination, optional):
        downloaded.append((name, destination.name, optional))
        return True

    monkeypatch.setattr(gdrive_sync, "download_file", fake_download)

    outputs = download_prefix(
        _FilesDrive(),
        "folder",
        "us_market_5y.db.zip.part",
        tmp_path,
        optional=False,
    )

    assert [path.name for path in outputs] == [
        "us_market_5y.db.zip.part000",
        "us_market_5y.db.zip.part001",
    ]
    assert [item[0] for item in downloaded] == [
        "us_market_5y.db.zip.part000",
        "us_market_5y.db.zip.part001",
    ]
