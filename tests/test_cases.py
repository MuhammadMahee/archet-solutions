"""Case validation plus opt-in SQL tests using session-local temporary tables only."""
import base64
from contextlib import contextmanager
from datetime import timedelta
from io import BytesIO
import os
from pathlib import Path
from uuid import uuid4
from threading import RLock

from PIL import Image
from openpyxl import load_workbook
import psycopg
from psycopg.rows import dict_row
import pytest
from zipfile import ZipFile

from api import cases, index
from api.portal import PortalError
from test_portal import client, store, login, write


def payload(to=None, cc=None, **changes):
    return dict(request_id=str(uuid4()), violation_date=cases.today().isoformat(),
                dealer='Connect', store_id='C1',
                employee_ntid='ntid-100', employee_name='Example Employee',
                case_type='Payment Fraud', subject='Review invoice', body='Evidence for review.',
                to=to or [str(uuid4())], cc=cc or [], attachments=[], **changes)


def picture():
    image=Image.new('RGB',(20,20),'red');data=BytesIO();image.save(data,format='PNG')
    return {'filename':'evidence.png','content':base64.b64encode(data.getvalue()).decode()}


def test_workbook_checkbox_id_links_formulas_and_literal_text():
    rows = [dict(id=str(uuid4()), date='2026-11-01', user='=Literal sender', filled_by='=Original submitter', filled_by_id='submitter-1', employee_ntid='00123',
                 employee_name='=Employee\x01', case_type='Rejections', status=status,
                 subject='=Subject', body='=Scenario\nFull details', dealer='Test', store_id='1',
                 store_name='Store', to_recipients='Owner', cc_recipients='Admin',
                 submitted_at='2026-11-01T12:00:00+00:00')
            for status in ('approved', 'approved', 'pending', 'not_approved')]
    rows.append({**rows[0], 'id': str(uuid4()), 'case_type': 'Theft'})
    data = dict(start='2026-11-01', end='2026-11-01', rows=rows, ranking=[],
                employee_summary=[dict(username='00123', name='=Employee', filled_by='=Original submitter', rejections=1, theft=1)])
    output = cases.report_workbook(data, 'https://portal.example/internal')
    book = load_workbook(output)
    summary, details = book['Summary'], book['Violation details']
    assert book.sheetnames == ['Summary', 'Violation details', 'Employee Commission', 'Employee summary']
    assert [summary.cell(4, n).data_type for n in (2, 3, 4)] == ['s', 's', 's']
    assert summary['D4'].value == '=Employee'
    assert summary['L3'].value == details['R3'].value == 'Filled by'
    assert summary['L4'].value == details['R4'].value == '=Original submitter'
    assert summary['L4'].data_type == details['R4'].data_type == 's'
    assert summary['G4'].value is True and summary['G6'].value is False
    assert summary['F4'].value == details['A4'].value == rows[0]['id']
    assert summary['H4'].hyperlink.target == 'https://portal.example/internal?case=' + rows[0]['id']
    assert summary['H4'].hyperlink.location == 'cases'
    assert details['I4'].value == '=Scenario\nFull details' and details['I4'].data_type == 's'
    assert 'MATCH(A4,Summary!$F$4:$F$8,0)' in details['B4'].value
    assert 'COUNTIFS' in summary['J4'].value
    assert summary.column_dimensions['J'].hidden
    rule = details.conditional_formatting[next(iter(details.conditional_formatting))][0]
    assert rule.formula == ['$B4="Approved"'] and rule.dxf.fill.bgColor.rgb == 'FFDFF5E9'
    cached = load_workbook(output, data_only=True)
    assert [cached['Violation details'].cell(n, 2).value for n in range(4, 8)] == ['Approved', 'Approved', 'Pending', 'Not Approved']
    assert cached['Summary']['J4'].value == cached['Summary']['J5'].value == 0.5
    assert cached['Summary']['J6'].value == cached['Summary']['J7'].value == 0
    assert cached['Employee summary']['C4'].value == 1
    assert cached['Employee summary']['D4'].value == 1
    assert cached['Employee summary']['E4'].value == 2500
    assert cached['Employee summary']['F4'].value == 0
    assert cached['Employee summary']['G4'].value == 2500
    assert book['Employee summary']['H4'].value == '=Original submitter'
    assert book['Employee summary']['H4'].data_type == 's'
    assert cached['Employee Commission']['B4'].value == 0
    assert cached['Employee Commission']['C4'].value == 2500
    assert cached['Employee Commission']['D4'].value == 2500
    assert book['Employee Commission']['A4'].data_type == 's'
    assert 'SUMIFS' in summary['Q4'].value
    assert 'QUOTIENT' in summary['O4'].value
    assert summary.auto_filter.ref == 'A3:U8'
    assert 'INT(S4/3)*IF(S4>=9,1100,1000)*100' in summary['U4'].value
    assert 'COUNTIFS' in summary['N4'].value
    assert 'Summary!$M$4:$M$8' in book['Employee Commission']['B4'].value
    with ZipFile(output) as archive:
        assert 'xl/featurePropertyBag/featurePropertyBag.xml' in archive.namelist()
        assert b'Checkbox' in archive.read('xl/featurePropertyBag/featurePropertyBag.xml')


@pytest.mark.parametrize('days,expected', [
    (0, 0), (1, 0), (2, 0), (3, 1000), (4, 1000), (5, 1000),
    (6, 2000), (7, 2000), (8, 2000), (9, 3300), (10, 3300), (11, 3300),
    (12, 4400), (13, 4400), (14, 4400), (15, 5500), (16, 5500), (17, 5500), (18, 6600),
])

