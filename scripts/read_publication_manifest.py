"""Read manifest without create-folder or write permission; fail on ambiguity."""
import argparse
from pathlib import Path


def unique_child(service, parent, name, folder=False):
    from googleapiclient.errors import HttpError
    del HttpError  # Import validates required dependency before credentials are used.
    def quote(value): return value.replace("\\", "\\\\").replace("'", "\\'")
    query = f"'{quote(parent)}' in parents and trashed=false and name='{quote(name)}'"
    if folder: query += " and mimeType='application/vnd.google-apps.folder'"
    response = service.files().list(q=query, fields="files(id,name,mimeType,size),nextPageToken", pageSize=100, supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
    files = response.get("files", [])
    if response.get("nextPageToken") or len(files) != 1:
        raise RuntimeError("Publication missing or ambiguous; no folders/files created")
    return files[0]


def main():
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    parser = argparse.ArgumentParser()
    parser.add_argument("--credentials", required=True)
    parser.add_argument("--folder-id", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    creds = service_account.Credentials.from_service_account_file(args.credentials, scopes=["https://www.googleapis.com/auth/drive.readonly"])
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    folder = unique_child(service, args.folder_id, "manifests", folder=True)
    item = unique_child(service, folder["id"], "master_manifest.json")
    if int(item.get("size", "0")) > 1024*1024:
        raise RuntimeError("Manifest exceeds 1 MiB")
    content = service.files().get_media(fileId=item["id"], supportsAllDrives=True).execute()
    if len(content) > 1024*1024: raise RuntimeError("Manifest exceeds 1 MiB")
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


if __name__ == "__main__":
    main()
