"""Verify and preserve the original publication (schema 4, 5 or 6) before local update mutations."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import zipfile


def file_identity(path):
    digest = sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
            digest.update(chunk)
    return dict(size_bytes=path.stat().st_size, sha256=digest.hexdigest())


def _prepare_verified_snapshot(database, manifest_path, parts_dir, output):
    database, manifest_path, parts_dir, output = map(Path, (database, manifest_path, parts_dir, output))
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    if (manifest.get('schema_version') not in (4, 5, 6) or manifest.get('validation_status') != 'ok'
            or manifest.get('validation_errors') != []):
        raise ValueError('Rollback requires a successfully validated schema-4, schema-5 or schema-6 publication')
    expected_db = dict(size_bytes=manifest['database_size_bytes'], sha256=manifest['database_sha256'])
    wal = database.with_name(database.name + '-wal')
    if wal.exists() and wal.stat().st_size:
        raise ValueError('Nonempty WAL prevents a byte-identical rollback snapshot')
    if file_identity(database) != expected_db:
        raise ValueError('Restored database does not match the original manifest')
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as connection:
        checks = [('daily_bars', 'latest_bar_date')]
        if manifest.get('schema_version') != 6:
            checks.append(('daily_indicators', 'latest_indicator_date'))
        for table, key in checks:
            if connection.execute('SELECT MAX(date) FROM ' + table).fetchone()[0] != manifest[key]:
                raise ValueError('Original database session differs from its manifest')
    parts = manifest['archive_parts']
    if not isinstance(parts, list) or not parts:
        raise ValueError('Rollback requires declared original archive parts')
    names = []
    for item in parts:
        name = item['file']
        if (not isinstance(name, str) or not re.fullmatch(r'us_market_5y\.db\.zip\.part\d{3}', name)
                or not re.fullmatch(r'[0-9a-f]{64}', item['sha256'])
                or type(item['size_bytes']) is not int or item['size_bytes'] <= 0):
            raise ValueError('Invalid rollback archive-part declaration')
        names.append(name)
    if len(set(names)) != len(names):
        raise ValueError('Duplicate rollback archive parts')
    full_digest = sha256()
    full_size = 0
    for item in sorted(parts, key=lambda row: row['file']):
        path = parts_dir / item['file']
        if file_identity(path) != {key: item[key] for key in ('size_bytes', 'sha256')}:
            raise ValueError('Original archive part differs from its manifest')
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                full_digest.update(chunk)
                full_size += len(chunk)
    if full_digest.hexdigest() != manifest['archive_sha256'] or full_size != manifest['archive_size_bytes']:
        raise ValueError('Combined original archive differs from its manifest')
    output.mkdir(parents=True, exist_ok=False)
    (output / 'master_manifest.json').write_bytes(raw)
    archive = output / 'us_market_5y.db.zip'
    with archive.open('xb') as destination:
        for item in sorted(parts, key=lambda row: row['file']):
            with (parts_dir / item['file']).open('rb') as source:
                shutil.copyfileobj(source, destination, 8 * 1024 * 1024)
    identity = file_identity(archive)
    if identity != {'sha256': manifest['archive_sha256'], 'size_bytes': manifest['archive_size_bytes']}:
        raise ValueError('Original archive changed while preserving rollback')
    with zipfile.ZipFile(archive) as stored:
        if stored.namelist() != [manifest['database_file']]:
            raise ValueError('Rollback ZIP must contain only the declared database')
        member = stored.getinfo(manifest['database_file'])
        digest = sha256()
        with stored.open(member) as stream:
            for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b''):
                digest.update(chunk)
        if member.file_size != expected_db['size_bytes'] or digest.hexdigest() != expected_db['sha256']:
            raise ValueError('Rollback ZIP database differs from the original manifest')
    copied = {archive.name: identity, 'master_manifest.json': file_identity(output / 'master_manifest.json')}
    if (file_identity(database) != expected_db
            or manifest_path.read_bytes() != raw or (wal.exists() and wal.stat().st_size)):
        raise ValueError('Original publication changed while preparing rollback')
    report = dict(status='verified_original_publication', observed_at=datetime.now(timezone.utc).isoformat(),
        original_source_commit=manifest.get('source_commit'), latest_bar_date=manifest['latest_bar_date'],
        latest_indicator_date=manifest.get('latest_indicator_date'),
        original_database=expected_db,
        scope='Original database ZIP, manifest and identity only; no duplicate parts, credentials or unrelated files')
    with (output / 'rollback_inventory.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, indent=2)
    return report


def prepare_recovery_snapshot(database, manifest_path, parts_dir, output):
    """Preserve the downloaded (unverified) master so a recovery run can proceed."""
    database, manifest_path, parts_dir, output = map(Path, (database, manifest_path, parts_dir, output))
    try:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        manifest = {}
    expected_database = None
    if isinstance(manifest, dict) and 'database_size_bytes' in manifest and 'database_sha256' in manifest:
        expected_database = dict(
            size_bytes=manifest['database_size_bytes'],
            sha256=manifest['database_sha256'],
        )
    observed_database = file_identity(database) if database.exists() else None
    parts = sorted(parts_dir.glob('us_market_5y.db.zip.part*')) if parts_dir.exists() else []
    output.mkdir(parents=True, exist_ok=False)
    archive = output / 'us_market_5y.db.zip'
    if parts:
        with archive.open('wb') as destination:
            for part in parts:
                with part.open('rb') as source:
                    shutil.copyfileobj(source, destination, 8 * 1024 * 1024)
    elif database.exists():
        with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as stored:
            stored.write(database, database.name)
    else:
        raise FileNotFoundError('recovery requires a downloaded master DB or master parts')
    report = dict(
        status='recovery_unverified_publication',
        observed_at=datetime.now(timezone.utc).isoformat(),
        recover=True,
        warning='Restored database does not match the original manifest; recovery mode continues with the downloaded database to re-publish a consistent state',
        expected_database=expected_database,
        observed_database=observed_database,
        parts=[part.name for part in parts],
        scope='Recovery snapshot of the downloaded master DB; no verification against the published manifest',
    )
    (output / 'recovery_inventory.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report


def prepare_snapshot(database, manifest_path, parts_dir, output, *, recover=False):
    try:
        return _prepare_verified_snapshot(database, manifest_path, parts_dir, output)
    except ValueError as exc:
        if not recover:
            raise
        print(
            '::warning::Original publication verification failed: '
            f'{exc}; recovery mode continues with the downloaded database to re-publish a consistent state',
            file=sys.stderr,
        )
        return prepare_recovery_snapshot(database, manifest_path, parts_dir, output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('db', 'manifest', 'parts-dir', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument(
        '--recover',
        action='store_true',
        help='If the downloaded DB does not match the published manifest, warn and continue with the downloaded DB to re-publish a consistent state',
    )
    args = parser.parse_args()
    result = prepare_snapshot(args.db, args.manifest, args.parts_dir, args.output, recover=args.recover)
    print(json.dumps(result, indent=2))