def test_report_rejection_commission_thresholds(days, expected):
    rows = [dict(id=str(uuid4()), date=f'2026-11-{day + 1:02d}', user='Reviewer', filled_by='Original submitter', filled_by_id='submitter-1',
                 employee_ntid='EMP1', employee_name='Employee', case_type='Rejections',
                 status='approved', subject='Rejection', body='Scenario', dealer='Test',
                 store_id='1', store_name='Store', to_recipients='Owner', cc_recipients='',
                 submitted_at='2026-11-30T12:00:00+00:00') for day in range(days)]
    # A pending rejection and duplicate approved thefts do not inflate approved day counts.
    example = rows[0] if rows else dict(id=str(uuid4()), date='2026-11-01', user='Reviewer', filled_by='Original submitter', filled_by_id='submitter-1',
        employee_ntid='EMP1', employee_name='Employee', subject='Case', body='Scenario',
        dealer='Test', store_id='1', store_name='Store', to_recipients='Owner', cc_recipients='',
        submitted_at='2026-11-30T12:00:00+00:00')
    rows.extend([{**example, 'id': str(uuid4()), 'case_type': kind, 'status': status}
                 for kind, status in [('Rejections', 'pending'), ('Theft', 'approved'), ('Theft', 'approved')]])
    output = cases.report_workbook(dict(start='2026-11-01', end='2026-11-30', rows=rows,
        ranking=[], employee_summary=[dict(username='EMP1', name='Employee', filled_by='Original submitter', rejections=days, theft=1)]),
        'https://portal.example/internal')
    cached = load_workbook(output, data_only=True)['Employee summary']
    assert cached['C4'].value == days
    assert cached['D4'].value == 1
    assert cached['E4'].value == 2500
    assert cached['F4'].value == expected
    assert cached['G4'].value == expected + 2500
    sheet = load_workbook(output)['Employee summary']
    assert sheet['F4'].value == '=INT(C4/3)*IF(C4>=9,1100,1000)'
    assert sheet['G4'].value == '=E4+F4'
    assert sheet['F4'].comment is None
    assert all(cell.value is None for cell in sheet[2])
    assert sheet['H3'].value == 'Filled by'
    assert sheet['H4'].value == 'Original submitter'
    assert not sheet.data_validations.dataValidation
    assert sheet.auto_filter.ref == 'A3:H4'
    commissions = load_workbook(output, data_only=True)['Employee Commission']
    assert commissions['B4'].value == expected
    assert commissions['C4'].value == 2500
    assert commissions['D4'].value == expected + 2500



@pytest.mark.parametrize('same_name', [False, True])
def test_commission_splits_equally_between_people_not_duplicate_cases(same_name):
    def case(day, uid='alice', kind='Rejections', status='approved'):
        return dict(id=str(uuid4()), date=f'2026-11-{day:02d}', user='Reassigned sender',
            filled_by_id=uid, filled_by='Same Name' if same_name else uid.title(),
            employee_ntid='EMP1', employee_name='Employee', case_type=kind, status=status,
            subject='Review', body='Scenario', dealer='Test', store_id='1', store_name='Store',
            to_recipients='Owner', cc_recipients='', submitted_at='2026-11-30T12:00:00+00:00')
    rows = [case(day) for day in range(1, 5)]
    rows += [case(1), case(1), case(1, 'bob'), case(1, kind='Theft'), case(1, 'bob', 'Theft'),
             case(5, 'bob', status='pending'), case(6, 'bob', status='not_approved')]
    users, amounts = cases.case_commissions(rows)
    people = {r['user_id']: r for r in users}
    assert len(people) == 2
    assert people['alice']['rejection_commission'] == 875
    assert people['bob']['rejection_commission'] == 125
    assert people['alice']['theft_commission'] == people['bob']['theft_commission'] == 1250
    assert sum(r['rejection_commission'] for r in users) == 1000
    assert sum(r['total_commission'] for r in users) == 3500
    # Three duplicate Alice forms still get the same total share as Bob's one form.
    assert sum(amounts[rows[i]['id']][0] for i in (0, 4, 5)) == amounts[rows[6]['id']][0] == 125
    output = cases.report_workbook(dict(start='2026-11-01', end='2026-11-30', rows=rows,
        ranking=[], employee_summary=[dict(username='EMP1', name='Employee', filled_by='Alice, Bob', rejections=4, theft=1)]),
        'https://portal.example/internal')
    book = load_workbook(output, data_only=True)
    assert book['Employee summary']['F4'].value == 1000
    assert book['Employee summary']['G4'].value == 3500
    assert book['Employee Commission']['B4'].value == 875
    assert book['Employee Commission']['B5'].value == 125
    # Fewer than three approved employee-days earns no rejection commission.
    rows[2]['status'] = rows[3]['status'] = 'pending'
    people = {r['user_id']: r for r in cases.case_commissions(rows)[0]}
    assert people['alice']['rejection_commission'] == 0
    assert people['bob']['rejection_commission'] == 0


def test_commission_split_preserves_cents_with_three_submitters():
    rows = [dict(id=str(uuid4()), date='2026-11-01', employee_ntid='EMP1',
                 filled_by_id=uid, filled_by=uid, case_type='Theft', status='approved')
            for uid in ('charlie', 'alice', 'bob', 'alice')]
    users, _ = cases.case_commissions(rows)
    assert {r['user_id']: r['theft_commission'] for r in users} == {
        'alice': 833.34, 'bob': 833.33, 'charlie': 833.33}
    assert sum(r['theft_commission'] for r in users) == 2500


