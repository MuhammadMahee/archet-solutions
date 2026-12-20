"""Attendance permissions and persistence, using only session-local SQL tables."""
from datetime import date, timedelta
from io import BytesIO
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import pytest
from openpyxl import load_workbook

from api import attendance, index
from api.portal import PortalError
from test_portal import client, store, login, write


@pytest.fixture
def attendance_db(monkeypatch, store):
    if os.getenv('ATTENDANCE_TEST_DB') != '1':
        pytest.skip('Set ATTENDANCE_TEST_DB=1 for isolated PostgreSQL integration tests.')
    conn = psycopg.connect(os.environ['SUPABASE_DB_URL'], autocommit=True, row_factory=dict_row, connect_timeout=15)
    conn.execute('create temp table portal_users(id uuid primary key,username text,display_name text,active boolean)')
    for user in store.tables['portal_users']:
        conn.execute('insert into pg_temp.portal_users values(%s,%s,%s,%s)', (user['id'],user['username'],user['display_name'],user['active']))
    migration = (Path(__file__).parents[1]/'supabase/migrations/036_attendance.sql').read_text()
    ddl = migration.split('alter table public.attendance_records enable row level security;')[0]
    conn.execute(ddl.replace('create table public.', 'create temp table pg_temp.').replace('public.', 'pg_temp.'), prepare=False)
    late_migration = (Path(__file__).parents[1]/'supabase/migrations/038_attendance_late.sql').read_text()
    conn.execute(late_migration.replace('public.', 'pg_temp.'), prepare=False)

    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql, params=None): return conn.execute(sql.replace('public.', 'pg_temp.'), params)
        def transaction(self): return conn.transaction()

    db = DB()
    monkeypatch.setattr(attendance, 'connect', lambda: db)
    try:
        yield db
    finally:
        conn.close()


def record(user, **changes):
    return dict(user_id=user['id'], date=attendance.today().isoformat(), status='present', revision=0, **changes)


@pytest.mark.parametrize('path', ['attendance/team','attendance/entry','attendance/report','attendance/export'])
def test_signed_out_reads_denied(client, path):
    assert client.get('/api/internal/' + path).status_code == 401


def test_signed_out_writes_and_cross_origin_denied(client, store):
    assert write(client,'attendance',record(store.member)).status_code == 401
    login(client,'Member')
    assert client.post('/api/internal/attendance',json=record(store.member)).status_code == 403


@pytest.mark.parametrize('value', ['2026-02-30','20261101','bad',None,12,[],{},(date.today()+timedelta(days=10)).isoformat()])
def test_invalid_dates(value):
    with pytest.raises(PortalError): attendance.attendance_date(value)


@pytest.mark.parametrize('value', ['2026-13','2026-1','bad',None,{},'0000-01'])
def test_invalid_months(value):
    with pytest.raises(PortalError): attendance.month_dates(value)


def test_leap_month():
    assert attendance.month_dates('2024-02') == (date(2024,2,1),date(2024,2,29))


@pytest.mark.parametrize('username', ['Member','OtherAdmin'])
def test_every_account_has_access_without_page_grants(client, store, attendance_db, username):
    user = store.member if username == 'Member' else store.admin
    store.db('portal_users','PATCH',{'page_access':[]},id='eq.'+user['id'])
    login(client,username)
    assert 'attendance' in client.get('/api/internal/me').json['user']['page_access']
    team = client.get('/api/internal/attendance/team')
    assert team.status_code == 200
    assert len(team.json['people']) == 3
    assert team.json['can_manage_all'] is True
    assert team.json['can_export'] is (username == 'OtherAdmin')
    assert client.get('/api/internal/attendance/report').status_code == 200


def test_member_can_create_read_and_edit_someone_else(client, store, attendance_db):
    login(client,'Member')
    draft = record(store.admin)
    assert write(client,'attendance',draft).json['revision'] == 1
    query = '?user_id='+store.admin['id']+'&date='+attendance.today().isoformat()
    entry = client.get('/api/internal/attendance/entry'+query).json['entry']
    assert entry['status'] == 'present' and entry['revision'] == 1
    draft.update(status='half_day',revision=1)
    assert write(client,'attendance',draft).json['revision'] == 2
    assert write(client,'attendance',draft).status_code == 409
    report = client.get('/api/internal/attendance/report?user_id='+store.admin['id']).json
    assert len(report['rows']) == 1 and report['rows'][0]['status'] == 'half_day'
    assert report['rows'][0]['updated_by_name'] == 'Member'
    audit = attendance_db.execute('select * from public.attendance_history order by id').fetchall()
    assert len(audit) == 2
    assert all(str(row['changed_by']) == store.member['id'] for row in audit)


