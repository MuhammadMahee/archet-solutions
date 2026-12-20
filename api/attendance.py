"""Team attendance: admins and members can manage attendance for the whole team."""
from calendar import monthrange
from datetime import date, datetime
from io import BytesIO
import re

from flask import g, jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from api.portal import PortalError, body, require_user, valid_id
from api.sales import CENTRAL, connect, today

STATUSES = {'present': 'Present', 'absent': 'Absent', 'weekly_off': 'Weekly Off', 'half_day': 'Half Day', 'late': 'Late'}


def target_user(user, requested=None):
    if requested is not None and not isinstance(requested, str):
        raise PortalError('Choose a valid team member.')
    return valid_id(requested if requested else str(user['id']))


def attendance_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError
        day = date.fromisoformat(value)
        if day > today():
            raise ValueError
        return day
    except ValueError:
        raise PortalError('Choose a valid attendance date ending today or earlier.') from None


def month_dates(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}', value):
            raise ValueError
        start = date.fromisoformat(value + '-01')
        return start, start.replace(day=monthrange(start.year, start.month)[1])
    except ValueError:
        raise PortalError('Choose a valid report month.') from None


def record_view(row):
    return {**row, 'user_id': str(row['user_id']),
            'attendance_date': row['attendance_date'].isoformat(),
            'updated_at': row['updated_at'].isoformat()}


def read_report(user, month, requested=None):
    start, end = month_dates(month)
    uid = target_user(user, requested) if requested else None
    with connect() as conn:
        rows = conn.execute('''select a.user_id,u.display_name,u.username,a.attendance_date,
            a.status,a.revision,a.updated_at,editor.display_name as updated_by_name
            from public.attendance_records a join public.portal_users u on u.id=a.user_id
            join public.portal_users editor on editor.id=a.updated_by
            where u.active=true and a.attendance_date between %s and %s and (%s::uuid is null or a.user_id=%s::uuid)
            order by a.attendance_date desc,lower(u.display_name),u.id''', (start, end, uid, uid)).fetchall()
    counts = {status: 0 for status in STATUSES}
    for row in rows:
        counts[row['status']] += 1
    return dict(rows=[record_view(row) for row in rows], counts=counts, month=month,
                present_days=counts['present'] + counts['late'] + counts['half_day'] * 0.5)


def workbook_bytes(data, filtered=False):
    book = Workbook()
    detail = book.active
    detail.title = 'Detailed'
    summary = book.create_sheet('Summary')
    detail_headers = ['Date', 'Team member', 'Username', 'Status', 'Last updated by', 'Last updated (Central)', 'Revision']
    summary_headers = ['Team member', 'Username', *STATUSES.values(), 'Saved entries', 'Present days']
    for sheet, headers in ((detail, detail_headers), (summary, summary_headers)):
        sheet.append(['ARCHET SOLUTIONS | Attendance'])
        sheet.append(['Month', data['month'], 'Scope', 'Selected team member' if filtered else 'Everyone'])
        sheet.append(['Saved entries only. Unmarked dates are excluded. Present/Late = 1 day; Half Day = 0.5 day.'])
        sheet.append(headers)
        sheet.freeze_panes = 'C5'
        sheet.sheet_view.showGridLines = False
        sheet.row_dimensions[1].height = 28
        sheet.row_dimensions[4].height = 26
    people = {}
    for row in data['rows']:
        detail.append([date.fromisoformat(row['attendance_date']), row['display_name'], row['username'],
                       STATUSES[row['status']], row['updated_by_name'],
                       datetime.fromisoformat(row['updated_at']).astimezone(CENTRAL).replace(tzinfo=None), row['revision']])
        detail.cell(detail.max_row, 1).number_format = 'mmm d, yyyy'
        detail.cell(detail.max_row, 6).number_format = 'mmm d, yyyy h:mm AM/PM'
        person = people.setdefault(row['user_id'], dict(name=row['display_name'], username=row['username'],
                                                       counts=dict.fromkeys(STATUSES, 0)))
        person['counts'][row['status']] += 1
    for person in sorted(people.values(), key=lambda item: (item['name'].casefold(), item['username'].casefold())):
        counts = person['counts']
        summary.append([person['name'], person['username'], *counts.values(), sum(counts.values()),
                        counts['present'] + counts['late'] + counts['half_day'] * 0.5])
    summary.auto_filter.ref = f'A4:I{summary.max_row}'
    summary.append(['TOTAL', '', *data['counts'].values(), len(data['rows']), data['present_days']])
    detail.auto_filter.ref = f'A4:G{detail.max_row}'
    for sheet, widths in ((detail, [18, 28, 24, 18, 28, 29, 12]), (summary, [28, 24, 14, 14, 16, 14, 14, 18, 18])):
        for row in sheet:
            for cell in row:
                # User-controlled names must remain text, never Excel formulas.
                if isinstance(cell.value, str):
                    cell.data_type = 's'
                cell.font = Font(name='Calibri', size=11, color='143C52')
                cell.alignment = Alignment(vertical='center')
                if cell.row == 4 or (sheet == summary and cell.row == sheet.max_row):
                    cell.fill = PatternFill('solid', fgColor='087F8C')
                    cell.font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
                elif cell.row > 4 and cell.row % 2:
                    cell.fill = PatternFill('solid', fgColor='EAF6FC')
        sheet['A1'].font = Font(name='Calibri', size=16, bold=True, color='087F8C')
        sheet['A3'].font = Font(name='Calibri', size=10, italic=True, color='617585')
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[sheet.cell(4, col).column_letter].width = width
    result = BytesIO()
    book.save(result)
    result.seek(0)
    return result


