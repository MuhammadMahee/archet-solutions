from contextlib import nullcontext
import csv
from datetime import date, datetime, time
from io import BytesIO, StringIO
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from api import store_hours as sh
from api.sales import ReportError
from test_portal import store, client, login, write


DAY = date(2026, 10, 20)


def report_csv(rows):
    out = StringIO()
    writer = csv.writer(out)
    writer.writerow(['marketid', 'custno', 'company', 'username', 'name', 'lastname', 'clockintime', 'clockouttime'])
    writer.writerows(rows)
    return out.getvalue().encode()


def test_real_csv_layout_both_datetime_formats_and_duplicate_updates():
    rows = sh.read_report(report_csv([
        ['HOUSTON', '1', 'STORE', 'user', 'First', 'Last', '10/20/2026  9:02:00 AM', ''],
        ['HOUSTON', '1', 'STORE', 'user', 'First', 'Last', '10/20/2026 09:02:00', '10/20/2026 20:00:00'],
    ]))
    assert len(rows) == 1
    assert rows[0]['report_date'] == DAY
    assert rows[0]['employee'] == 'First Last'
    assert rows[0]['clock_out'] == datetime(2026, 10, 20, 20)


@pytest.mark.parametrize('data,code', [
    (b'<html>login</html>', 'invalid_report_or_expired_cookies'),
    (b'company,clockintime\n', 'report_columns_changed'),
    (report_csv([['HOUSTON', '1', 'STORE', 'u', 'A', 'B', '', '']]), 'missing_clockin_date'),
    (report_csv([['HOUSTON', '1', 'STORE', 'u', 'A', 'B', 'garbage', '']]), 'invalid_punch_date'),
])
def test_failed_exports_cannot_replace_saved_rows(data, code):
    with pytest.raises(ReportError, match=code):
        sh.read_report(data)


def test_valid_empty_export():
    assert sh.read_report(report_csv([])) == []


def test_inconsistent_source_times_are_preserved_and_flagged_without_blocking_other_rows():
    punches=sh.read_report(report_csv([
        ['DALLAS','1','STORE','u','First','Person','10/20/2026 22:10:00','10/20/2026 20:08:00'],
        ['DALLAS','1','STORE','v','Second','Person','10/20/2026 10:00:00','10/20/2026 20:00:00']]))
    assert len(punches)==2
    assert punches[0]['clock_in']==datetime(2026,10,20,22,10)
    assert punches[0]['clock_out']==datetime(2026,10,20,20,8)
    for row in punches:row['source_id']='srh'
    roster=[dict(dealer='SRH',store_id='1',store='STORE',market='DALLAS')]
    rows=sh.build_rows(roster,punches,[],[],DAY,DAY)
    first=next(r for r in rows if r['employee']=='First Person')
    second=next(r for r in rows if r['employee']=='Second Person')
    assert first['source_warning']==sh.PUNCH_ORDER_WARNING and not second['source_warning']
    assert first['rt_clockin'].endswith('22:10:00') and first['rt_clockout'].endswith('20:08:00')
    assert first['chargeback'] is None
    book=load_workbook(sh.excel_report(dict(rows=rows,start=DAY.isoformat(),end=DAY.isoformat(),updated_at=None,coverage={'complete':1,'expected':1})))
    assert any(cell.comment and sh.PUNCH_ORDER_WARNING in cell.comment.text for row in book.active for cell in row)


def test_worker_saves_valid_export_and_reports_source_time_warning(monkeypatch):
    records=[dict(clock_in=datetime(2026,10,20,22,10),clock_out=datetime(2026,10,20,20,8))]
    conn=SimpleNamespace(execute=lambda *args:SimpleNamespace(fetchone=lambda:{'day':DAY}))
    monkeypatch.setattr(sh,'connect',lambda:nullcontext(conn))
    monkeypatch.setattr(sh,'today',lambda:DAY)
    monkeypatch.setattr(sh,'open_source',lambda *args,**kwargs:object())
    monkeypatch.setattr(sh,'fetch_report',lambda *args:records)
    saved=[]
    monkeypatch.setattr(sh,'save_punches',lambda *args:saved.append(args))
    result=sh.source_worker('srh',{})
    assert result=={'source':'srh','completed':1,'rows':1,'warnings':1}
    assert saved[0][1:]==('srh',DAY,DAY,records)


