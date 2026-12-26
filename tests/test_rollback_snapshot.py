"""A rollback artifact contains only the verified original ZIP, manifest and identity."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import zipfile

import pytest
from market_data_engine.db import init_db, connect

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    'rollback_snapshot', ROOT / 'scripts/prepare_rollback_snapshot.py'
)
rollback = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rollback)


def fixture(folder, schema_version=6):
    database = folder / 'original.db'
    init_db(database)
    with connect(database) as connection:
        connection.execute("INSERT INTO assets(ticker,name,asset_type) VALUES ('AAA','AAA','STOCK')")
        connection.execute(
            "INSERT INTO daily_bars(ticker,date,open,high,low,close,volume,source) "
            "VALUES ('AAA','2026-11-20',10,11,9,10,100,'yahoo')"
        )
        if schema_version in (4, 5):
            connection.execute(
                "CREATE TABLE IF NOT EXISTS daily_indicators (ticker TEXT, date TEXT, close REAL)"
            )
            connection.execute(
                "INSERT INTO daily_indicators(ticker,date,close) VALUES ('AAA','2026-11-20',10)"
            )
    archive = folder / 'original.zip'
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED) as stored:
        stored.write(database, 'us_market_5y.db')
    data = archive.read_bytes()
    parts_dir = folder / 'parts'
    parts_dir.mkdir()
    entries = []
    half = len(data) // 2
    for index, content in enumerate([data[:half], data[half:]]):
        name = f'us_market_5y.db.zip.part{index:03d}'
        (parts_dir / name).write_bytes(content)
        entries.append(dict(file=name, sha256=sha256(content).hexdigest(), size_bytes=len(content)))
    manifest = dict(
        schema_version=schema_version,
        validation_status='ok',
        validation_errors=[],
        database_file='us_market_5y.db',
        database_sha256=sha256(database.read_bytes()).hexdigest(),
        database_size_bytes=database.stat().st_size,
        latest_bar_date='2026-11-20',
        source_commit='archived-original',
        archive_sha256=sha256(data).hexdigest(),
        archive_size_bytes=len(data),
        archive_parts=entries,
    )
    if schema_version in (4, 5):
        manifest['latest_indicator_date'] = '2026-11-20'
    if schema_version == 6:
        manifest['query_exports'] = [
            dict(file='latest_webull_options_snapshot.csv', schema_version=2, rows=1,
                 size_bytes=10, sha256='a' * 64),
            dict(file='latest_webull_futures_snapshot.csv', schema_version=2, rows=1,
                 size_bytes=10, sha256='b' * 64),
        ]
    path = folder / 'manifest.json'
    path.write_text(json.dumps(manifest))
    # Synthetic sensitive-file marker must never be included in artifact selection.
    (folder / 'service-account.json').write_text('do-not-copy-test-marker')
    return database, path, parts_dir, folder / 'rollback'


def test_preserves_verified_zip_manifest_identity_and_no_credentials(tmp_path):
    database, manifest, parts, output = fixture(tmp_path)
    before = database.read_bytes()
    original_manifest = manifest.read_bytes()
    report = rollback.prepare_snapshot(database, manifest, parts, output)
    assert report['status'] == 'verified_original_publication'
    assert database.read_bytes() == before and manifest.read_bytes() == original_manifest
    assert set(path.name for path in output.iterdir()) == {
        'us_market_5y.db.zip', 'master_manifest.json', 'rollback_inventory.json'}
    assert (output / 'master_manifest.json').read_bytes() == original_manifest
    with zipfile.ZipFile(output / 'us_market_5y.db.zip') as stored:
        assert stored.namelist() == ['us_market_5y.db']
        assert stored.read('us_market_5y.db') == before


@pytest.mark.parametrize('schema_version', [4, 5])
def test_accepts_legacy_publication_schemas(tmp_path, schema_version):
    database, manifest, parts, output = fixture(tmp_path, schema_version=schema_version)
    original_manifest = manifest.read_bytes()
    report = rollback.prepare_snapshot(database, manifest, parts, output)
    assert report['status'] == 'verified_original_publication'
    assert report['latest_indicator_date'] == '2026-11-20'
    assert (output / 'master_manifest.json').read_bytes() == original_manifest
    with zipfile.ZipFile(output / 'us_market_5y.db.zip') as stored:
        assert stored.namelist() == ['us_market_5y.db']
        assert stored.read('us_market_5y.db') == database.read_bytes()


def test_accepts_schema_six_publication(tmp_path):
    database, manifest, parts, output = fixture(tmp_path, schema_version=6)
    report = rollback.prepare_snapshot(database, manifest, parts, output)
    assert report['status'] == 'verified_original_publication'
    assert report['latest_indicator_date'] is None
    with zipfile.ZipFile(output / 'us_market_5y.db.zip') as stored:
        assert stored.namelist() == ['us_market_5y.db']
        assert stored.read('us_market_5y.db') == database.read_bytes()


@pytest.mark.parametrize('schema_version', [3, 7])
def test_rejects_unsupported_schema_version(tmp_path, schema_version):
    database, manifest, parts, output = fixture(tmp_path, schema_version=schema_version)
    with pytest.raises(ValueError, match='schema-4, schema-5 or schema-6'):
        rollback.prepare_snapshot(database, manifest, parts, output)
    assert not output.exists()


@pytest.mark.parametrize('mutation', ['database', 'part', 'session', 'wal'])
def test_rejects_incoherent_publication_before_snapshot(tmp_path, mutation):
    database, manifest, parts, output = fixture(tmp_path)
    if mutation == 'database':
        with database.open('ab') as stream:
            stream.write(b' ')
    elif mutation == 'part':
        with next(parts.iterdir()).open('ab') as stream:
            stream.write(b' ')
    elif mutation == 'session':
        data = json.loads(manifest.read_text())
        data['latest_bar_date'] = '2026-11-23'
        manifest.write_text(json.dumps(data))
    else:
        database.with_name(database.name + '-wal').write_bytes(b'nonempty-wal-test')
    with pytest.raises(ValueError):
        rollback.prepare_snapshot(database, manifest, parts, output)
    assert not output.exists()


def test_existing_rollback_never_overwritten(tmp_path):
    database, manifest, parts, output = fixture(tmp_path)
    output.mkdir()
    marker = output / 'preserved.txt'
    marker.write_text('original')
    with pytest.raises(FileExistsError):
        rollback.prepare_snapshot(database, manifest, parts, output)
    assert marker.read_text() == 'original'


def test_recover_continues_when_database_differs_from_manifest(tmp_path):
    database, manifest, parts, output = fixture(tmp_path)
    with database.open('ab') as stream:
        stream.write(b' ')
    report = rollback.prepare_snapshot(database, manifest, parts, output, recover=True)
    assert report['status'] == 'recovery_unverified_publication'
    assert report['recover'] is True
    assert report['observed_database']['size_bytes'] == database.stat().st_size
    assert set(path.name for path in output.iterdir()) == {
        'us_market_5y.db.zip', 'recovery_inventory.json'}
    with zipfile.ZipFile(output / 'us_market_5y.db.zip') as stored:
        assert stored.namelist() == ['us_market_5y.db']


def test_recover_without_mismatch_still_verifies_original(tmp_path):
    database, manifest, parts, output = fixture(tmp_path)
    report = rollback.prepare_snapshot(database, manifest, parts, output, recover=True)
    assert report['status'] == 'verified_original_publication'
    assert set(path.name for path in output.iterdir()) == {
        'us_market_5y.db.zip', 'master_manifest.json', 'rollback_inventory.json'}


def test_recover_false_still_rejects_mismatch(tmp_path):
    database, manifest, parts, output = fixture(tmp_path)
    with database.open('ab') as stream:
        stream.write(b' ')
    with pytest.raises(ValueError, match='Restored database does not match'):
        rollback.prepare_snapshot(database, manifest, parts, output, recover=False)
    assert not output.exists()


def test_recover_input_only_enabled_for_manual_dispatch():
    text = (ROOT / '.github/workflows/update_market_data.yml').read_text(encoding='utf-8')
    assert 'recover:' in text
    assert 'default: false' in text
    assert "github.event_name == 'workflow_dispatch' && inputs.recover == true" in text
    assert 'echo "flag=--recover" >> "$GITHUB_OUTPUT"' in text
    assert text.count('--recover') == 1


def test_read_only_pr_workflow_has_no_update_or_credentials():
    text = (ROOT / '.github/workflows/validate_market_changes.yml').read_text(encoding='utf-8')
    assert 'pull_request:' in text and 'contents: read' in text
    assert 'timeout-minutes: 15' in text and 'python-version: "3.12"' in text
    for forbidden in ['secrets.', 'gdrive_sync.py', 'run_daily_update.py', 'upload-artifact', 'workflow_dispatch:']:
        assert forbidden not in text