def test_employee_summary_approved_distinct_days_across_senders_and_pages(client,store,case_db):
    end = cases.today(); start = end - timedelta(days=1)
    rows = []
    # A duplicate on every row must still count as a single rejection day, even beyond page one.
    for n in range(55):
        rows.append((store.member['id'] if n % 2 else store.owner['id'], str(uuid4()), start,
                     '00123', 'Same Employee', 'Rejections', 'approved', None))
    rows.extend((store.member['id'], str(uuid4()), day, ntid, name, kind, status, deleted)
                for day, ntid, name, kind, status, deleted in (
                    (end, '00123', 'Same Employee', 'Rejections', 'approved', None),
                    (end, '00123', 'Same Employee', 'Theft', 'approved', None),
                    (end, '00123', 'Same Employee', 'Theft', 'approved', None),
                    (start, '00123', 'Same Employee', 'Theft', 'pending', None),
                    (start, '00123', 'Same Employee', 'Theft', 'not_approved', None),
                    (start, '00123', 'Same Employee', 'Theft', 'approved', end),
                    (start-timedelta(days=1), '00123', 'Same Employee', 'Rejections', 'approved', None),
                    (end, 'OTHER', 'Same Employee', 'Rejections', 'approved', None)))
    with case_db.cursor() as cur:
        cur.executemany('''insert into public.violation_cases(submitted_by,request_id,violation_date,
            employee_ntid,employee_name,case_type,status,deleted_at,sender_name,subject,body)
            values(%s,%s,%s,%s,%s,%s,%s,%s,'Sender','Subject','Scenario')''', rows)
    login(client)
    report = client.get(f'/api/internal/cases/report?start={start}&end={end}').json
    assert len(report['rows']) == 50 and report['has_more']
    assert {r['username']: r['filled_by'] for r in report['employee_summary']} == {'00123': 'Mahee, Member', 'OTHER': 'Member'}
    assert {r['username']: (r['rejections'], r['theft']) for r in report['employee_summary']} == {'00123': (2, 1), 'OTHER': (1, 0)}
    exported = client.get(f'/api/internal/cases/report/export?start={start}&end={end}')
    assert exported.status_code == 200
    book = load_workbook(BytesIO(exported.data), data_only=True)
    assert book['Employee summary']['C4'].value == 2
    assert book['Employee summary']['D4'].value == 1
    assert book['Employee summary']['H4'].value == 'Mahee, Member'
    commissions = {r['user_name']: r for r in report['employee_commission']}
    assert commissions['Mahee']['rejection_commission'] == 0
    assert commissions['Member']['rejection_commission'] == 0
    assert commissions['Member']['theft_commission'] == 2500
    assert sum(r['total_commission'] for r in commissions.values()) == 2500
    assert book['Employee Commission']['B4'].value == 0
    assert book['Employee Commission']['D5'].value == 2500


@pytest.mark.parametrize('field,value',[
    ('violation_date','bad'),('violation_date',(cases.today()+timedelta(days=1)).isoformat()),
    ('case_type','Unknown'),('to',[]),('to',['not-a-user']),('employee_name',''),
    ('employee_ntid',''),('subject',''),('body',''),('request_id','bad'),
    ('attachments',[{'filename':'x.svg','content':base64.b64encode(b'<svg/>').decode()}]),
    ('attachments',[picture()]*6),
])
def test_bad_draft_rejected(field,value):
    data=payload();data[field]=value
    with pytest.raises(PortalError):cases.validate_draft(data)


def test_custom_type_recipients_and_picture_validation():
    data=payload();data.update(case_type='Custom',custom_type='Unusual invoice',attachments=[picture()])
    result=cases.validate_draft(data)
    assert result['case_type']=='Unusual invoice' and result['employee_ntid']=='NTID-100'
    assert result['attachments'][0]['content_type']=='image/png'
    data['cc']=data['to']
    with pytest.raises(PortalError,match='only once'):cases.validate_draft(data)
    data['cc']=[];data['custom_type']=''
    with pytest.raises(PortalError):cases.validate_draft(data)


def test_picture_orientation_is_preserved_and_metadata_removed():
    source=Image.new('RGB',(10,20),'blue');exif=Image.Exif();exif[274]=6
    data=BytesIO();source.save(data,format='JPEG',exif=exif)
    saved=cases.validate_images([{'filename':'photo.jpg','content':base64.b64encode(data.getvalue()).decode()}])[0]
    with Image.open(BytesIO(saved['data'])) as result:
        assert result.size==(20,10)
        assert not result.getexif()


def test_unauthenticated_and_member_admin_routes(client):
    assert client.get('/api/internal/cases').status_code==401
    assert client.get('/api/internal/cases/recipients').status_code==401
    assert client.get('/api/internal/cases/report/export').status_code==401
    login(client,'Member')
    assert client.get('/api/internal/cases/report').status_code==403
    assert client.get('/api/internal/cases/report/export').status_code==403
    assert client.get('/api/internal/cases?folder=all').status_code==403
    assert write(client,'cases/'+str(uuid4())+'/review',{'status':'approved','revision':1},'PATCH').status_code==403
    assert client.post('/api/internal/cases',json=payload()).status_code==403


def test_report_export_requires_report_grant_and_valid_dates(client,store):
    store.db('portal_users','PATCH',{'page_access':['cases','inbox']},id='eq.'+store.admin['id'])
    login(client,'OtherAdmin')
    assert client.get('/api/internal/cases/report/export?start=2026-11-01&end=2026-11-15').status_code==403
    store.db('portal_users','PATCH',{'page_access':['case-report']},id='eq.'+store.admin['id'])
    for query in ('', '?start=invalid&end=2026-11-15', '?start=2026-11-15&end=2026-11-01'):
        assert client.get('/api/internal/cases/report/export'+query).status_code==400