@pytest.mark.parametrize('market,camera,charge', [
    ('HOUSTON', '10:05:00', 0), ('HOUSTON', '10:05:59', 0), ('HOUSTON', '10:06:00', -10),
    ('RENO', '10:05:00', 0), ('RENO', '10:05:59', 0), ('RENO', '10:06:00', -10),
    ('DALLAS', '10:10:00', 0), ('DALLAS', '10:10:59', 0), ('DALLAS', '10:11:00', -10),
    ('NEW MEXICO', '10:10:00', 0), ('NEW MEXICO', '10:10:59', 0), ('NEW MEXICO', '10:11:00', -10),
    ('EL PASO', '10:10:59', 0), ('EL PASO', '10:11:00', -10),
    ('OTHER', '10:30:00', 0),
])
def test_chargeback_boundaries(market, camera, charge):
    result = sh.evaluate(dict(dealer='Connect', market=market, opening_time='10:00:00', camera_in=camera))
    assert result['chargeback'] == charge


@pytest.mark.parametrize('market,minute', [('RENO', 6), ('HOUSTON', 6), ('DALLAS', 11), ('NEW MEXICO', 11)])
def test_chargeback_uses_scheduled_opening_for_historical_rows_and_exports(market, minute):
    day = date(2026, 11, 1)
    roster = [dict(dealer='Connect', market=market, store='Test store', store_id='1')]
    reviews = [dict(dealer='Connect', store_id='1', report_date=day,
                    employee_key=sh.employee_key(name), opening_time=time(11, 30), camera_in=camera)
               for name, camera in [('Before cutoff', time(11, 30 + minute - 1, 59)),
                                    ('At cutoff', time(11, 30 + minute))]]
    rows = sh.build_rows(roster, [], reviews, [], day, day)
    assert {r['employee']: r['chargeback'] for r in rows} == {'at cutoff': -10, 'before cutoff': 0}
    book = load_workbook(sh.excel_report(dict(rows=rows, start=day.isoformat(), end=day.isoformat(),
                                            updated_at=None, coverage={'complete': 0, 'expected': 0})))
    charge_column = next(n for n, cell in enumerate(book.active[2], 1) if cell.value == 'Late Opening Chargeback')
    assert sorted(book.active.cell(n, charge_column).value for n in (3, 4)) == [-10, 0]


def test_other_dealers_never_charged_and_no_camera_never_uses_rt():
    row = dict(dealer='ARM', market='HOUSTON', opening_time='10:00:00', camera_in='10:30:00')
    assert sh.evaluate(row)['chargeback'] == 0
    row.update(camera_in=None, rt_clockin='2026-10-20T10:45:00')
    assert sh.evaluate(row)['opening_status'] == 'Pending camera review'
    assert sh.evaluate(row)['chargeback'] is None
    row.update(camera_in='10:10:00', opening_time=None)
    assert sh.evaluate(row)['opening_status'] == 'Schedule required'
    assert sh.evaluate(row)['chargeback'] is None


@pytest.mark.parametrize('camera,status', [('10:00:59', 'On Time'), ('10:01:00', 'Late'), ('09:59:00', 'On Time')])
def test_late_marking(camera, status):
    assert sh.evaluate(dict(dealer='Connect', market='RENO', opening_time='10:00:00', camera_in=camera))['opening_status'] == status


@pytest.mark.parametrize('camera,status', [('19:59:01', 'On Time'), ('19:59:00', 'Early'), ('20:01:00', 'On Time')])
def test_early_marking(camera, status):
    assert sh.evaluate(dict(dealer='Connect', market='RENO', closing_time='20:00:00', camera_out=camera))['closing_status'] == status


def test_overnight_schedule():
    row = dict(dealer='Connect', market='RENO', opening_time='18:00:00', closing_time='02:00:00', camera_out='01:59:00')
    assert sh.evaluate(row)['closing_status'] == 'Early'
    row['camera_out'] = '02:00:00'
    assert sh.evaluate(row)['closing_status'] == 'On Time'


