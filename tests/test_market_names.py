from contextlib import nullcontext
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest
from api import index, sales, quota, store_hours as sh

DAY = date(2026,12,1)
ROSTER = [dict(dealer='Connect',store_id=sid,market=market,store=sid,filename='December.xlsx')
          for sid,market in [('NM','NEW MEXICO'),('EP','EL PASO'),('DAL','DALLAS')]]


class DB:
    def transaction(self): return nullcontext()
    def execute(self, sql, args=None):
        rows=[]
        if 'select q.*' in sql:
            rows=[dict(r, **{k:10 for k in quota.GOALS}) for r in ROSTER]
        return SimpleNamespace(fetchall=lambda:rows,fetchone=lambda:{'day':DAY,'started':None})


@pytest.mark.parametrize('market',['NEW MEXICO','EL PASO'])
def test_sales_and_quota_group_el_paso(monkeypatch, market):
    monkeypatch.setattr(sales,'connect',lambda:nullcontext(DB()))
    for module in (sales,quota):
        monkeypatch.setattr(module,'active_roster',lambda _:ROSTER)
        monkeypatch.setattr(module,'source_catalog',lambda _:{})
    with index.app.test_request_context('/api/internal/sales?market='+market):
        result=sales.report_data(DAY,DAY)
        assert result['markets']==['DALLAS','NEW MEXICO']
        assert {r['store_id'] for r in result['rows']}=={'NM','EP'}
        assert {r['market'] for r in result['rows']}=={'NEW MEXICO'}
    with index.app.test_request_context('/api/internal/quota?month=2026-12&market='+market):
        result=quota.report_data()
        assert result['markets']==['DALLAS','NEW MEXICO']
        assert {r['id'] for r in result['stores']}=={'Connect:NM','Connect:EP'}


@pytest.mark.parametrize('base',['store-hours','compliance'])
@pytest.mark.parametrize('market',['NEW MEXICO','EL PASO'])
def test_report_filters_and_overrides_group_el_paso(monkeypatch, base, market):
    monkeypatch.setattr(sh,'connect',lambda:nullcontext(DB()))
    monkeypatch.setattr(sh,'roster_with_schedules',lambda _:ROSTER)
    with index.app.test_request_context('/api/internal/'+base+'?market='+market):
        result=sh.report_data(DAY,DAY)
        assert result['markets']==['DALLAS','NEW MEXICO']
        assert {r['store_id'] for r in result['rows']}=={'NM','EP'}
        reviews=[dict(dealer='Connect',store_id='NM',report_date=DAY,revision=1,cell_overrides={'market':'EL PASO'})]
        row=sh.build_rows([ROSTER[0]],[],reviews,[],DAY,DAY)[0]
        assert row['market']=='NEW MEXICO'