def test_report_export_all_filtered_rows_and_safe_excel(client,store,case_db):
    start=cases.today()-timedelta(days=2);end=cases.today()-timedelta(days=1)
    rows=[]
    for n in range(55):
        rows.append((store.member['id'],'=Literal sender',str(uuid4()),start if n%2 else end,
                     '00123','=Literal employee\x01','Payment Fraud',('pending','approved','not_approved')[n%3],None))
    rows.extend((store.member['id'],'Excluded',str(uuid4()),day,'EXCLUDED','Outside range','Theft','pending',deleted)
                for day,deleted in ((start-timedelta(days=1),None),(end+timedelta(days=1),None),(start,cases.today())))
    with case_db.cursor() as cur:
        cur.executemany('''insert into public.violation_cases(submitted_by,sender_name,request_id,violation_date,
            employee_ntid,employee_name,case_type,status,deleted_at,subject,body)
            values(%s,%s,%s,%s,%s,%s,%s,%s,%s,'Test','Test')''',rows)
    store.db('portal_users','PATCH',{'page_access':['case-report']},id='eq.'+store.admin['id'])
    login(client,'OtherAdmin')
    query=f'?start={start}&end={end}'
    report=client.get('/api/internal/cases/report'+query).json
    assert len(report['rows'])==50 and report['has_more'] and report['total']==55
    response=client.get('/api/internal/cases/report/export'+query+'&offset=50')
    assert response.status_code==200
    assert f'Case-Report-{start}-to-{end}.xlsx' in response.headers['Content-Disposition']
    assert response.headers['Cache-Control']=='no-store'
    book=load_workbook(BytesIO(response.data))
    sheet=book['Summary']
    assert sheet.max_row==58
    assert {row[0].value.date() for row in list(sheet)[3:]}=={start,end}
    assert sheet['C4'].value=='00123' and sheet['C4'].data_type=='s'
    assert sheet['B4'].value=='=Literal sender' and sheet['B4'].data_type=='s'
    assert sheet['D4'].value=='=Literal employee' and sheet['D4'].data_type=='s'
    assert book['Employee Commission']['A4'].value=='Member'
    cached=load_workbook(BytesIO(response.data),data_only=True)
    assert [cached['Employee Commission'].cell(4,col).value for col in (2,3,4)]==[0,0,0]
    empty=client.get(f'/api/internal/cases/report/export?start={end+timedelta(days=2)}&end={end+timedelta(days=2)}')
    assert empty.status_code==200
    empty_book=load_workbook(BytesIO(empty.data))
    assert all(s.max_row==3 for s in empty_book)


@pytest.fixture
def case_db(monkeypatch,store):
    if os.getenv('CASE_TEST_DB')!='1':pytest.skip('Set CASE_TEST_DB=1 to run isolated temporary-table SQL integration tests.')
    store.add_user('Outsider','member')
    # Temporary tables are private to this connection and disappear when closed.
    # The adapter redirects every cases query; no public table is mutated.
    conn=psycopg.connect(os.environ['SUPABASE_DB_URL'],autocommit=True,row_factory=dict_row,connect_timeout=15)
    conn.execute('create temp table portal_users(id uuid primary key,username text,display_name text,active boolean)')
    for user in store.tables['portal_users']:
        conn.execute('insert into pg_temp.portal_users values(%s,%s,%s,%s)',(user['id'],user['username'],user['display_name'],user['active']))
    migration=(Path(__file__).parents[1]/'supabase/migrations/030_violation_cases.sql').read_text()
    ddl=migration.split('alter table public.violation_cases enable row level security;')[0]
    ddl=ddl.replace('create table public.','create temp table pg_temp.').replace('public.','pg_temp.')
    conn.execute(ddl,prepare=False)
    editing=(Path(__file__).parents[1]/'supabase/migrations/031_case_editing.sql').read_text()
    ddl=editing.split('alter table public.case_edits enable row level security;')[0]
    conn.execute(ddl.replace('create table public.','create temp table pg_temp.').replace('public.','pg_temp.'),prepare=False)
    locations=(Path(__file__).parents[1]/'supabase/migrations/032_case_locations.sql').read_text()
    conn.execute(locations.replace('public.','pg_temp.'),prepare=False)
    conn.execute('create temp table calling_tree_versions(id integer primary key,status text,filename text,worksheet text,activated_at timestamptz)')
    conn.execute("insert into pg_temp.calling_tree_versions values(1,'active','Test.xlsx','Stores',now())")
    conn.execute('create temp table calling_tree_stores(version_id integer,dealer text,store_id text,store text,market text,row_number integer)')
    conn.execute("""insert into pg_temp.calling_tree_stores values
        (1,'Connect','C1','EXAMPLE STORE','DALLAS',1),
        (1,'Connect','C2','SECOND STORE','DALLAS',2),
        (1,'ARBF','A1','EULESS','TOTAL',3)""")

    class Cursor:
        def __enter__(self):self.raw=conn.cursor();return self
        def __exit__(self,*args):self.raw.close()
        def executemany(self,sql,params):return self.raw.executemany(sql.replace('public.','pg_temp.'),params)

    connection_lock = RLock()

    class DB:
        # Browser requests share this one temporary-table connection. Keep transactions separate.
        def __enter__(self):connection_lock.acquire();return self
        def __exit__(self,*args):connection_lock.release()
        def execute(self,sql,params=None):return conn.execute(sql.replace('public.','pg_temp.'),params)
        def transaction(self):return conn.transaction()
        def cursor(self):return Cursor()

    db=DB();monkeypatch.setattr(cases,'connect',lambda:db)
    try:yield db
    finally:conn.close()


def signed_in(name):
    result=index.app.test_client();assert login(result,name).status_code==200;return result


