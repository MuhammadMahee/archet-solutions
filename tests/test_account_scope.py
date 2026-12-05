"""Read-only access to two assigned stores, including exports and tampering checks."""
import pytest

from api import index, portal
from test_portal import store, client, login, write


@pytest.fixture
def scoped(client, store):
    user = store.add_user('AbdulMuqtadir', 'member')
    store.db('portal_users', 'PATCH', {'display_name': 'Abdul Muqtadir'}, id='eq.' + user['id'])
    assert login(client, 'abdulmuqtadir').status_code == 200
    return user


def test_exact_pages_survive_broader_grants_and_role(client, store, scoped):
    for changes in ({'role': 'member', 'page_access': None}, {'role': 'admin', 'page_access': list(portal.PAGE_OPTIONS)}, {'is_owner': True}):
        store.db('portal_users', 'PATCH', changes, id='eq.' + scoped['id'])
        user = client.get('/api/internal/me').json['user']
        assert user['page_access'] == ['callingtree', 'spreadsheet', 'compliance']
        assert user['dealer_access'] == ['Gas Station', 'MONSOON'] and user['read_only'] is True


@pytest.mark.parametrize('path', ['attendance/team','attendance/entry','attendance/report',
    'users','quotes','invoices','quota','quota/excel','quota/template','workforce/status','workforce/conversations',
    'cases','cases/unread','cases/recipients','cases/report','cases/report/export','store-hours/history','compliance/history'])
def test_other_read_routes_denied(client, scoped, path):
    assert client.get('/api/internal/' + path).status_code == 403


@pytest.mark.parametrize('base', ['store-hours','compliance'])
@pytest.mark.parametrize('suffix', ['refresh','review','employees','rows','schedules/preview','schedules/apply','sheet/columns'])
def test_sheet_writes_denied_even_for_srh(client, scoped, base, suffix):
    assert write(client, base + '/' + suffix, {'dealer': 'SRH'}).status_code == 403


@pytest.mark.parametrize('path', ['sales', 'sales/export'])
def test_unassigned_routes_denied(client, scoped, path):
    assert client.get('/api/internal/' + path).status_code == 403


def test_unknown_protected_route_is_denied(client, scoped):
    with index.app.test_request_context('/api/internal/future-sensitive-page'):
        with pytest.raises(portal.PortalError) as exc:
            portal.check_page_access(scoped)
        assert exc.value.status == 403


def test_existing_member_access_unchanged(client, store):
    assert login(client, 'Member').json['user']['dealer_access'] is None
    assert portal.allowed_pages(store.member)[-2:] == ['attendance','settings']




def test_logout_remains_available(client, scoped):
    assert write(client, 'logout', {}).status_code == 200
    assert client.get('/api/internal/me').status_code == 401


@pytest.fixture
def scoped_data(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from api import calling_tree, store_hours as sh
    from api.account_scope import SCOPED_STORES
    rows = [dict(dealer=d, store_id=s, market='OKLAHOMA', store='GAS STATION 1' if d=='Gas Station' else 'EUFLORA',
                 version_id='v1', filename='December.xlsx', worksheet='Sheet1', activated_at=datetime.now(timezone.utc))
            for d,s in sorted(SCOPED_STORES)]
    rows += [dict(rows[0], store_id='HIDDEN', store='SECRET SAME DEALER'),
             dict(rows[0], dealer='Connect', store_id='OTHER', store='SECRET OTHER DEALER')]
    class DB:
        def execute(self, sql, args=None):
            return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: {'day':None, 'revision':None})
    monkeypatch.setattr(index, 'sales_connect', lambda: nullcontext(DB()))
    monkeypatch.setattr(sh, 'connect', lambda: nullcontext(DB()))
    monkeypatch.setattr(calling_tree, 'active_roster', lambda _: rows)
    monkeypatch.setattr(calling_tree, 'source_catalog', lambda _: {})
    monkeypatch.setattr(sh, 'roster_with_schedules', lambda _: rows)
    return rows


def test_calling_tree_has_exactly_two_stores(client, scoped, scoped_data):
    response = client.get('/api/internal/calling-tree')
    assert response.status_code == 200
    assert {r['store'] for r in response.json['rows']} == {'GAS STATION 1','EUFLORA'}
    assert response.json['active']['row_count'] == 2
    assert all(r['time_zone']=='America/Chicago' for r in response.json['rows'])


@pytest.mark.parametrize('base', ['store-hours', 'compliance'])
@pytest.mark.parametrize('suffix', ['', '/sheet', '/export', '/sheet/export'])
@pytest.mark.parametrize('query', ['', '&dealer=Connect', '&store=Gas+Station:HIDDEN'])
def test_reports_and_exports_never_expose_other_stores(client, scoped, scoped_data, base, suffix, query):
    from io import BytesIO
    from openpyxl import load_workbook
    response = client.get('/api/internal/'+base+suffix+'?start=2026-12-01&end=2026-12-01'+query)
    assert response.status_code == 200
    if suffix.endswith('export'):
        book=load_workbook(BytesIO(response.data))
        text=str(list(book.active.values))
        assert 'SECRET' not in text
        assert ('EUFLORA' in text) == (not query)
    else:
        assert len(response.json['rows']) == (0 if query else 2)
        assert {s['store'] for s in response.json['directory']} == {'GAS STATION 1','EUFLORA'}
        assert 'SECRET' not in str(response.json)


@pytest.mark.parametrize('base', ['store-hours', 'compliance'])
def test_presence_is_private_and_read_only(client, scoped, scoped_data, base):
    result=write(client, base+'/sheet/presence', {})
    assert result.status_code==200 and result.json['peers']==[]
    assert client.get('/api/internal/'+base+'/sheet/updates').status_code==200


@pytest.mark.parametrize('path', ['calling-tree/preview', 'calling-tree/activate'])
def test_uploads_denied_even_if_promoted(client, store, scoped, path):
    store.db('portal_users', 'PATCH', {'role':'admin', 'is_owner':True}, id='eq.'+scoped['id'])
    assert write(client, path, {}).status_code == 403