def sample_rows():
    roster = [dict(dealer='Connect', market='HOUSTON', store='STORE ONE', store_id='1'),
              dict(dealer='Connect', market='HOUSTON', store='NO PUNCHES', store_id='2'),
              dict(dealer='ARM', market='DALLAS', store='OTHER DEALER', store_id='1')]
    punches = sh.read_report(report_csv([
        ['HOUSTON', '1', 'STORE ONE', 'u1', 'Opening', 'Employee', '10/20/2026 10:02:00', '10/20/2026 14:00:00'],
        ['HOUSTON', '1', 'STORE ONE', 'u2', 'Closing', 'Employee', '10/20/2026 14:00:00', '10/20/2026 20:00:00'],
    ]))
    for row in punches:
        row['source_id'] = 'connect'
    review = dict(dealer='Connect', store_id='1', report_date=DAY, camera_in=time(10, 6), opening_time=time(10), revision=1)
    return sh.build_rows(roster, punches, [review], [], DAY, DAY)


def test_roster_includes_missing_stores_keeps_dealers_separate_and_multiple_shifts():
    rows = sample_rows()
    assert len(rows) == 4
    assert rows[0]['employee'] == 'Opening Employee'
    assert rows[0]['rt_clockout'] == '2026-10-20T14:00:00'
    assert rows[0]['chargeback'] == -10
    assert rows[1]['employee'] == 'Closing Employee'
    assert rows[1]['rt_clockout'] == '2026-10-20T20:00:00'
    assert rows[1]['opening_status'] == 'Pending camera review'
    for row in rows[2:]:
        assert row['employee'] == '-'
        assert row['rt_clockin'] is row['rt_clockout'] is None
        assert sh.display_value('rt_clockin', row['rt_clockin']) == 'No Clock In'
        assert sh.display_value('rt_clockout', row['rt_clockout']) == 'No Clock Out'


def test_last_extracted_day_is_inclusive_even_across_month_boundary():
    assert sh.sync_start(date(2026, 9, 30), DAY, DAY) == date(2026, 9, 30)
    assert sh.sync_start(None, DAY, DAY) == DAY
    assert sh.sync_start(None, None, DAY) == date(2026, 10, 1)


def test_fetch_payload_and_older_open_shift_carryovers(monkeypatch):
    from urllib.parse import parse_qs
    def read(opener, req, limit, **kwargs):
        assert req.full_url == sh.REPORT_URL
        payload = parse_qs(req.data.decode(), keep_blank_values=True)
        assert payload['frmStart'] == ['10/19/2026'] and payload['frmEnd'] == ['10/20/2026']
        assert payload['btnExcel'] == ['click'] and payload['frmStore'] == ['']
        return report_csv([['HOUSTON', '1', 'STORE', 'u', 'A', 'B', '10/18/2026 10:00:00', ''],
                           ['HOUSTON', '1', 'STORE', 'u', 'A', 'B', '10/20/2026 10:00:00', '']])
    monkeypatch.setattr(sh, 'read_source', read)
    rows = sh.fetch_report(None, date(2026, 10, 19), DAY)
    assert len(rows) == 1 and rows[0]['report_date'] == DAY


def test_excel_columns_missing_values_colors_and_formula_safety():
    rows = sample_rows()
    rows[0]['employee'] = '=HYPERLINK("bad")'
    book = load_workbook(sh.excel_report(dict(rows=rows, start=DAY.isoformat(), end=DAY.isoformat(), updated_at=None, coverage={'complete': 0, 'expected': 2})))
    sheet = book.active
    assert [c.value for c in sheet[2]] == [heading for _, heading in sh.COLUMNS]
    assert sheet['E3'].data_type == 's'
    assert sheet['O3'].value == -10
    assert sheet['J3'].fill.fgColor.rgb.endswith('FFC7CE')
    assert sheet['I5'].value == 'No Clock In' and sheet['M5'].value == 'No Clock Out'
    assert sheet['O5'].value == 'Pending'