def test_calling_tree_locations_are_validated_saved_and_editable_by_admin_only(client,store,case_db):
    login(client,'Member')
    options=client.get('/api/internal/cases/recipients').json['stores']
    assert {(s['dealer'],s['store_id']) for s in options}=={('Connect','C1'),('Connect','C2'),('ARBF','A1')}
    for location in ({},{'dealer':'Connect'},{'dealer':'ARBF','store_id':'C1'},{'dealer':'Unknown','store_id':'C1'}):
        draft=payload([store.owner['id']]);draft.pop('dealer');draft.pop('store_id');draft.update(location)
        assert write(client,'cases',draft).status_code==400
    draft=payload([store.owner['id']]);draft['store_name']='Forged name'
    cid=write(client,'cases',draft).json['id']
    saved=client.get('/api/internal/cases/'+cid).json['case']
    assert (saved['dealer'],saved['store_id'],saved['store_name'])==('Connect','C1','EXAMPLE STORE')
    assert client.get('/api/internal/cases').json['cases'][0]['store_name']=='EXAMPLE STORE'
    assert write(client,'cases/'+cid,{'revision':1,'dealer':'ARBF','store_id':'A1'},'PATCH').status_code==403
    owner=signed_in('Mahee')
    assert write(owner,'cases/'+cid+'/review',{'revision':1,'status':'approved'},'PATCH').status_code==200
    assert write(owner,'cases/'+cid,{'revision':2,'dealer':'ARBF','store_id':'C1'},'PATCH').status_code==400
    assert write(owner,'cases/'+cid,{'revision':2,'dealer':'ARBF','store_id':'A1'},'PATCH').status_code==200
    edited=owner.get('/api/internal/cases/'+cid).json
    assert edited['case']['store_name']=='EULESS' and edited['case']['status']=='pending'
    assert edited['edits'][0]['changed_fields']==['dealer','store_id','store_name']
    # Retired selections and legacy cases can still receive recipient/content edits.
    case_db.execute("delete from public.calling_tree_stores where store_id='A1'")
    assert write(owner,'cases/'+cid,{'revision':3,'subject':'Updated'},'PATCH').status_code==200
    case_db.execute("update public.violation_cases set dealer='',store_id='',store_name='' where id=%s",(cid,))
    assert write(client,'cases/'+cid,{'revision':4,'cc':[store.admin['id']]},'PATCH').status_code==200


def test_case_page_grants_are_independent_and_enforced(client,store,case_db):
    login(client)
    cid=write(client,'cases',payload([store.member['id']])).json['id']
    store.db('portal_users','PATCH',{'page_access':['inbox']},id='eq.'+store.member['id'])
    member=signed_in('Member')
    assert member.get('/api/internal/cases?folder=inbox').status_code==200
    assert member.get('/api/internal/cases/'+cid).status_code==200
    assert member.get('/api/internal/cases/unread').status_code==200
    assert member.get('/api/internal/cases').status_code==403
    assert write(member,'cases',payload([store.owner['id']])).status_code==403
    store.db('portal_users','PATCH',{'page_access':['cases']},id='eq.'+store.member['id'])
    member=signed_in('Member')
    assert member.get('/api/internal/cases').status_code==200
    assert member.get('/api/internal/cases?folder=inbox').status_code==403
    assert member.get('/api/internal/cases/unread').status_code==403
    store.db('portal_users','PATCH',{'page_access':['case-report']},id='eq.'+store.admin['id'])
    admin=signed_in('OtherAdmin');day=cases.today().isoformat()
    assert admin.get('/api/internal/cases/report?start='+day+'&end='+day).status_code==200
    assert admin.get('/api/internal/cases/'+cid).status_code==200
    assert admin.get('/api/internal/cases').status_code==403
    store.db('portal_users','PATCH',{'page_access':['cases','inbox']},id='eq.'+store.admin['id'])
    admin=signed_in('OtherAdmin')
    assert admin.get('/api/internal/cases/report?start='+day+'&end='+day).status_code==403


