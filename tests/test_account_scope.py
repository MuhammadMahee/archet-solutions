"""Account without portal access: routes, exports and role escalation are denied."""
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
        assert user['page_access'] == []
        assert user['dealer_access'] == [] and user['read_only'] is True


@pytest.mark.parametrize('path', ['calling-tree','attendance/team','attendance/entry','attendance/report',
    'users','quotes','invoices','quota','quota/excel','quota/template','workforce/status','workforce/conversations',
    'cases','cases/unread','cases/recipients','cases/report','cases/report/export','store-hours/history','compliance/history'])
def test_other_read_routes_denied(client, scoped, path):
    assert client.get('/api/internal/' + path).status_code == 403


@pytest.mark.parametrize('base', ['store-hours','compliance'])
@pytest.mark.parametrize('suffix', ['refresh','review','employees','rows','schedules/preview','schedules/apply','sheet/columns'])
def test_sheet_writes_denied_even_for_srh(client, scoped, base, suffix):
    assert write(client, base + '/' + suffix, {'dealer': 'SRH'}).status_code == 403


@pytest.mark.parametrize('path', ['sales','sales/export','store-hours','store-hours/export','store-hours/sheet',
    'store-hours/sheet/export','compliance','compliance/export','compliance/sheet','compliance/sheet/export'])
@pytest.mark.parametrize('query', ['', 'dealer=SRH', 'dealer=MAGIC', 'dealer=Connect','dealer=SRH&dealer=California','dealer=&dealer=ARM','store=Connect:S1'])
def test_query_tampering_denied_before_database(client, scoped, path, query):
    assert client.get('/api/internal/' + path + '?' + query).status_code == 403


def test_unknown_protected_route_is_denied(client, scoped):
    with index.app.test_request_context('/api/internal/future-sensitive-page'):
        with pytest.raises(portal.PortalError) as exc:
            portal.check_page_access(scoped)
        assert exc.value.status == 403


def test_existing_member_access_unchanged(client, store):
    assert login(client, 'Member').json['user']['dealer_access'] is None
    assert portal.allowed_pages(store.member)[-2:] == ['attendance','settings']


@pytest.mark.parametrize('base', ['store-hours', 'compliance'])
def test_presence_and_updates_denied(client, scoped, base):
    assert write(client, base + '/sheet/presence', {}).status_code == 403
    assert client.get('/api/internal/' + base + '/sheet/updates').status_code == 403


def test_logout_remains_available(client, scoped):
    assert write(client, 'logout', {}).status_code == 200
    assert client.get('/api/internal/me').status_code == 401