def test_endpoints_auth_and_member_sync(client, monkeypatch):
    for path in ('store-hours', 'store-hours/export'):
        assert client.get('/api/internal/'+path).status_code == 401
    login(client, 'Member')
    monkeypatch.setattr(sh,'run_sync',lambda *args:{'status':'complete'})
    assert write(client, 'store-hours/refresh', {}).status_code == 200
    monkeypatch.setattr(sh,'preview_schedule_upload',lambda *args:{'rows':[]})
    monkeypatch.setattr(sh,'apply_schedule_upload',lambda *args:1)
    assert write(client,'store-hours/schedules/preview',{}).status_code==200
    assert write(client,'store-hours/schedules/apply',{}).status_code==200
    monkeypatch.setattr(sh, 'report_data', lambda *args: {'rows': []})
    assert client.get('/api/internal/store-hours').status_code == 200
    monkeypatch.setattr(sh, 'save_review', lambda p, user_id: 2)
    assert write(client, 'store-hours/review', {}).json['revision'] == 2


def test_autosave_response_is_authenticated_and_returns_canonical_row(client, monkeypatch):
    assert write(client, 'store-hours/review', {'include_row': True}).status_code == 401
    login(client, 'Member')
    def save(payload, user_id, include_row=False):
        assert include_row is True
        return {'revision': 3, 'row': {'revision': 3, 'opening_time': '10:00:00'}}
    monkeypatch.setattr(sh, 'save_review', save)
    result = write(client, 'store-hours/review', {'include_row': True})
    assert result.json == {'status':'saved', 'revision':3, 'row':{'revision':3, 'opening_time':'10:00:00'}}


def test_autosave_canonical_row_restores_schedule_and_rejects_stale_revision(monkeypatch):
    from api.portal import PortalError
    roster = dict(dealer='Connect', store_id='1', store='Test store', market='HOUSTON',
                  schedules={'weekday': {'opening_time':'10:00:00', 'closing_time':'20:00:00'}})
    reviews = []
    class DB:
        def transaction(self): return nullcontext()
        def execute(self, sql, args):
            if 'insert into public.store_hours_employee_reviews' in sql:
                dealer, sid, day, key, opening, closing, cin, cout, user, revision, overrides, custom, formats = args
                reviews[:] = [dict(dealer=dealer, store_id=sid, report_date=day, employee_key=key,
                                  opening_time=opening, closing_time=closing, camera_in=cin, camera_out=cout,
                                  revision=revision, cell_overrides=overrides.obj)]
                return SimpleNamespace(fetchone=lambda: {'revision': revision})
    monkeypatch.setattr(sh, 'connect', lambda: nullcontext(DB()))
    monkeypatch.setattr(sh, 'roster_with_schedules', lambda conn: [roster])
    monkeypatch.setattr(sh, 'store_day_rows', lambda conn, store, day: sh.build_rows([store], [], reviews, [], day, day))
    payload = dict(dealer='Connect', store_id='1', date=DAY.isoformat(), revision=0, camera_in='10:06')
    result = sh.save_review(payload, 'test-user', include_row=True)
    assert result['revision'] == result['row']['revision'] == 1
    assert result['row']['opening_time'] == '10:00:00'
    assert result['row']['source_values']['opening_status'] == 'Late'
    assert result['row']['chargeback'] == -10
    assert not result['row']['schedule_overrides']['opening_time']
    with pytest.raises(PortalError, match='Someone updated'):
        sh.save_review(payload, 'test-user', include_row=True)


@pytest.mark.parametrize('changes', [dict(date='bad'), dict(date='2999-01-01'), dict(camera_in='25:00'), dict(revision=-1), dict(camera_in='10:00+03:00')])
def test_invalid_review_input_rejected_before_database(changes):
    from api.portal import PortalError
    with pytest.raises(PortalError):
        sh.save_review({**dict(dealer='Connect', store_id='1', date=DAY.isoformat(), revision=0), **changes}, 'user')


def test_save_refresh_does_not_touch_camera_reviews():
    statements = []
    class DB:
        def transaction(self): return nullcontext()
        def execute(self, sql, params): statements.append((sql, params))
        def cursor(self): return nullcontext(self)
        def executemany(self, sql, params): statements.append((sql, params))
    sh.save_punches(DB(), 'connect', DAY, DAY, [])
    assert 'delete from public.store_time_punches' in statements[0][0]
    assert all('store_hours_reviews' not in sql for sql, _ in statements)
    assert statements[1][1] == [(0, 'connect', DAY)]