def test_store_rename_and_page_access_migration_preserves_records(store,case_db):
    # Every table is session-local; exercise the complete production data migration.
    case_db.execute("alter table public.portal_users add column role text default 'member', add column page_access text[]")
    case_db.execute("alter table public.portal_users add constraint portal_page_access_valid check(page_access is null or cardinality(page_access)<=9)")
    case_db.execute("update public.portal_users set page_access=array['sales'] where id=%s",(store.member['id'],))
    case_db.execute("update public.portal_users set role='admin',page_access=array[]::text[] where id=%s",(store.admin['id'],))
    case_db.execute("update public.calling_tree_stores set store='EULESS' where store_id='A1'")
    case_db.execute('create temp table public.store_hours_directory(store_id text,store text,updated_at timestamptz)')
    case_db.execute("insert into public.store_hours_directory values('A1','EULESS',now())")
    for table in ('store_time_punches','sales_performance'):
        case_db.execute(f'create temp table public.{table}(store text)')
        case_db.execute(f"insert into public.{table} values('EULESS')")
    for table in ('store_hours_employee_reviews','compliance_employee_reviews'):
        case_db.execute(f'create temp table public.{table}(cell_overrides jsonb,revision integer)')
        case_db.execute(f'''insert into public.{table} values('{{"store":"EULESS","employee":"Original"}}',4)''')
    migration=(Path(__file__).parents[1]/'supabase/migrations/033_store_name_and_case_page_access.sql').read_text()
    case_db.execute(migration)
    assert case_db.execute('select store_id,store from public.store_hours_directory').fetchone()=={'store_id':'A1','store':'109 MARTHA ST SUITE 227'}
    for table in ('store_time_punches','sales_performance'):
        assert case_db.execute(f'select store from public.{table}').fetchone()['store']=='109 MARTHA ST SUITE 227'
    for table in ('store_hours_employee_reviews','compliance_employee_reviews'):
        row=case_db.execute(f'select * from public.{table}').fetchone()
        assert row['cell_overrides']=={'store':'109 MARTHA ST SUITE 227','employee':'Original'} and row['revision']==5
    rows={str(r['id']):r for r in case_db.execute('select id,page_access from public.portal_users').fetchall()}
    assert set(rows[store.member['id']]['page_access'])=={'sales','cases','inbox'}
    assert set(rows[store.admin['id']]['page_access'])=={'cases','inbox','case-report'}
    assert rows[store.owner['id']]['page_access'] is None
    cid=case_db.execute('''insert into public.violation_cases(submitted_by,sender_name,request_id,
        violation_date,employee_ntid,employee_name,case_type,subject,body,dealer,store_id,store_name)
        values(%s,'Member',%s,%s,'N1','Example','Theft','Example','Details','ARBF','A1','109 MARTHA ST SUITE 227') returning id''',
        (store.member['id'],str(uuid4()),cases.today())).fetchone()['id']
    restore=(Path(__file__).parents[1]/'supabase/migrations/034_restore_euless_store_name.sql').read_text()
    case_db.execute(restore)
    assert case_db.execute('select store_id,store from public.store_hours_directory').fetchall()==[{'store_id':'A1','store':'EULESS'}]
    assert case_db.execute("select store_id,store from public.calling_tree_stores where store_id='A1'").fetchall()==[{'store_id':'A1','store':'EULESS'}]
    for table in ('store_time_punches','sales_performance'):
        assert case_db.execute(f'select store from public.{table}').fetchall()==[{'store':'EULESS'}]
    for table in ('store_hours_employee_reviews','compliance_employee_reviews'):
        assert case_db.execute(f'select * from public.{table}').fetchall()==[{'cell_overrides':{'store':'EULESS','employee':'Original'},'revision':6}]
    assert case_db.execute('select store_id,store_name,revision from public.violation_cases where id=%s',(cid,)).fetchone()=={'store_id':'A1','store_name':'EULESS','revision':2}


def test_send_inbox_privacy_attachments_and_retry(client,store,case_db):
    login(client,'Member')
    draft=payload([store.owner['id']],[store.admin['id']]);draft['attachments']=[picture()]
    sent=write(client,'cases',draft);assert sent.status_code==201,sent.json
    cid=sent.json['id']
    assert write(client,'cases',draft).json['id']==cid
    assert len(client.get('/api/internal/cases').json['cases'])==1
    owner=signed_in('Mahee');cc=signed_in('OtherAdmin');outsider=signed_in('Outsider')
    assert owner.get('/api/internal/cases/unread').json['count']==1
    assert cc.get('/api/internal/cases/unread').json['count']==1
    assert len(owner.get('/api/internal/cases?folder=inbox').json['cases'])==1
    assert outsider.get('/api/internal/cases?folder=inbox').json['cases']==[]
    assert outsider.get('/api/internal/cases/'+cid).status_code==404
    detail=owner.get('/api/internal/cases/'+cid).json
    assert len(detail['recipients'])==2 and detail['case']['employee_ntid']=='NTID-100'
    aid=detail['attachments'][0]['id'];url='/api/internal/cases/'+cid+'/attachments/'+aid
    assert owner.get(url).mimetype=='image/png'
    assert outsider.get(url).status_code==404
    assert client.get(url).status_code==200
    assert owner.get('/api/internal/cases/unread').json['count']==1 # GET is read-only
    assert write(owner,'cases/'+cid+'/read',{}).status_code==200
    assert owner.get('/api/internal/cases/unread').json['count']==0
    assert cc.get('/api/internal/cases/unread').json['count']==1


def test_atomic_delivery_review_conflicts_and_report(client,store,case_db):
    login(client,'Member')
    draft=payload([store.owner['id']],cc=[str(uuid4())])
    assert write(client,'cases',draft).status_code==400
    assert case_db.execute('select count(*) as n from public.violation_cases').fetchone()['n']==0
    draft['cc']=[]
    cid=write(client,'cases',draft).json['id']
    second=payload([store.owner['id']]);second['violation_date']=(cases.today()-timedelta(days=7)).isoformat()
    assert write(client,'cases',second).status_code==201
    owner=signed_in('Mahee')
    assert write(owner,'cases/'+cid+'/review',{'status':'approved','revision':1},'PATCH').status_code==200
    assert write(owner,'cases/'+cid+'/review',{'status':'not_approved','revision':1},'PATCH').status_code==409
    assert write(owner,'cases/'+cid+'/review',{'status':'not_approved','revision':2},'PATCH').status_code==200
    detail=owner.get('/api/internal/cases/'+cid).json
    assert detail['case']['status']=='not_approved' and len(detail['reviews'])==2
    today=cases.today().isoformat()
    report=owner.get('/api/internal/cases/report?start='+today+'&end='+today)
    assert report.status_code==200,report.json
    data=report.json
    assert data['total']==1 and len(data['rows'])==1
    assert data['rows'][0]['user']=='Member'
    assert data['ranking'][0]['submitted']==1 and data['ranking'][0]['not_approved']==1
    for _ in range(2):
        assert write(owner,'cases',payload([store.member['id']])).status_code==201
    ranked=owner.get('/api/internal/cases/report?start='+today+'&end='+today).json
    assert ranked['total']==3
    assert [(r['user_name'],r['submitted']) for r in ranked['ranking']]==[('Mahee',2),('Member',1)]
    assert owner.get('/api/internal/cases/report?start=2026-11-10&end=2026-11-01').status_code==400


