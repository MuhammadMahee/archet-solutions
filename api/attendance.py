"""Team attendance: members view their records; only admins can make changes."""
from calendar import monthrange
from datetime import date
import re

from flask import g, jsonify, request
from api.portal import PortalError, body, require_user, valid_id
from api.sales import connect, today

STATUSES = {'present': 'Present', 'absent': 'Absent', 'weekly_off': 'Weekly Off', 'half_day': 'Half Day'}


def target_user(user, requested=None):
    if requested is not None and not isinstance(requested, str):
        raise PortalError('Choose a valid team member.')
    uid = valid_id(requested if requested else str(user['id']))
    if user['role'] != 'admin' and uid != str(user['id']):
        raise PortalError('You can only access your own attendance.', 403)
    return uid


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
    uid = target_user(user, requested) if requested or user['role'] != 'admin' else None
    with connect() as conn:
        rows = conn.execute('''select a.user_id,u.display_name,u.username,a.attendance_date,
            a.status,a.revision,a.updated_at,editor.display_name as updated_by_name
            from public.attendance_records a join public.portal_users u on u.id=a.user_id
            join public.portal_users editor on editor.id=a.updated_by
            where a.attendance_date between %s and %s and (%s::uuid is null or a.user_id=%s::uuid)
            order by a.attendance_date desc,lower(u.display_name),u.id''', (start, end, uid, uid)).fetchall()
    counts = {status: 0 for status in STATUSES}
    for row in rows:
        counts[row['status']] += 1
    return dict(rows=[record_view(row) for row in rows], counts=counts, month=month,
                present_days=counts['present'] + counts['half_day'] * 0.5)


def save_attendance(user, payload):
    if user['role'] != 'admin':
        raise PortalError('Only administrators can fill or edit attendance.', 403)
    uid = target_user(user, payload.get('user_id'))
    day = attendance_date(payload.get('date'))
    status, revision = payload.get('status'), payload.get('revision')
    if not isinstance(status, str) or status not in STATUSES:
        raise PortalError('Choose Present, Absent, Weekly Off, or Half Day.')
    if type(revision) is not int or revision < 0 or revision >= 2147483647:
        raise PortalError('Reload the attendance entry before saving.')
    with connect() as conn:
        with conn.transaction():
            # Serialize first inserts too, so stale forms cannot overwrite another editor.
            conn.execute('select pg_advisory_xact_lock(hashtextextended(%s,0))', (f'attendance:{uid}:{day}',))
            person = conn.execute('select id,active from public.portal_users where id=%s', (uid,)).fetchone()
            if not person:
                raise PortalError('Team member not found.', 404)
            if not person['active'] and user['role'] != 'admin':
                raise PortalError('This account is inactive.', 403)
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
        user = g.portal_user
        with connect() as conn:
            people = conn.execute('''select id,display_name,username,active from public.portal_users
                where (%s or id=%s) order by active desc,lower(display_name),id''',
                (user['role'] == 'admin', user['id'])).fetchall()
        return jsonify(people=[{**p, 'id': str(p['id'])} for p in people], today=today().isoformat(),
                       can_manage_all=user['role'] == 'admin')

    @app.get('/api/internal/attendance/entry')
    @require_user()
    def attendance_entry():
        uid = target_user(g.portal_user, request.args.get('user_id'))
        day = attendance_date(request.args.get('date'))
        with connect() as conn:
            row = conn.execute('''select user_id,attendance_date,status,revision,updated_at
                from public.attendance_records where user_id=%s and attendance_date=%s''', (uid, day)).fetchone()
        return jsonify(entry=record_view(row) if row else None)

    @app.get('/api/internal/attendance/report')
    @require_user()
    def attendance_report():
        return jsonify(read_report(g.portal_user, request.args.get('month', today().strftime('%Y-%m')), request.args.get('user_id')))

    @app.post('/api/internal/attendance')
    @require_user(admin=True)
    def attendance_save():
        return jsonify(save_attendance(g.portal_user, body()))