def test_five_statuses_report_counts_and_team_filters(client, store, attendance_db):
    login(client,'OtherAdmin')
    # Use the first five dates of a completed month to keep monthly assertions stable.
    month = '2026-01'
    for n, status in enumerate(attendance.STATUSES, 1):
        draft = record(store.member); draft.update(date=f'{month}-{n:02}', status=status)
        assert write(client,'attendance',draft).status_code == 200
    admin = index.app.test_client(); login(admin,'OtherAdmin')
    draft = record(store.owner); draft.update(date=month+'-01')
    assert write(admin,'attendance',draft).status_code == 200
    member = index.app.test_client(); login(member,'Member')
    report = member.get('/api/internal/attendance/report?month='+month+'&user_id='+store.member['id']).json
    assert len(report['rows']) == 5 and report['present_days'] == 2.5
    assert report['counts'] == dict.fromkeys(attendance.STATUSES,1)
    assert {row['user_id'] for row in report['rows']} == {store.member['id']}
    assert len(member.get('/api/internal/attendance/report?month='+month).json['rows']) == 6
    assert len(admin.get('/api/internal/attendance/report?month='+month).json['rows']) == 6
    assert len(admin.get('/api/internal/attendance/report?month='+month+'&user_id='+store.member['id']).json['rows']) == 5
    assert client.get('/api/internal/attendance/report?month=2025-12').json['counts'] == dict.fromkeys(attendance.STATUSES,0)
    exported = admin.get('/api/internal/attendance/export?month='+month+'&user_id='+store.member['id'])
    assert exported.status_code == 200
    book = load_workbook(BytesIO(exported.data))
    assert book.sheetnames == ['Detailed', 'Summary']
    assert book['Detailed'].max_row == 9
    assert {row[2] for row in book['Detailed'].iter_rows(min_row=5, values_only=True)} == {'Member'}
    assert list(book['Summary'].values)[4] == ('Member', 'Member', 1, 1, 1, 1, 1, 5, 2.5)
    assert list(book['Summary'].values)[5] == ('TOTAL', None, 1, 1, 1, 1, 1, 5, 2.5)


def test_admin_edit_audit_and_stale_revision(client, store, attendance_db):
    login(client,'Mahee'); draft = record(store.member)
    assert write(client,'attendance',draft).json['revision'] == 1
    admin = index.app.test_client(); login(admin,'OtherAdmin')
    draft.update(status='half_day',revision=1)
    assert write(admin,'attendance',draft).json['revision'] == 2
    draft['status'] = 'absent'
    assert write(client,'attendance',draft).status_code == 409
    query = '?user_id='+store.member['id']+'&date='+draft['date']
    entry = client.get('/api/internal/attendance/entry'+query).json['entry']
    assert entry['status'] == 'half_day' and entry['revision'] == 2
    audit = attendance_db.execute('select * from public.attendance_history order by id').fetchall()
    assert len(audit) == 2
    assert audit[0]['before_status'] is None
    assert audit[1]['before_status'] == 'present' and audit[1]['after_status'] == 'half_day'
    assert str(audit[1]['changed_by']) == store.admin['id']
    draft.update(status='half_day',revision=2)
    assert write(admin,'attendance',draft).json['revision'] == 2
    assert attendance_db.execute('select count(*) as n from public.attendance_history').fetchone()['n'] == 2


@pytest.mark.parametrize('field,value', [('status','holiday'),('status',{}),('revision',True),('revision',-1),('revision',None),('user_id',{}),('user_id','invalid')])
def test_invalid_entries_rejected(client, store, attendance_db, field, value):
    login(client,'OtherAdmin'); draft = record(store.member); draft[field] = value
    assert write(client,'attendance',draft).status_code == 400


@pytest.mark.parametrize('username', ['Member','OtherAdmin'])
def test_missing_and_inactive_accounts(client, store, attendance_db, username):
    login(client,username)
    draft = record(store.member); draft['user_id'] = str(uuid4())
    assert write(client,'attendance',draft).status_code == 404
    attendance_db.execute('update public.portal_users set active=false where id=%s',(store.member['id'],))
    response = write(client,'attendance',record(store.member))
    assert response.status_code == 400
    assert 'inactive' in response.json['message']
    assert attendance_db.execute('select count(*) as n from public.attendance_records').fetchone()['n'] == 0


