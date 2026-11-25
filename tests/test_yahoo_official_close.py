"""Later Yahoo payload replay and explicit counterfactual close-boundary fixtures."""
from copy import deepcopy
from datetime import date, datetime, timezone
import json
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from market_data_engine import sources

FIXTURES=Path(__file__).parent/'fixtures'


def run_payload(raw,cutoff):
    frozen=pd.Timestamp(cutoff)
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls,tz=None):
            return frozen.tz_convert(tz) if tz else frozen.tz_localize(None)
    with patch.object(sources,'datetime',FrozenDateTime),patch.object(sources,'_request_bytes',return_value=raw):
        return sources.fetch_yahoo_daily_bars('TEST',start=date(2026,10,1),end=date(2026,11,30))


@pytest.mark.parametrize('symbol',['GHC','CNC','UNFI'])
def test_later_response_with_next_period_keeps_already_closed_day(symbol):
    # The archived response was fetched later: this is not the failed job's original payload.
    raw=(FIXTURES/('yahoo_next_period_'+symbol+'.json')).read_bytes()
    output=run_payload(raw,'2026-11-25T01:19:00Z')
    assert output.date.iloc[-1]=='2026-11-24'
    assert not output.attrs['intraday_bar_excluded']
    assert output.attrs['official_current_close_utc']=='2026-11-24T21:00:00+00:00'
    assert output.attrs['current_session_close_status']=='closed_after_grace'


@pytest.mark.parametrize('cutoff,last',[('2026-11-24T13:00:00Z','2026-11-23'),
    ('2026-11-24T16:30:00Z','2026-11-23'),('2026-11-24T21:19:59Z','2026-11-23'),
    ('2026-11-24T21:19:59.999999999Z','2026-11-23'),
    ('2026-11-24T21:20:00Z','2026-11-24'),('2026-11-24T21:20:01Z','2026-11-24')])
def test_current_day_is_never_admitted_before_official_close_plus_grace(cutoff,last):
    raw=(FIXTURES/'yahoo_next_period_GHC.json').read_bytes()
    output=run_payload(raw,cutoff)
    assert output.date.iloc[-1]==last
    assert output.attrs['intraday_bar_excluded']==(last!='2026-11-24')


@pytest.mark.parametrize('session,close',[('2026-10-30','20:00:00'),
    ('2026-11-02','21:00:00'),('2026-11-27','18:00:00')])
def test_dst_and_early_close_grace_exact_boundaries(session,close):
    closing=pd.Timestamp(session+'T'+close+'Z')
    before=closing+pd.Timedelta(minutes=20)-pd.Timedelta(nanoseconds=1)
    at=closing+pd.Timedelta(minutes=20)
    assert not sources._us_equity_current_session_close(before)[0]
    passed,status,official=sources._us_equity_current_session_close(at)
    assert passed and status=='closed_after_grace'
    assert pd.Timestamp(official)==closing


def test_calendar_failure_excludes_current_day_and_preserves_prior_history():
    raw=(FIXTURES/'yahoo_next_period_GHC.json').read_bytes()
    with patch.dict('sys.modules',{'exchange_calendars':None}):
        output=run_payload(raw,'2026-11-25T01:19:00Z')
    assert output.date.iloc[-1]=='2026-11-23'
    assert output.attrs['current_session_close_status']=='calendar_unavailable'
    assert output.attrs['intraday_bar_excluded']


@pytest.mark.parametrize('instrument,zone',[('INDEX','America/New_York'),
    ('FUTURE','America/New_York'),('EQUITY','Europe/London')])
def test_outside_verified_us_equity_scope_keeps_legacy_guard(instrument,zone):
    payload=json.loads((FIXTURES/'yahoo_next_period_GHC.json').read_bytes())
    payload['chart']['result'][0]['meta'].update(instrumentType=instrument,exchangeTimezoneName=zone)
    output=run_payload(json.dumps(payload).encode(),'2026-11-25T01:19:00Z')
    assert output.date.iloc[-1]=='2026-11-23'
    assert output.attrs['intraday_bar_excluded']
    assert 'current_session_close_status' not in output.attrs


def test_us_etf_without_yahoo_regular_period_still_uses_verified_close():
    payload=json.loads((FIXTURES/'yahoo_next_period_GHC.json').read_bytes())
    meta=payload['chart']['result'][0]['meta']
    meta['instrumentType']='ETF'
    meta.pop('currentTradingPeriod',None)
    output=run_payload(json.dumps(payload).encode(),'2026-11-24T16:30:00Z')
    assert output.date.iloc[-1]=='2026-11-23'
    assert output.attrs['current_session_close_status']=='not_closed_or_grace'


def test_no_current_day_on_holiday_and_no_future_day_even_after_close():
    passed,status,closing=sources._us_equity_current_session_close(pd.Timestamp('2026-11-26T23:00:00Z'))
    assert not passed and status=='not_an_xnys_session' and closing is None
    payload=json.loads((FIXTURES/'yahoo_next_period_GHC.json').read_bytes())
    result=payload['chart']['result'][0]
    result['timestamp'][-1]=int(pd.Timestamp('2026-11-25T14:30:00Z').timestamp())
    output=run_payload(json.dumps(payload).encode(),'2026-11-25T01:19:00Z')
    assert output.date.iloc[-1]=='2026-11-23'
    assert output.attrs['intraday_bar_excluded']
