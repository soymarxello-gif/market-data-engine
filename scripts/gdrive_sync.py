from __future__ import annotations

import argparse
import fnmatch
import os
from pathlib import Path

SCOPES = ["https://www.googleapis.com/auth/drive"]

OAUTH_TOKEN_URI = "https://oauth2.googleapis.com/token"


def service(json_path: str):
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    creds = service_account.Credentials.from_service_account_file(json_path, scopes=SCOPES)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def oauth_credentials_from_env(environ=None):
    """Build user OAuth credentials from a refresh token in the environment.

    Service accounts cannot create new files in a personal "My Drive" once they
    hit the storage quota boundary (403 storageQuotaExceeded). Writes that may
    create objects should therefore use ``--oauth`` while reads can keep using
    the service account.
    """
    env = os.environ if environ is None else environ
    required = {
        "GOOGLE_OAUTH_CLIENT_ID": env.get("GOOGLE_OAUTH_CLIENT_ID"),
        "GOOGLE_OAUTH_CLIENT_SECRET": env.get("GOOGLE_OAUTH_CLIENT_SECRET"),
        "GOOGLE_OAUTH_REFRESH_TOKEN": env.get("GOOGLE_OAUTH_REFRESH_TOKEN"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise RuntimeError(
            "missing OAuth environment variables: " + ", ".join(missing)
        )

    from google.oauth2.credentials import Credentials

    return Credentials(
        None,
        refresh_token=required["GOOGLE_OAUTH_REFRESH_TOKEN"],
        token_uri=env.get("GOOGLE_OAUTH_TOKEN_URI", OAUTH_TOKEN_URI),
        client_id=required["GOOGLE_OAUTH_CLIENT_ID"],
        client_secret=required["GOOGLE_OAUTH_CLIENT_SECRET"],
        scopes=SCOPES,
    )


def oauth_service(environ=None):
    from googleapiclient.discovery import build

    creds = oauth_credentials_from_env(environ)
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def q_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def find_child(svc, parent_id: str, name: str, mime_type: str | None = None) -> dict | None:
    clauses = [
        f"'{parent_id}' in parents",
        "trashed = false",
        f"name = '{q_escape(name)}'",
    ]
    if mime_type:
        clauses.append(f"mimeType = '{mime_type}'")
    result = (
        svc.files()
        .list(
            q=" and ".join(clauses),
            fields="files(id,name,mimeType,size,modifiedTime)",
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
        )
        .execute()
    )
    files = result.get("files", [])
    return files[0] if files else None


def ensure_folder(svc, parent_id: str, name: str) -> str:
    existing = find_child(svc, parent_id, name, "application/vnd.google-apps.folder")
    if existing:
        return existing["id"]
    created = (
        svc.files()
        .create(
            body={"name": name, "mimeType": "application/vnd.google-apps.folder", "parents": [parent_id]},
            fields="id",
            supportsAllDrives=True,
        )
        .execute()
    )
    return created["id"]


def subfolder_id(svc, root_id: str, subfolder: str) -> str:
    current = root_id
    for part in [p for p in subfolder.split("/") if p]:
        current = ensure_folder(svc, current, part)
    return current


def download_file(svc, parent_id: str, name: str, dest: Path, optional: bool) -> bool:
    from googleapiclient.http import MediaIoBaseDownload

    item = find_child(svc, parent_id, name)
    if not item:
        if optional:
            print(f"optional file not found: {name}")
            return False
        raise FileNotFoundError(name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = svc.files().get_media(fileId=item["id"], supportsAllDrives=True)
    with dest.open("wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=32 * 1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    print(f"downloaded {name} -> {dest}")
    return True


def list_children(svc, parent_id: str) -> list[dict]:
    items: list[dict] = []
    page_token: str | None = None
    while True:
        response = (
            svc.files()
            .list(
                q=f"'{parent_id}' in parents and trashed = false",
                fields="nextPageToken,files(id,name,mimeType,size,modifiedTime)",
                pageToken=page_token,
                pageSize=1000,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        items.extend(response.get("files", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            return items


def download_prefix(
    svc,
    parent_id: str,
    prefix: str,
    dest_dir: Path,
    optional: bool,
) -> list[Path]:
    items = sorted(
        (item for item in list_children(svc, parent_id) if fnmatch.fnmatch(item["name"], f"{prefix}*")),
        key=lambda item: item["name"],
    )
    if not items:
        if optional:
            print(f"optional prefix not found: {prefix}")
            return []
        raise FileNotFoundError(prefix)
    outputs = []
    for item in items:
        destination = dest_dir / item["name"]
        download_file(svc, parent_id, item["name"], destination, optional=False)
        outputs.append(destination)
    return outputs


def upload_file(svc, parent_id: str, path: Path, name: str | None = None) -> str:
    from googleapiclient.http import MediaFileUpload

    if not path.is_file():
        raise FileNotFoundError(path)
    remote_name = name or path.name
    media = MediaFileUpload(str(path), resumable=True)
    existing = find_child(svc, parent_id, remote_name)
    if existing:
        updated = svc.files().update(
            fileId=existing["id"],
            media_body=media,
            fields="id",
            supportsAllDrives=True,
        ).execute()
        print(f"updated {remote_name}")
        return updated["id"]
    created = svc.files().create(
        body={"name": remote_name, "parents": [parent_id]},
        media_body=media,
        fields="id",
        supportsAllDrives=True,
    ).execute()
    print(f"uploaded {remote_name}")
    return created["id"]


def upload_glob(svc, parent_id: str, pattern: str) -> None:
    paths = sorted(Path().glob(pattern))
    if not paths:
        raise FileNotFoundError(f"no files matched {pattern}")
    for path in paths:
        upload_file(svc, parent_id, path)


def list_revisions(svc, file_id: str) -> list[dict]:
    revisions: list[dict] = []
    page_token: str | None = None
    while True:
        response = (
            svc.revisions()
            .list(
                fileId=file_id,
                pageSize=1000,
                pageToken=page_token,
                fields="nextPageToken,revisions(id,modifiedTime,keepForever,size)",
            )
            .execute()
        )
        revisions.extend(response.get("revisions", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            return revisions


def prune_revisions(svc, file_id: str, keep: int = 1) -> dict:
    if keep < 1:
        raise ValueError("keep must be at least 1 so the current revision is preserved")
    revisions = sorted(
        list_revisions(svc, file_id),
        key=lambda item: (item.get("modifiedTime", ""), item.get("id", "")),
        reverse=True,
    )
    protected_ids = {item["id"] for item in revisions[:keep]}
    protected_ids.update(item["id"] for item in revisions if item.get("keepForever"))
    deleted = []
    for revision in revisions:
        revision_id = revision["id"]
        if revision_id in protected_ids:
            continue
        svc.revisions().delete(fileId=file_id, revisionId=revision_id).execute()
        deleted.append(revision_id)
    result = {
        "file_id": file_id,
        "revisions_found": len(revisions),
        "revisions_deleted": len(deleted),
        "revisions_preserved": len(revisions) - len(deleted),
    }
    print(
        "pruned revisions "
        f"found={result['revisions_found']} deleted={result['revisions_deleted']} "
        f"preserved={result['revisions_preserved']}"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", default=os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "service-account.json"))
    parser.add_argument(
        "--oauth",
        action="store_true",
        help=(
            "Use user OAuth credentials from GOOGLE_OAUTH_CLIENT_ID, "
            "GOOGLE_OAUTH_CLIENT_SECRET and GOOGLE_OAUTH_REFRESH_TOKEN "
            "instead of the service account."
        ),
    )
    parser.add_argument("--folder-id", required=True)
    sub = parser.add_subparsers(dest="command", required=True)

    download = sub.add_parser("download")
    download.add_argument("--remote-subfolder", required=True)
    download.add_argument("--name", required=True)
    download.add_argument("--dest", required=True)
    download.add_argument("--optional", action="store_true")

    download_many = sub.add_parser("download-prefix")
    download_many.add_argument("--remote-subfolder", required=True)
    download_many.add_argument("--prefix", required=True)
    download_many.add_argument("--dest-dir", required=True)
    download_many.add_argument("--optional", action="store_true")

    upload = sub.add_parser("upload")
    upload.add_argument("--remote-subfolder", required=True)
    upload.add_argument("--path", required=True)
    upload.add_argument("--name")

    upload_many = sub.add_parser("upload-glob")
    upload_many.add_argument("--remote-subfolder", required=True)
    upload_many.add_argument("--pattern", required=True)

    prune = sub.add_parser("prune-revisions")
    prune.add_argument("--remote-subfolder", required=True)
    prune.add_argument("--name", required=True)
    prune.add_argument("--keep", type=int, default=1)
    prune.add_argument("--optional", action="store_true")

    args = parser.parse_args()
    svc = oauth_service() if args.oauth else service(args.credentials)

    if args.command == "download":
        parent = subfolder_id(svc, args.folder_id, args.remote_subfolder)
        download_file(svc, parent, args.name, Path(args.dest), args.optional)
    elif args.command == "download-prefix":
        parent = subfolder_id(svc, args.folder_id, args.remote_subfolder)
        download_prefix(svc, parent, args.prefix, Path(args.dest_dir), args.optional)
    elif args.command == "upload":
        parent = subfolder_id(svc, args.folder_id, args.remote_subfolder)
        upload_file(svc, parent, Path(args.path), args.name)
    elif args.command == "upload-glob":
        parent = subfolder_id(svc, args.folder_id, args.remote_subfolder)
        upload_glob(svc, parent, args.pattern)
    elif args.command == "prune-revisions":
        parent = subfolder_id(svc, args.folder_id, args.remote_subfolder)
        item = find_child(svc, parent, args.name)
        if not item:
            if args.optional:
                print(f"optional file not found: {args.name}")
                return
            raise FileNotFoundError(args.name)
        prune_revisions(svc, item["id"], keep=args.keep)


if __name__ == "__main__":
    main()