def save_attendance(user, payload):
    uid = target_user(user, payload.get('user_id'))
    day = attendance_date(payload.get('date'))
    status, revision = payload.get('status'), payload.get('revision')
    if not isinstance(status, str) or status not in STATUSES:
        raise PortalError('Choose Present, Absent, Weekly Off, Half Day, or Late.')
    if type(revision) is not int or revision < 0 or revision >= 2147483647:
        raise PortalError('Reload the attendance entry before saving.')
    with connect() as conn:
        with conn.transaction():
            # Serialize first inserts too, so stale forms cannot overwrite another editor.
            conn.execute('select pg_advisory_xact_lock(hashtextextended(%s,0))', (f'attendance:{uid}:{day}',))
            person = conn.execute('select id,active from public.portal_users where id=%s for share', (uid,)).fetchone()
            if not person:
                raise PortalError('Team member not found.', 404)
            if not person['active']:
                raise PortalError('Team member is inactive. Choose an active team member.')
            prior = conn.execute('select status,revision from public.attendance_records where user_id=%s and attendance_date=%s', (uid, day)).fetchone()
            if (prior['revision'] if prior else 0) != revision:
                raise PortalError('Attendance changed since you opened it. Reload the entry and try again.', 409)
            if prior and prior['status'] == status:
                return dict(status='saved', revision=revision)
            conn.execute('''insert into public.attendance_records(user_id,attendance_date,status,revision,updated_by)
                values(%s,%s,%s,%s,%s) on conflict(user_id,attendance_date) do update set
                status=excluded.status,revision=excluded.revision,updated_by=excluded.updated_by,updated_at=now()''',
                (uid, day, status, revision + 1, user['id']))
            conn.execute('''insert into public.attendance_history(user_id,attendance_date,before_status,after_status,revision,changed_by)
                values(%s,%s,%s,%s,%s,%s)''', (uid, day, prior['status'] if prior else None, status, revision + 1, user['id']))
    return dict(status='saved', revision=revision + 1)


def register_attendance(app):
    @app.get('/api/internal/attendance/team')
    @require_user()
    def attendance_team():
        with connect() as conn:
            people = conn.execute('''select id,display_name,username,active from public.portal_users
                where active=true order by lower(display_name),id''').fetchall()
        return jsonify(people=[{**p, 'id': str(p['id'])} for p in people], today=today().isoformat(),
                       can_manage_all=True, can_export=g.portal_user['role'] == 'admin')

    @app.get('/api/internal/attendance/entry')
    @require_user()
    def attendance_entry():
        uid = target_user(g.portal_user, request.args.get('user_id'))
        day = attendance_date(request.args.get('date'))
        with connect() as conn:
            row = conn.execute('''select a.user_id,a.attendance_date,a.status,a.revision,a.updated_at
                from public.attendance_records a join public.portal_users u on u.id=a.user_id
                where u.active=true and a.user_id=%s and a.attendance_date=%s''', (uid, day)).fetchone()
        return jsonify(entry=record_view(row) if row else None)

    @app.get('/api/internal/attendance/report')
    @require_user()
    def attendance_report():
        return jsonify(read_report(g.portal_user, request.args.get('month', today().strftime('%Y-%m')), request.args.get('user_id')))

    @app.get('/api/internal/attendance/export')
    @require_user(admin=True)
    def attendance_export():
        month = request.args.get('month', today().strftime('%Y-%m'))
        requested = request.args.get('user_id')
        data = read_report(g.portal_user, month, requested)
        return send_file(workbook_bytes(data, filtered=bool(requested)), as_attachment=True,
                         download_name=f'archet-attendance-{month}.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.post('/api/internal/attendance')
    @require_user()
    def attendance_save():
        return jsonify(save_attendance(g.portal_user, body()))