def test_inactive_users_excluded_without_removing_history(client, store, attendance_db):
    login(client, 'OtherAdmin')
    for person in (store.owner, store.member):
        assert write(client, 'attendance', record(person)).status_code == 200
    attendance_db.execute('update public.portal_users set active=false where id=%s', (store.owner['id'],))
    team = client.get('/api/internal/attendance/team').json['people']
    assert {person['id'] for person in team} == {store.member['id'], store.admin['id']}
    entry = client.get('/api/internal/attendance/entry?user_id='+store.owner['id']+'&date='+attendance.today().isoformat())
    assert entry.json['entry'] is None
    stale = record(store.owner); stale.update(status='late', revision=1)
    assert write(client, 'attendance', stale).status_code == 400
    report = client.get('/api/internal/attendance/report').json
    assert [row['user_id'] for row in report['rows']] == [store.member['id']]
    assert report['counts']['present'] == 1 and report['present_days'] == 1
    filtered = client.get('/api/internal/attendance/report?user_id='+store.owner['id']).json
    assert filtered['rows'] == [] and filtered['present_days'] == 0
    assert filtered['counts'] == dict.fromkeys(attendance.STATUSES, 0)
    for query, expected_entries in (('', 1), ('?user_id='+store.owner['id'], 0)):
        response = client.get('/api/internal/attendance/export'+query)
        assert response.status_code == 200
        book = load_workbook(BytesIO(response.data))
        assert book['Detailed'].max_row == 4 + expected_entries
        assert book['Summary'].cell(book['Summary'].max_row, 8).value == expected_entries
        assert 'Mahee' not in str(list(book['Detailed'].values))
    assert attendance_db.execute('select count(*) as n from public.attendance_records').fetchone()['n'] == 2
    assert attendance_db.execute('select count(*) as n from public.attendance_history').fetchone()['n'] == 2
    # Inactive editors remain credited on active employees' records.
    attendance_db.execute('update public.attendance_records set updated_by=%s where user_id=%s',
                          (store.owner['id'], store.member['id']))
    assert client.get('/api/internal/attendance/report').json['rows'][0]['updated_by_name'] == 'Mahee'


def test_history_failure_rolls_back_record(client, store, attendance_db):
    login(client,'OtherAdmin')
    attendance_db.execute('alter table public.attendance_history add constraint reject_test check(false)')
    assert write(client,'attendance',record(store.member)).status_code == 503
    assert attendance_db.execute('select count(*) as n from public.attendance_records').fetchone()['n'] == 0


def test_member_can_create_and_edit_own_attendance(client, store, attendance_db):
    admin = index.app.test_client(); login(admin,'OtherAdmin')
    draft = record(store.member)
    assert write(admin,'attendance',draft).status_code == 200
    login(client,'Member')
    draft.update(status='absent',revision=1)
    assert write(client,'attendance',draft).json['revision'] == 2
    draft.update(date=(attendance.today()-timedelta(days=1)).isoformat(),revision=0)
    assert write(client,'attendance',draft).json['revision'] == 1
    saved = attendance_db.execute('select status,revision from public.attendance_records order by revision').fetchall()
    assert saved == [{'status':'absent','revision':1}, {'status':'absent','revision':2}]
    assert attendance_db.execute('select count(*) as n from public.attendance_history').fetchone()['n'] == 3
    assert client.get('/api/internal/attendance/report').status_code == 200


def test_member_invalid_write_rejected_before_database_access(client, store, monkeypatch):
    def no_connection():
        raise AssertionError('Invalid write reached the database')
    monkeypatch.setattr(attendance,'connect',no_connection)
    login(client,'Member')
    draft = record(store.admin); draft['status'] = 'holiday'
    response = write(client,'attendance',draft)
    assert response.status_code == 400
    assert 'Choose Present' in response.json['message']


def test_member_cannot_export_even_with_direct_url(client, store, monkeypatch):
    def no_report(*args):
        raise AssertionError('Non-admin reached export data')
    monkeypatch.setattr(attendance, 'read_report', no_report)
    login(client, 'Member')
    assert client.get('/api/internal/attendance/export?month=2026-01').status_code == 403


@pytest.mark.parametrize('username', ['Mahee', 'OtherAdmin'])
def test_admin_can_download_empty_workbook(client, store, monkeypatch, username):
    def report(user, month, requested):
        assert month == '2026-01' and requested == store.member['id']
        return dict(month=month, rows=[], counts=dict.fromkeys(attendance.STATUSES, 0), present_days=0)
    monkeypatch.setattr(attendance, 'read_report', report)
    login(client, username)
    response = client.get('/api/internal/attendance/export?month=2026-01&user_id='+store.member['id'])
    assert response.status_code == 200
    assert 'archet-attendance-2026-01.xlsx' in response.headers['Content-Disposition']
    book = load_workbook(BytesIO(response.data))
    assert book['Detailed'].max_row == 4
    assert book['Summary']['I5'].value == 0


def test_export_names_are_text_and_summary_groups_by_id():
    rows = [dict(user_id=str(n), display_name='=1+1', username='@employee'+str(n),
                 attendance_date='2026-01-01', status=status, updated_by_name='=2+2',
                 updated_at='2026-01-02T01:00:00+00:00', revision=1)
            for n, status in enumerate(('late', 'half_day'))]
    counts = dict.fromkeys(attendance.STATUSES, 0); counts.update(late=1, half_day=1)
    book = load_workbook(attendance.workbook_bytes(dict(month='2026-01', rows=rows, counts=counts, present_days=1.5)))
    assert book['Detailed']['B5'].value == '=1+1' and book['Detailed']['B5'].data_type == 's'
    assert book['Detailed']['E5'].data_type == 's' and book['Summary']['A5'].data_type == 's'
    assert book['Detailed']['F5'].value.isoformat() == '2026-01-01T19:00:00'
    assert book['Summary'].max_row == 7 and book['Summary']['I7'].value == 1.5