def test_disabled_recipient_pagination_and_restricted_pages(client,store,case_db):
    store.db('portal_users','PATCH',{'page_access':['cases','inbox']},id='eq.'+store.member['id'])
    login(client,'Member')
    pages=client.get('/api/internal/me').json['user']['page_access']
    assert {'callingtree','cases','inbox'}<=set(pages)
    assert 'case-report' not in pages
    assert client.get('/api/internal/cases/recipients').status_code==200
    case_db.execute('update public.portal_users set active=false where id=%s',(store.admin['id'],))
    assert write(client,'cases',payload([store.admin['id']])).status_code==400
    assert client.get('/api/internal/cases?offset=-1').status_code==400
    assert client.get('/api/internal/cases?status=invalid').status_code==400
    # Fixed ordering and page boundaries use real PostgreSQL queries.
    for n in range(51):
        case_db.execute('''insert into public.violation_cases(submitted_by,sender_name,request_id,
            violation_date,employee_ntid,employee_name,case_type,subject,body)
            values(%s,'Member',%s,%s,'N1','Example','Theft',%s,'Details')''',
            (store.member['id'],str(uuid4()),cases.today(),'Case '+str(n)))
    first=client.get('/api/internal/cases').json;second=client.get('/api/internal/cases?offset=50').json
    assert len(first['cases'])==50 and first['has_more']
    assert len(second['cases'])==1 and not second['has_more']
    assert first['cases'][0]['id']!=second['cases'][0]['id']


def test_sender_edits_only_recipients_and_recipient_access_is_revoked(client,store,case_db):
    login(client,'Member')
    outsider=next(u for u in store.tables['portal_users'] if u['username']=='Outsider')
    cid=write(client,'cases',payload([outsider['id']],[store.admin['id']])).json['id']
    other=signed_in('Outsider');owner=signed_in('Mahee')
    assert other.get('/api/internal/cases/'+cid).json['case']['can_edit'] is False
    assert write(other,'cases/'+cid,{'revision':1,'to':[store.owner['id']]},'PATCH').status_code==403
    assert write(other,'cases/'+cid,{'revision':1},'DELETE').status_code==403
    for key,value in [('sender_id',store.owner['id']),('submitted_by',store.owner['id']),('subject','Changed'),
                      ('dealer','ARBF'),('store_id','A1'),('store_name','Forged'),
                      ('body','Changed'),('employee_name','Changed'),('case_type','Theft'),('attachments',[]),
                      ('remove_attachments',[]),('status','approved')]:
        assert write(client,'cases/'+cid,{'revision':1,key:value},'PATCH').status_code==403
    assert write(owner,'cases/'+cid+'/review',{'revision':1,'status':'approved'},'PATCH').status_code==200
    response=write(client,'cases/'+cid,{'revision':2,'to':[store.owner['id']],'cc':[store.admin['id']]},'PATCH')
    assert response.status_code==200,response.json
    updated=client.get('/api/internal/cases/'+cid).json
    assert updated['case']['status']=='approved' and updated['case']['revision']==3
    assert updated['edits'][0]['changed_fields']==['to']
    assert other.get('/api/internal/cases/'+cid).status_code==404
    assert other.get('/api/internal/cases?folder=inbox').json['cases']==[]
    assert other.get('/api/internal/cases/unread').json['count']==0
    assert owner.get('/api/internal/cases/unread').json['count']==1
    assert write(client,'cases/'+cid,{'revision':2,'to':[store.owner['id']]},'PATCH').status_code==409
    assert write(client,'cases/'+cid,{'revision':3,'to':[]},'PATCH').status_code==400
    assert write(client,'cases/'+cid,{'revision':3,'cc':[store.owner['id']]},'PATCH').status_code==400
    assert client.get('/api/internal/cases/'+cid).json['case']['revision']==3


def test_admin_changes_sender_details_pictures_and_report_attribution(client,store,case_db):
    login(client,'Member')
    outsider=next(u for u in store.tables['portal_users'] if u['username']=='Outsider')
    draft=payload([store.member['id']],[store.owner['id']]);draft['attachments']=[picture()]
    cid=write(client,'cases',draft).json['id'];owner=signed_in('Mahee')
    aid=client.get('/api/internal/cases/'+cid).json['attachments'][0]['id']
    assert write(owner,'cases/'+cid+'/review',{'status':'approved','revision':1},'PATCH').status_code==200
    changed=write(owner,'cases/'+cid,{'revision':2,'sender_id':outsider['id'],
        'subject':'Corrected subject','case_type':'Custom','custom_type':'Invoice error',
        'employee_ntid':'updated-ntid','body':'Corrected details','remove_attachments':[aid]},'PATCH')
    assert changed.status_code==200,changed.json
    result=owner.get('/api/internal/cases/'+cid).json
    assert result['case']['sender_id']==outsider['id'] and result['case']['sender_name']=='Outsider'
    assert result['case']['submitted_by']==store.member['id'] # original creator remains immutable
    assert result['case']['filled_by']=='Member'
    assert result['case']['status']=='pending' and result['case']['reviewed_by'] is None
    assert result['case']['case_type']=='Invoice error' and result['case']['employee_ntid']=='UPDATED-NTID'
    assert result['attachments']==[] and 'sender' in result['edits'][0]['changed_fields']
    assert owner.get('/api/internal/cases/'+cid+'/attachments/'+aid).status_code==404
    assert client.get('/api/internal/cases').json['cases']==[]
    assert client.get('/api/internal/cases/'+cid).json['case']['can_edit'] is False # still a recipient
    assert write(client,'cases/'+cid,{'revision':3,'to':[store.owner['id']]},'PATCH').status_code==403
    assert write(client,'cases/'+cid,{'revision':3},'DELETE').status_code==403
    sender=signed_in('Outsider')
    assert sender.get('/api/internal/cases').json['cases'][0]['can_edit'] is True
    assert write(sender,'cases/'+cid,{'revision':3,'cc':[store.admin['id']]},'PATCH').status_code==200
    assert write(client,'cases',draft).json['id']==cid # retry cannot duplicate a reassigned case
    today=cases.today().isoformat()
    report=owner.get('/api/internal/cases/report?start='+today+'&end='+today).json
    assert report['ranking'][0]['user_name']=='Outsider' and report['rows'][0]['user']=='Outsider'
    assert report['rows'][0]['filled_by']=='Member'
    assert report['employee_commission'][0]['user_id']==store.member['id']
    assert report['employee_commission'][0]['user_name']=='Member'
    exported=owner.get('/api/internal/cases/report/export?start='+today+'&end='+today)
    book=load_workbook(BytesIO(exported.data),data_only=True)
    assert book['Summary']['L4'].value == book['Violation details']['R4'].value == 'Member'
    assert book['Summary']['B4'].value == 'Outsider'
    invalid=write(owner,'cases/'+cid,{'revision':4,'sender_id':str(uuid4())},'PATCH')
    assert invalid.status_code==400
    assert write(owner,'cases/'+cid,{'revision':4,'remove_attachments':[str(uuid4())]},'PATCH').status_code==400
    assert owner.get('/api/internal/cases/'+cid).json['case']['revision']==4
    audit=case_db.execute('select before_state,after_state from public.case_edits where case_id=%s order by id',(cid,)).fetchall()
    assert audit[0]['before_state']['sender_id']==store.member['id'] and audit[0]['after_state']['sender_id']==outsider['id']


