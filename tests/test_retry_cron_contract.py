"""Calendar-driven retry probes; fixtures are explicitly synthetic publications."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import exchange_calendars as xcals

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('retry_gate', ROOT/'scripts/market_schedule_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
CALENDAR = xcals.get_calendar('XNYS')


def publication(session):
    return dict(schema_version=4, validation_status='ok', validation_errors=[],
        latest_bar_date=session, latest_indicator_date=session,
        generated_at=(CALENDAR.session_close(session).to_pydatetime()+timedelta(minutes=5)).isoformat(),
        archive_parts=[dict(file='us_market_5y.db.zip.part000',sha256='0'*64,size_bytes=1)])


def scheduled(moment):
    return moment.minute == 0 and ((moment.weekday()<5 and 17<=moment.hour<=23)
                                  or (1<=moment.weekday()<=5 and 0<=moment.hour<=2))


def test_cron_and_backfill_publication_order():
    workflow=(ROOT/'.github/workflows/update_market_data.yml').read_text(encoding='utf-8')
    assert re.findall(r'cron:\s*"([^"]+)"',workflow) == ['0 17-23 * * 1-5','0 0-2 * * 2-6']
    assert 'group: market-data-update' in workflow and 'cancel-in-progress: false' in workflow
    assert workflow.count('--force') == 1
    assert 'echo "flag=--force" >> "$GITHUB_OUTPUT"' in workflow
    assert '--ignore-window' not in workflow
    positions=[workflow.index('      - name: '+name) for name in [
        'Read original publication manifest for rollback','Download compressed master parts if present',
        'Verify and stage original publication rollback','Preserve original publication rollback',
        'Update database','Update read-only Webull derivatives context',
        'Backfill only additive stochastic columns','Validate updated market database',
        'Build compact distribution database','Build master manifest',
        'Require target session before any publication','Upload compressed master parts',
        'Publish master manifest last']]
    assert positions == sorted(positions)
    assert '--min-history-coverage 0.98' in workflow and '--min-latest-coverage 0.95' in workflow
    assert 'set -o pipefail' in workflow
    assert 'actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9' in workflow
    assert 'path: rollback/' in workflow and 'retention-days: 2' in workflow
    assert 'if-no-files-found: error' in workflow


def test_two_week_matrices_admit_pending_but_reject_already_published():
    results=[]
    for start,expected_allowed in [(date(2026,10,26),25),(date(2026,11,23),20)]:
        probes=allowed=0
        for offset in range(7*24):
            moment=datetime.combine(start,datetime.min.time(),tzinfo=timezone.utc)+timedelta(hours=offset)
            if not scheduled(moment):
                continue
            probes+=1
            local=moment.astimezone(ZoneInfo('America/New_York')).date()
            target=CALENDAR.date_to_session(local.isoformat(),direction='previous')
            previous=CALENDAR.previous_session(target)
            pending=gate.evaluate_update_window(moment,manifest=publication(previous.date().isoformat()))
            complete=gate.evaluate_update_window(moment,manifest=publication(target.date().isoformat()))
            if pending['should_run']:
                allowed+=1
                assert not complete['should_run'] and complete['reason']=='already_published'
            if local==date(2026,11,26):
                assert not pending['should_run'] and pending['reason']=='not_a_market_session'
        assert probes==50 and allowed==expected_allowed
        results.append((probes,allowed))
    assert results==[(50,25),(50,20)]


def test_gate_bounds_dst_early_close_and_manual_force():
    for session in ['2026-10-30','2026-11-23','2026-11-27']:
        close=CALENDAR.session_close(session).to_pydatetime()
        previous=CALENDAR.previous_session(session).date().isoformat()
        for minutes in [44,45,359,360]:
            result=gate.evaluate_update_window(close+timedelta(minutes=minutes),
                                              manifest=publication(previous))
            assert result['should_run'] == (45<=minutes<360)
            forced=gate.evaluate_update_window(close+timedelta(minutes=minutes),
                                              manifest=publication(previous), force=True)
            assert forced['should_run'] is True
    assert CALENDAR.session_close('2026-10-30').hour==20
    assert CALENDAR.session_close('2026-11-23').hour==21
    assert CALENDAR.session_close('2026-11-27').hour==18
    unknown=gate.evaluate_update_window(datetime(2026,11,25,22,tzinfo=timezone.utc),
                                       manifest=None, force=True)
    assert not unknown['should_run'] and unknown['reason']=='publication_state_unknown'