def test_sender_and_admin_delete_hide_case_inbox_pictures_and_reports(client,store,case_db):
    login(client,'Member');owner=signed_in('Mahee')
    draft=payload([store.owner['id']]);draft['attachments']=[picture()]
    cid=write(client,'cases',draft).json['id']
    aid=client.get('/api/internal/cases/'+cid).json['attachments'][0]['id']
    assert write(client,'cases/'+cid,{'revision':2},'DELETE').status_code==409
    assert client.delete('/api/internal/cases/'+cid,json={'revision':1}).status_code==403
    response=write(client,'cases/'+cid,{'revision':1},'DELETE')
    assert response.status_code==200,response.json
    assert client.get('/api/internal/cases').json['cases']==[]
    assert owner.get('/api/internal/cases?folder=all').json['cases']==[]
    assert owner.get('/api/internal/cases?folder=inbox').json['cases']==[]
    assert owner.get('/api/internal/cases/unread').json['count']==0
    assert client.get('/api/internal/cases/'+cid).status_code==404
    assert owner.get('/api/internal/cases/'+cid+'/attachments/'+aid).status_code==404
    assert write(owner,'cases/'+cid+'/review',{'revision':2,'status':'approved'},'PATCH').status_code==404
    assert write(owner,'cases/'+cid,{'revision':2,'subject':'Resurrect'},'PATCH').status_code==404
    assert write(client,'cases',draft).status_code==409
    today=cases.today().isoformat()
    assert owner.get('/api/internal/cases/report?start='+today+'&end='+today).json['total']==0
    record=case_db.execute('select deleted_at,deleted_by from public.violation_cases where id=%s',(cid,)).fetchone()
    assert record['deleted_at'] and str(record['deleted_by'])==store.member['id']
    cid2=write(client,'cases',payload([store.admin['id']])).json['id']
    assert write(owner,'cases/'+cid2,{'revision':1},'DELETE').status_code==200


@pytest.mark.parametrize('dealer', ['SRH', 'MAGIC', 'Smoke Magic', 'SUPREME'])
def test_retired_store_cases_hidden_everywhere_without_deleting(client, store, case_db, dealer):
    login(client)
    draft = payload([store.member['id']])
    draft['attachments'] = [picture()]
    cid = write(client, 'cases', draft).json['id']
    aid = client.get('/api/internal/cases/' + cid).json['attachments'][0]['id']
    # Archive the location in temporary tables only; the underlying case stays intact.
    case_db.execute('update public.violation_cases set dealer=%s where id=%s', (dealer, cid))
    for folder in ('sent', 'all', 'inbox'):
        assert client.get('/api/internal/cases?folder=' + folder).json['cases'] == []
    member = signed_in('Member')
    assert member.get('/api/internal/cases?folder=inbox').json['cases'] == []
    assert member.get('/api/internal/cases/unread').json['count'] == 0
    for actor in (client, member):
        assert actor.get('/api/internal/cases/' + cid).status_code == 404
        assert actor.get('/api/internal/cases/' + cid + '/attachments/' + aid).status_code == 404
    assert write(client, 'cases/' + cid, {'revision': 1, 'subject': 'Edit'}, 'PATCH').status_code == 404
    day = cases.today().isoformat()
    query = '?start=' + day + '&end=' + day
    report = client.get('/api/internal/cases/report' + query).json
    assert report['total'] == 0 and report['rows'] == report['ranking'] == report['employee_summary'] == []
    export = client.get('/api/internal/cases/report/export' + query)
    assert export.status_code == 200
    values = [c.value for ws in load_workbook(BytesIO(export.data)) for row in ws for c in row]
    assert dealer not in values and cid not in values
    saved = case_db.execute('select dealer,deleted_at from public.violation_cases where id=%s', (cid,)).fetchone()
    assert saved['dealer'] == dealer and saved['deleted_at'] is None
    assert case_db.execute('select count(*) as count from public.case_attachments where case_id=%s', (cid,)).fetchone()['count'] == 1
