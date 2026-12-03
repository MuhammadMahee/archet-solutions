"""Private case messages, recipient inboxes, and administrator reviews."""
import base64
import binascii
from datetime import date, datetime
from io import BytesIO
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import PureWindowsPath
import re
from uuid import UUID

from flask import g, jsonify, request, send_file
from PIL import Image, ImageOps, UnidentifiedImageError
from xlsxwriter import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from psycopg.types.json import Jsonb

from api.portal import PortalError, body, require_user, text_field, valid_id
from api.sales import connect, today
from api.calling_tree import active_roster
from api.store_names import store_labels
from api.dealer_policy import RETIRED_DEALERS

RETIRED_CASE_DEALERS = sorted({name.casefold() for name in RETIRED_DEALERS})

CASE_TYPES = ('Payment Fraud', 'Fraud Transaction (Non Up)', 'Rejections',
              'Suspicious Activity', 'Theft', 'Refund (All customer)',
              'Missed Opportunity', 'Over Accessory added in invoice', 'Custom')
MAX_IMAGE_BYTES = 2 * 1024 * 1024
PAGE_SIZE = 50


def serial(row):
    return {k: v.isoformat() if isinstance(v, (date, datetime)) else str(v) if isinstance(v, UUID) else v
            for k, v in store_labels(row).items()}


def page_offset():
    try:
        value = int(request.args.get('offset', '0'))
    except ValueError:
        raise PortalError('Invalid page.') from None
    if value < 0 or value > 1000000:
        raise PortalError('Invalid page.')
    return value


def report_dates():
    try:
        start = date.fromisoformat(request.args.get('start', ''))
        end = date.fromisoformat(request.args.get('end', ''))
    except ValueError:
        raise PortalError('Select a start and end date.') from None
    if start > end:
        raise PortalError('The end date must be on or after the start date.')
    return start, end


def rejection_commission(days):
    return (days // 3) * (1100 if days >= 9 else 1000)


def case_commissions(rows):
    """Split each approved employee-day equally between its original submitters."""
    people, days, counts, rejection_days = {}, defaultdict(set), Counter(), defaultdict(set)
    for row in rows:
        uid = str(row['filled_by_id'])
        people[uid] = dict(user_id=uid, user_name=row['filled_by'], rejection_commission=Fraction(0), theft_commission=Fraction(0))
        employee = row['employee_ntid'].strip().upper()
        kind = row['case_type'].strip().lower()
        if row['status'] != 'approved' or kind not in ('rejections', 'theft'):
            continue
        key = (employee, row['date'], kind)
        days[key].add(uid)
        counts[(*key, uid)] += 1
        if kind == 'rejections':
            rejection_days[employee].add(row['date'])
    amounts = {}
    for row in rows:
        uid = str(row['filled_by_id'])
        employee = row['employee_ntid'].strip().upper()
        kind = row['case_type'].strip().lower()
        key = (employee, row['date'], kind)
        rejection, theft = Fraction(0), Fraction(0)
        if row['status'] == 'approved' and kind in ('rejections', 'theft'):
            if kind == 'rejections':
                approved_dates = sorted(rejection_days[employee])
                day_cents, day_remainder = divmod(rejection_commission(len(approved_dates)) * 100, len(approved_dates))
                day_cents += approved_dates.index(row['date']) < day_remainder
            else:
                day_cents = 250000
            submitters = sorted(days[key])
            cents, remainder = divmod(day_cents, len(submitters))
            # Allocate any remaining cents consistently, so shares add up to one commission.
            cents += submitters.index(uid) < remainder
            amount = Fraction(cents, 100 * counts[(*key, uid)])
            if kind == 'rejections':
                rejection = amount
            else:
                theft = amount
        amounts[str(row['id'])] = (rejection, theft)
        people[uid]['rejection_commission'] += rejection
        people[uid]['theft_commission'] += theft
    for person in people.values():
        for key in ('rejection_commission', 'theft_commission'):
            person[key] = float(round(person[key], 2))
        person['total_commission'] = round(person['rejection_commission'] + person['theft_commission'], 2)
    return sorted(people.values(), key=lambda person: (person['user_name'].casefold(), person['user_id'])), amounts


def report_workbook(data, portal_url):
    output = BytesIO()
    # Only formulas and links written explicitly below are executable. Case text is literal.
    book = Workbook(output, {'in_memory': True, 'strings_to_formulas': False, 'strings_to_urls': False})
    header = book.add_format({'bold': True, 'font_color': '#FFFFFF', 'bg_color': '#102439', 'text_wrap': True})
    text = book.add_format({'valign': 'top', 'text_wrap': True})
    date_format = book.add_format({'num_format': 'mmm d, yyyy', 'valign': 'top'})
    green = book.add_format({'bg_color': '#DFF5E9', 'font_color': '#146344'})

    def sheet(name, headers, widths, note):
        result = book.add_worksheet(name)
        result.write_row(0, 0, ['Case Report', data['start'] + ' through ' + data['end']])
        if note:
            result.write_string(1, 0, note)
        result.write_row(2, 0, headers, header)
        result.freeze_panes(3, 0)
        result.set_row(2, 30)
        for col, width in enumerate(widths):
            result.set_column(col, col, width, text)
        return result

    summary = sheet('Summary',
        ['Date', 'Sender', 'Employee NTID', 'Employee Name', 'Case Type', 'Unique ID', 'Approved', 'Portal link', 'Portal status', 'Rejection day share', 'Theft day share', 'Filled by', 'Filled by ID', 'Submitter day share', 'Rejection commission share', 'Theft commission share', 'Distinct submitters', 'Submitter order', 'Approved rejection days', 'Rejection day order', 'Rejection day cents'],
        [15, 28, 24, 32, 40, 40, 14, 22, 18, 20, 20, 28, 40, 20, 20, 20, 20, 20, 20, 20, 20],
        'Check Approved to update Violation details. Workbook changes do not update the portal. Older Excel: use TRUE/FALSE.')
    details = sheet('Violation details',
        ['Unique ID', 'Approved', 'Date', 'Sender', 'Employee NTID', 'Employee Name', 'Case Type',
         'Subject', 'Scenario', 'Dealer', 'Store ID', 'Store Name', 'To', 'CC', 'Submitted at', 'Portal status', 'Portal link', 'Filled by'],
        [40, 18, 15, 28, 24, 32, 40, 40, 80, 22, 20, 28, 35, 35, 28, 18, 22, 28],
        'Approval follows the matching Unique ID on Summary. Open the portal link for pictures and review/edit history.')
    commissions = sheet('Employee Commission',
        ['User (Filled By)', 'Rejection Commission', 'Theft Commission', 'Total Commission', 'User ID'],
        [32, 26, 26, 26, 40], '')
    commissions.set_column(4, 4, None, None, {'hidden': True})
    employees = sheet('Employee summary',
        ['Username', 'Name', 'Rejections (approved days)', 'Theft (approved days)', 'Theft Commission (Rs)',
         'Rejection Commission (Rs)', 'Total Commission (Rs)', 'Filled by'],
        [24, 32, 24, 24, 24, 28, 28, 36], '')
    employees.set_row(2, 44)
    summary.set_column(9, 10, None, None, {'hidden': True})
    summary.set_column(12, 20, None, None, {'hidden': True})

    def write_row(target, row_number, values):
        target.write_row(row_number, 0, [ILLEGAL_CHARACTERS_RE.sub('', value) if isinstance(value, str) else value
                                       for value in values])

    last = len(data['rows']) + 3
    commission_rows, commission_amounts = case_commissions(data['rows'])
    submitter_counts = Counter((row['employee_ntid'].strip().upper(), row['date'], row['case_type'].strip().lower(), str(row['filled_by_id']))
                              for row in data['rows'] if row['status'] == 'approved')
    day_submitters = defaultdict(set)
    for employee, day, kind, uid in submitter_counts:
        day_submitters[(employee, day, kind)].add(uid)
    day_counts = {}
    rejection_dates = defaultdict(set)
    for row in data['rows']:
        if row['status'] == 'approved':
            key = (row['employee_ntid'].strip().upper(), row['date'], row['case_type'].strip().lower())
            day_counts[key] = day_counts.get(key, 0) + 1
            if key[2] == 'rejections':
                rejection_dates[key[0]].add(key[1])
    for number, row in enumerate(data['rows'], 3):
        approved = row['status'] == 'approved'
        portal_status = {'approved': 'Approved', 'pending': 'Pending', 'not_approved': 'Not Approved'}[row['status']]
        url = portal_url + '?case=' + row['id'] + '#cases'
        username = row['employee_ntid'].strip().upper()
        kind = row['case_type'].strip().lower()
        case_type = kind.title() if kind in ('rejections', 'theft') else row['case_type']
        write_row(summary, number, [None, row['user'], username, row['employee_name'],
                                   case_type, row['id'], None, None, portal_status])
        summary.write_datetime(number, 0, date.fromisoformat(row['date']), date_format)
        summary.insert_checkbox(number, 6, approved)
        summary.write_url(number, 7, url, string='View case in portal')
        summary.write_string(number, 11, ILLEGAL_CHARACTERS_RE.sub('', row['filled_by']))
        summary.write_string(number, 12, str(row['filled_by_id']))
        write_row(details, number, [row['id'], None, None, row['user'], row['employee_ntid'],
            row['employee_name'], row['case_type'], row['subject'], row['body'], row['dealer'],
            row['store_id'], row['store_name'], row['to_recipients'], row['cc_recipients'],
            row['submitted_at'], portal_status])
        details.write_datetime(number, 2, date.fromisoformat(row['date']), date_format)
        # Match by ID, so sorting either worksheet cannot approve a different case.
        excel_row = number + 1
        criteria = f'"="&SUBSTITUTE(SUBSTITUTE(SUBSTITUTE(C{excel_row},"~","~~"),"*","~*"),"?","~?")'
        for col, case_kind in ((9, 'Rejections'), (10, 'Theft')):
            share = (1 / day_counts[(username, row['date'], kind)] if approved and kind == case_kind.lower() else 0)
            formula = (f'=IF(AND(E{excel_row}="{case_kind}",G{excel_row}),1/COUNTIFS('
                       f'$C$4:$C${last},{criteria},$A$4:$A${last},A{excel_row},'
                       f'$E$4:$E${last},E{excel_row},$G$4:$G${last},TRUE),0)')
            summary.write_formula(number, col, formula, None, share)
        submitter_share = (1 / submitter_counts[(username, row['date'], kind, str(row['filled_by_id']))]
                           if approved and kind in ('rejections', 'theft') else 0)
        daily_criteria = (f'$C$4:$C${last},{criteria},$A$4:$A${last},A{excel_row},'
                          f'$E$4:$E${last},E{excel_row}')
        summary.write_formula(number, 13,
            f'=IF(AND(G{excel_row},OR(E{excel_row}="Rejections",E{excel_row}="Theft")),'
            f'1/COUNTIFS({daily_criteria},$M$4:$M${last},M{excel_row},$G$4:$G${last},TRUE),0)', None, submitter_share)
        submitters = sorted(day_submitters[(username, row['date'], kind)]) if submitter_share else []
        summary.write_formula(number, 16,
            f'=IF(N{excel_row}>0,ROUND(SUMIFS($N$4:$N${last},{daily_criteria}),0),0)', None, len(submitters))
        summary.write_formula(number, 17,
            f'=IF(N{excel_row}>0,ROUND(SUMIFS($N$4:$N${last},{daily_criteria},$M$4:$M${last},"<"&M{excel_row}),0),0)',
            None, submitters.index(str(row['filled_by_id'])) if submitters else 0)
        approved_dates = sorted(rejection_dates[username])
        rejection_count = len(approved_dates)
        day_order = sum(day < row['date'] for day in approved_dates)
        day_cents = 0
        if approved and kind == 'rejections':
            day_cents, remainder = divmod(rejection_commission(rejection_count) * 100, rejection_count)
            day_cents += day_order < remainder
        summary.write_formula(number, 18,
            f'=ROUND(SUMIF($C$4:$C${last},{criteria},$J$4:$J${last}),0)', None, rejection_count)
        summary.write_formula(number, 19,
            f'=ROUND(SUMIFS($J$4:$J${last},$C$4:$C${last},{criteria},$A$4:$A${last},"<"&A{excel_row}),0)',
            None, day_order)
        pool_cents = f'INT(S{excel_row}/3)*IF(S{excel_row}>=9,1100,1000)*100'
        summary.write_formula(number, 20,
            f'=IF(AND(G{excel_row},E{excel_row}="Rejections"),QUOTIENT({pool_cents},S{excel_row})+'
            f'IF(T{excel_row}<MOD({pool_cents},S{excel_row}),1,0),0)', None, day_cents)
        for col, case_kind, amount in ((14, 'Rejections', commission_amounts[row['id']][0]),
                                      (15, 'Theft', commission_amounts[row['id']][1])):
            cents = f'U{excel_row}' if case_kind == 'Rejections' else '250000'
            summary.write_formula(number, col,
                f'=IF(AND(G{excel_row},E{excel_row}="{case_kind}"),'
                f'N{excel_row}*(QUOTIENT({cents},Q{excel_row})+'
                f'IF(R{excel_row}<MOD({cents},Q{excel_row}),1,0))/100,0)', None, float(amount))
        formula = (f'=IFERROR(IF(INDEX(Summary!$G$4:$G${last},MATCH(A{excel_row},Summary!$F$4:$F${last},0)),'
                   f'"Approved",IF(P{excel_row}="Not Approved","Not Approved","Pending")),"ID not found")')
        details.write_formula(number, 1, formula, None, portal_status)
        details.write_url(number, 16, url, string='View case in portal')
        details.write_string(number, 17, ILLEGAL_CHARACTERS_RE.sub('', row['filled_by']))
        details.set_row(number, 75)
    if data['rows']:
        summary.conditional_format(3, 0, last - 1, 11, {'type': 'formula', 'criteria': '=$G4=TRUE', 'format': green})
        details.conditional_format(3, 0, last - 1, 17, {'type': 'formula', 'criteria': '=$B4="Approved"', 'format': green})
    money = book.add_format({'num_format': '"Rs "#,##0.00'})
    for number, row in enumerate(commission_rows, 3):
        write_row(commissions, number, [row['user_name'], None, None, None, row['user_id']])
        for col, source, key in ((1, 'O', 'rejection_commission'), (2, 'P', 'theft_commission')):
            commissions.write_formula(number, col,
                f'=ROUND(SUMIF(Summary!$M$4:$M${last},E{number + 1},Summary!${source}$4:${source}${last}),2)',
                money, row[key])
        commissions.write_formula(number, 3, f'=ROUND(B{number + 1}+C{number + 1},2)', money, row['total_commission'])
    for number, row in enumerate(data['employee_summary'], 3):
        write_row(employees, number, [row['username'], row['name']])
        employees.write_string(number, 7, ILLEGAL_CHARACTERS_RE.sub('', row['filled_by']))
        for col, source, key in ((2, 'J', 'rejections'), (3, 'K', 'theft')):
            employees.write_formula(number, col,
                f'=ROUND(SUMPRODUCT(--(Summary!$C$4:$C${last}=A{number + 1}),Summary!${source}$4:${source}${last}),0)',
                None, row[key])
        employees.write_formula(number, 4, f'=D{number + 1}*2500', money, row['theft'] * 2500)
        excel_row = number + 1
        rejection = rejection_commission(row['rejections'])
        employees.write_formula(number, 5,
            f'=INT(C{excel_row}/3)*IF(C{excel_row}>=9,1100,1000)', money, rejection)
        employees.write_formula(number, 6, f'=E{excel_row}+F{excel_row}', money, rejection + row['theft'] * 2500)
    for target, count, columns in ((summary, len(data['rows']), 21), (details, len(data['rows']), 18),
                                   (commissions, len(commission_rows), 5), (employees, len(data['employee_summary']), 8)):
        target.autofilter(2, 0, count + 2, columns - 1)
    book.close()
    output.seek(0)
    return output


def validate_images(items):
    if not isinstance(items, list) or len(items) > 5:
        raise PortalError('Attach up to 5 pictures, totaling 2 MB.')
    result, total = [], 0
    for item in items:
        if not isinstance(item, dict):
            raise PortalError('Invalid picture.')
        filename = text_field(item, 'filename', 180)
        encoded = item.get('content')
        if not isinstance(encoded, str) or len(encoded) > 2800000:
            raise PortalError('Pictures must total 2 MB or less.')
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise PortalError('A picture upload is incomplete.') from None
        total += len(data)
        if not data or total > MAX_IMAGE_BYTES:
            raise PortalError('Pictures must total 2 MB or less.')
        try:
            with Image.open(BytesIO(data)) as check:
                fmt = check.format
                if fmt not in ('JPEG', 'PNG', 'WEBP') or check.width * check.height > 16000000:
                    raise PortalError('Use JPG, PNG, or WebP pictures up to 16 megapixels.')
                check.verify()
            # Re-encoding removes embedded metadata and non-image payloads.
            with Image.open(BytesIO(data)) as original:
                original.load()
                picture = ImageOps.exif_transpose(original).convert('RGB' if fmt == 'JPEG' else 'RGBA')
                picture.info.clear()
                output = BytesIO()
                picture.save(output, format=fmt)
                safe = output.getvalue()
        except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
            raise PortalError('One attachment is not a valid picture.') from None
        extension = {'JPEG': '.jpg', 'PNG': '.png', 'WEBP': '.webp'}[fmt]
        filename = (re.sub(r'[\x00-\x1f\x7f]', '', PureWindowsPath(filename).stem)[:160] or 'picture') + extension
        result.append({'filename': filename, 'content_type': 'image/' + ('jpeg' if fmt == 'JPEG' else fmt.lower()), 'data': safe})
    if sum(len(i['data']) for i in result) > MAX_IMAGE_BYTES:
        raise PortalError('Pictures must total 2 MB or less after processing.')
    return result


def validate_draft(payload):
    kind = text_field(payload, 'case_type', 150)
    if kind not in CASE_TYPES:
        raise PortalError('Choose a valid case type.')
    if kind == 'Custom':
        kind = text_field(payload, 'custom_type', 150)
    try:
        day = date.fromisoformat(text_field(payload, 'violation_date', 10))
    except ValueError:
        raise PortalError('Choose a valid violation date.') from None
    if day > today():
        raise PortalError('The violation date cannot be in the future.')
    recipients, seen = [], set()
    for category in ('to', 'cc'):
        values = payload.get(category, [])
        if not isinstance(values, list) or len(values) > 30 or (category == 'to' and not values):
            raise PortalError('Select at least one To recipient and up to 30 total recipients.')
        for value in values:
            if not isinstance(value, str):
                raise PortalError('Choose valid recipients.')
            uid = valid_id(value)
            if uid in seen:
                raise PortalError('Select each recipient only once across To and CC.')
            seen.add(uid)
            recipients.append((uid, category))
    if len(recipients) > 30:
        raise PortalError('Select up to 30 total recipients.')
    return {
        'request_id': valid_id(text_field(payload, 'request_id', 36)),
        'violation_date': day, 'case_type': kind,
        'employee_ntid': text_field(payload, 'employee_ntid', 80).upper(),
        'employee_name': text_field(payload, 'employee_name', 150),
        'subject': text_field(payload, 'subject', 200),
        'body': text_field(payload, 'body', 20000),
        'recipients': recipients, 'attachments': validate_images(payload.get('attachments', [])),
    }


def current_sender(row):
    return str(row.get('sender_id') or row['submitted_by'])


def case_location(conn, payload, previous=None):
    dealer = text_field(payload, 'dealer', 160, required=previous is None)
    sid = text_field(payload, 'store_id', 160, required=previous is None)
    if previous is not None:
        dealer = dealer if 'dealer' in payload else previous['dealer']
        sid = sid if 'store_id' in payload else previous['store_id']
        if (dealer, sid) == (previous['dealer'], previous['store_id']):
            return {key: previous[key] for key in ('dealer', 'store_id', 'store_name')}
    store = next((s for s in active_roster(conn) if (s['dealer'], s['store_id']) == (dealer, sid)), None)
    if not store:
        raise PortalError('Choose a store belonging to the selected dealer in Calling Tree.')
    return {'dealer': dealer, 'store_id': sid, 'store_name': store['store']}


def can_edit(row):
    return g.portal_user['role']=='admin' or current_sender(row)==str(g.portal_user['id'])


def visible_case(conn, case_id, lock=False):
    uid = g.portal_user['id']
    row = conn.execute('''select c.*,coalesce(nullif(trim(u.display_name),''),u.username) as filled_by
        from public.violation_cases c join public.portal_users u on u.id=c.submitted_by
        where c.id=%s and c.deleted_at is null and lower(trim(c.dealer)) <> all(%s)
        and (%s or coalesce(c.sender_id,c.submitted_by)=%s or exists(select 1 from public.case_recipients r
        where r.case_id=c.id and r.user_id=%s))''' + (' for update of c' if lock else ''),
        (valid_id(case_id), RETIRED_CASE_DEALERS, g.portal_user['role'] == 'admin', uid, uid)).fetchone()
    if not row:
        raise PortalError('Case not found.', 404)
    return row


def report_data(start, end, offset=0, *, export=False):
    with connect() as conn, conn.transaction():
        conn.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        ranking = conn.execute('''select coalesce(c.sender_id,c.submitted_by) as user_id,u.username,
            coalesce(nullif(u.display_name,''),u.username) as user_name,count(*) as submitted,
            count(*) filter(where c.status='approved') as approved,
            count(*) filter(where c.status='not_approved') as not_approved,
            count(*) filter(where c.status='pending') as pending
            from public.violation_cases c join public.portal_users u on u.id=coalesce(c.sender_id,c.submitted_by)
            where c.deleted_at is null and lower(trim(c.dealer)) <> all(%s) and c.violation_date between %s and %s group by coalesce(c.sender_id,c.submitted_by),u.username,u.display_name
            order by submitted desc,user_name,user_id''', (RETIRED_CASE_DEALERS,start,end)).fetchall()
        employee_summary = conn.execute('''select upper(trim(c.employee_ntid)) as username,
            (array_agg(trim(c.employee_name) order by c.violation_date desc,c.submitted_at desc,c.id desc))[1] as name,
            string_agg(distinct coalesce(nullif(trim(u.display_name),''),u.username), ', '
                order by coalesce(nullif(trim(u.display_name),''),u.username)) as filled_by,
            count(distinct c.violation_date) filter(where c.status='approved' and lower(trim(c.case_type))='rejections') as rejections,
            count(distinct c.violation_date) filter(where c.status='approved' and lower(trim(c.case_type))='theft') as theft
            from public.violation_cases c join public.portal_users u on u.id=c.submitted_by
            where c.deleted_at is null and lower(trim(c.dealer)) <> all(%s) and c.violation_date between %s and %s
            and lower(trim(c.case_type)) in ('rejections','theft')
            group by upper(trim(c.employee_ntid)) order by rejections desc,name,username''', (RETIRED_CASE_DEALERS,start,end)).fetchall()
        # Full scenario text and recipients are needed only for the workbook.
        extra = ''' ,c.subject,c.body,c.dealer,c.store_id,c.store_name,c.submitted_at,
            coalesce((select string_agg(r.recipient_name, ', ' order by r.recipient_name,r.user_id)
                from public.case_recipients r where r.case_id=c.id and r.kind='to'),'') as to_recipients,
            coalesce((select string_agg(r.recipient_name, ', ' order by r.recipient_name,r.user_id)
                from public.case_recipients r where r.case_id=c.id and r.kind='cc'),'') as cc_recipients''' if export else ''
        rows = conn.execute(f'''select c.id,c.violation_date as date,c.sender_name as "user",
            c.employee_ntid,c.employee_name,c.case_type,c.status,c.submitted_by as filled_by_id,
            coalesce(nullif(trim(u.display_name),''),u.username) as filled_by {extra}
            from public.violation_cases c join public.portal_users u on u.id=c.submitted_by
            where c.deleted_at is null and lower(trim(c.dealer)) <> all(%s) and c.violation_date between %s and %s
            order by c.violation_date desc,c.submitted_at desc,c.id desc limit %s offset %s''',
            (RETIRED_CASE_DEALERS,start,end,None if export else PAGE_SIZE+1,0 if export else offset)).fetchall()
        commission_cases = rows if export else conn.execute('''select c.id,c.violation_date as date,
            c.employee_ntid,c.case_type,c.status,c.submitted_by as filled_by_id,
            coalesce(nullif(trim(u.display_name),''),u.username) as filled_by
            from public.violation_cases c join public.portal_users u on u.id=c.submitted_by
            where c.deleted_at is null and lower(trim(c.dealer)) <> all(%s) and c.violation_date between %s and %s''', (RETIRED_CASE_DEALERS,start,end)).fetchall()
    employee_commission, _ = case_commissions(commission_cases)
    for row in employee_summary:
        row['rejection_commission'] = rejection_commission(row['rejections'])
        row['theft_commission'] = row['theft'] * 2500
        row['total_commission'] = row['rejection_commission'] + row['theft_commission']
    return dict(rows=[serial(r) for r in (rows if export else rows[:PAGE_SIZE])],
                ranking=[serial(r) for r in ranking], employee_summary=[serial(r) for r in employee_summary],
                employee_commission=employee_commission,
                total=sum(r['submitted'] for r in ranking),
                has_more=not export and len(rows)>PAGE_SIZE, start=start.isoformat(), end=end.isoformat())


def register_cases(app):
    @app.get('/api/internal/cases/recipients')
    @require_user()
    def recipients():
        with connect() as conn:
            rows = conn.execute('''select id,username,display_name from public.portal_users
                where active=true order by display_name,username''').fetchall()
            locations = [{'dealer': s['dealer'], 'store_id': s['store_id'], 'store_name': s['store'],
                          'market': s['market']} for s in active_roster(conn)]
        return jsonify(users=[serial(r) for r in rows], case_types=CASE_TYPES, stores=locations)

    @app.post('/api/internal/cases')
    @require_user()
    def send_case():
        payload = body()
        draft = validate_draft(payload)
        uid = g.portal_user['id']
        with connect() as conn, conn.transaction():
            draft.update(case_location(conn, payload))
            # One transaction delivers the case, pictures, and all To/CC notifications.
            recipient_users = conn.execute('''select id,display_name,username from public.portal_users
                where active=true and id=any(%s::uuid[]) for share''',
                ([r[0] for r in draft['recipients']],)).fetchall()
            names = {str(r['id']): r['display_name'] or r['username'] for r in recipient_users}
            if len(names) != len(draft['recipients']):
                raise PortalError('A selected recipient is unavailable. Refresh the recipient list.')
            fields = ('request_id', 'violation_date', 'employee_ntid', 'employee_name', 'case_type', 'subject', 'body', 'dealer', 'store_id', 'store_name')
            row = conn.execute(f'''insert into public.violation_cases(submitted_by,sender_name,{','.join(fields)})
                values({','.join(['%s'] * (len(fields)+2))}) on conflict(submitted_by,request_id) do nothing returning id''',
                (uid, g.portal_user['display_name'] or g.portal_user['username'], *(draft[k] for k in fields))).fetchone()
            if not row:
                existing = conn.execute('select id,deleted_at from public.violation_cases where submitted_by=%s and request_id=%s',
                                        (uid, draft['request_id'])).fetchone()
                if existing['deleted_at'] is not None:
                    raise PortalError('This draft was already sent and deleted. Start a new case.',409)
                return jsonify(id=str(existing['id']), message='Case already sent.'), 200
            cid = row['id']
            with conn.cursor() as cur:
                cur.executemany('''insert into public.case_recipients(case_id,user_id,kind,recipient_name)
                    values(%s,%s,%s,%s)''', [(cid, recipient, kind, names[recipient]) for recipient, kind in draft['recipients']])
                if draft['attachments']:
                    cur.executemany('''insert into public.case_attachments(case_id,filename,content_type,data)
                        values(%s,%s,%s,%s)''', [(cid, a['filename'], a['content_type'], a['data']) for a in draft['attachments']])
        return jsonify(id=str(cid), message='Case sent. To and CC recipients have been notified in Inbox.'), 201

    @app.get('/api/internal/cases')
    @require_user()
    def list_cases():
        folder = request.args.get('folder', 'sent')
        if folder not in ('sent', 'inbox', 'all'):
            raise PortalError('Invalid case folder.')
        if folder == 'all' and g.portal_user['role'] != 'admin':
            raise PortalError('Administrator access is required.', 403)
        uid, offset = g.portal_user['id'], page_offset()
        where, args = ['c.deleted_at is null', 'lower(trim(c.dealer)) <> all(%s)'], [uid, RETIRED_CASE_DEALERS]
        if folder == 'inbox':
            where.append('r.user_id is not null')
        elif folder == 'sent':
            where.append('coalesce(c.sender_id,c.submitted_by)=%s'); args.append(uid)
        status = request.args.get('status', '')
        if status:
            if status not in ('pending', 'approved', 'not_approved'):
                raise PortalError('Invalid case status.')
            where.append('c.status=%s'); args.append(status)
        clause = ' and '.join(where) or 'true'
        with connect() as conn:
            rows = conn.execute(f'''select c.id,c.dealer,c.store_id,c.store_name,coalesce(c.sender_id,c.submitted_by) as sender_id,c.sender_name,c.subject,c.violation_date,c.employee_ntid,
                c.employee_name,c.case_type,c.status,c.submitted_at,c.revision,
                (r.user_id is not null and r.read_at is null) as unread,
                (select count(*) from public.case_attachments a where a.case_id=c.id) as attachment_count
                from public.violation_cases c left join public.case_recipients r on r.case_id=c.id and r.user_id=%s
                where {clause} order by c.submitted_at desc,c.id desc limit %s offset %s''',
                (*args, PAGE_SIZE+1, offset)).fetchall()
        return jsonify(cases=[{**serial(r),'can_edit':can_edit(r)} for r in rows[:PAGE_SIZE]], has_more=len(rows)>PAGE_SIZE)

    @app.get('/api/internal/cases/unread')
    @require_user()
    def unread_count():
        with connect() as conn:
            count = conn.execute('''select count(*) as count from public.case_recipients r
                join public.violation_cases c on c.id=r.case_id
                where r.user_id=%s and r.read_at is null and c.deleted_at is null
                and lower(trim(c.dealer)) <> all(%s)''',
                                 (g.portal_user['id'], RETIRED_CASE_DEALERS)).fetchone()['count']
        return jsonify(count=count)

    @app.get('/api/internal/cases/report')
    @require_user(admin=True)
    def case_report():
        return jsonify(report_data(*report_dates(), offset=page_offset()))

    @app.get('/api/internal/cases/report/export')
    @require_user(admin=True)
    def case_report_export():
        start, end = report_dates()
        return send_file(report_workbook(report_data(start, end, export=True), request.url_root.rstrip('/') + '/internal'), as_attachment=True,
                         download_name=f'Case-Report-{start}-to-{end}.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    @app.get('/api/internal/cases/<case_id>')
    @require_user()
    def case_detail(case_id):
        with connect() as conn:
            row = visible_case(conn, case_id)
            recipients = conn.execute('''select user_id,kind,recipient_name,read_at from public.case_recipients
                where case_id=%s order by kind desc,recipient_name''', (row['id'],)).fetchall()
            attachments = conn.execute('''select id,filename,content_type,octet_length(data) as size
                from public.case_attachments where case_id=%s order by filename,id''', (row['id'],)).fetchall()
            reviews = conn.execute('''select r.status,r.reviewed_at,u.display_name as reviewer
                from public.case_reviews r join public.portal_users u on u.id=r.reviewed_by
                where r.case_id=%s order by r.reviewed_at,r.id''', (row['id'],)).fetchall()
            edits = conn.execute('''select e.edited_at,e.changed_fields,u.display_name as editor
                from public.case_edits e join public.portal_users u on u.id=e.edited_by
                where e.case_id=%s order by e.id''',(row['id'],)).fetchall()
        result = serial(row)
        result.pop('request_id', None)
        result.update(sender_id=current_sender(row),can_edit=can_edit(row))
        return jsonify(case=result, recipients=[serial(r) for r in recipients],
                       attachments=[serial(a) for a in attachments], reviews=[serial(r) for r in reviews],
                       edits=[serial(e) for e in edits])

    @app.patch('/api/internal/cases/<case_id>')
    @require_user()
    def edit_case(case_id):
        payload=body()
        admin=g.portal_user['role']=='admin'
        content_fields=('violation_date','employee_ntid','employee_name','case_type','subject','body','dealer','store_id','store_name')
        allowed={'revision','to','cc'}
        if admin:
            allowed.update((*content_fields,'custom_type','sender_id','attachments','remove_attachments'))
            allowed.remove('store_name')  # The name comes only from Calling Tree.
        if set(payload)-allowed:
            raise PortalError('Admins can edit case details. Senders may edit only To and CC.',403)
        revision=payload.get('revision')
        if type(revision) is not int or revision<1:
            raise PortalError('Refresh the case before editing.')
        with connect() as conn, conn.transaction():
            row=visible_case(conn,case_id,lock=True)
            if not can_edit(row):
                raise PortalError('Only admins and the current sender can edit this case.',403)
            if row['revision']!=revision:
                raise PortalError('This case was changed. Reopen Edit to load the latest version.',409)
            previous_recipients=conn.execute('select user_id,kind,recipient_name from public.case_recipients where case_id=%s',(row['id'],)).fetchall()
            old_pictures=conn.execute('select id,filename,octet_length(data) as size from public.case_attachments where case_id=%s order by id',(row['id'],)).fetchall()
            merged={k:row[k] for k in content_fields}
            merged['violation_date']=row['violation_date'].isoformat()
            if merged['case_type'] not in CASE_TYPES or merged['case_type']=='Custom':
                merged.update(case_type='Custom',custom_type=row['case_type'])
            merged.update({k:v for k,v in payload.items() if k in (*content_fields,'custom_type','attachments')})
            for kind in ('to','cc'):
                merged[kind]=payload.get(kind,[str(r['user_id']) for r in previous_recipients if r['kind']==kind])
            merged['request_id']=str(row['request_id'])
            draft=validate_draft(merged)
            draft.update(case_location(conn, payload, row))
            recipient_ids=[uid for uid,kind in draft['recipients']]
            existing_ids={str(r['user_id']) for r in previous_recipients}
            recipient_users=conn.execute('''select id,display_name,username,active from public.portal_users
                where id=any(%s::uuid[]) for share''',(recipient_ids,)).fetchall()
            if len(recipient_users)!=len(recipient_ids) or any(not r['active'] and str(r['id']) not in existing_ids for r in recipient_users):
                raise PortalError('A selected recipient is unavailable. Refresh the recipient list.')
            names={str(r['id']):r['display_name'] or r['username'] for r in recipient_users}
            sender=current_sender(row)
            if 'sender_id' in payload:
                sender=valid_id(text_field(payload,'sender_id',36))
            sender_name=row['sender_name']
            if sender!=current_sender(row):
                account=conn.execute('select display_name,username from public.portal_users where id=%s and active=true for share',(sender,)).fetchone()
                if not account:
                    raise PortalError('Choose an active user as the sender.')
                sender_name=account['display_name'] or account['username']
            remove=payload.get('remove_attachments',[])
            if not isinstance(remove,list) or any(not isinstance(a,str) for a in remove):
                raise PortalError('Choose valid pictures to remove.')
            remove={valid_id(a) for a in remove}
            if not remove<={str(a['id']) for a in old_pictures}:
                raise PortalError('A selected picture does not belong to this case.')
            retained=[a for a in old_pictures if str(a['id']) not in remove]
            if len(retained)+len(draft['attachments'])>5 or sum(a['size'] for a in retained)+sum(len(a['data']) for a in draft['attachments'])>MAX_IMAGE_BYTES:
                raise PortalError('Attach up to 5 pictures, totaling 2 MB.')
            changes=[k for k in content_fields if draft[k]!=row[k]]
            if sender!=current_sender(row):changes.append('sender')
            if remove or draft['attachments']:changes.append('pictures')
            reset_review=bool(changes)
            for kind in ('to','cc'):
                old={str(r['user_id']) for r in previous_recipients if r['kind']==kind}
                new={uid for uid,k in draft['recipients'] if k==kind}
                if old!=new:changes.append(kind)
            if not changes:
                return jsonify(message='No changes to save.')
            before={**serial({k:row[k] for k in content_fields}),'sender_id':current_sender(row),
                    'sender_name':row['sender_name'],'status':row['status'],
                    'recipients':[serial(r) for r in previous_recipients],'pictures':[serial(a) for a in old_pictures]}
            conn.execute(f'''update public.violation_cases set {','.join(k+'=%s' for k in content_fields)},
                sender_id=%s,sender_name=%s,edited_by=%s,edited_at=now(),revision=revision+1,
                status=%s,reviewed_by=%s,reviewed_at=%s where id=%s''',
                (*(draft[k] for k in content_fields),sender,sender_name,g.portal_user['id'],
                 'pending' if reset_review else row['status'],None if reset_review else row['reviewed_by'],
                 None if reset_review else row['reviewed_at'],row['id']))
            conn.execute('delete from public.case_recipients where case_id=%s and not(user_id=any(%s::uuid[]))',(row['id'],recipient_ids))
            with conn.cursor() as cur:
                cur.executemany('''insert into public.case_recipients(case_id,user_id,kind,recipient_name)
                    values(%s,%s,%s,%s) on conflict(case_id,user_id) do update
                    set kind=excluded.kind,recipient_name=excluded.recipient_name,read_at=null''',
                    [(row['id'],uid,kind,names[uid]) for uid,kind in draft['recipients']])
                if remove:
                    conn.execute('delete from public.case_attachments where case_id=%s and id=any(%s::uuid[])',(row['id'],list(remove)))
                if draft['attachments']:
                    cur.executemany('insert into public.case_attachments(case_id,filename,content_type,data) values(%s,%s,%s,%s)',
                                    [(row['id'],a['filename'],a['content_type'],a['data']) for a in draft['attachments']])
            after={**serial({k:draft[k] for k in content_fields}),'sender_id':sender,'sender_name':sender_name,
                   'status':'pending' if reset_review else row['status'],
                   'recipients':[{'user_id':uid,'kind':kind,'recipient_name':names[uid]} for uid,kind in draft['recipients']],
                   'pictures':[serial(a) for a in conn.execute('select id,filename,octet_length(data) as size from public.case_attachments where case_id=%s order by id',(row['id'],)).fetchall()]}
            conn.execute('insert into public.case_edits(case_id,edited_by,changed_fields,before_state,after_state) values(%s,%s,%s,%s,%s)',
                         (row['id'],g.portal_user['id'],changes,Jsonb(before),Jsonb(after)))
        return jsonify(message='Case updated. Recipients have been notified in Inbox.'+
                       (' The case is pending review.' if reset_review else ''))

    @app.delete('/api/internal/cases/<case_id>')
    @require_user()
    def delete_case(case_id):
        revision=body().get('revision')
        if type(revision) is not int or revision<1:
            raise PortalError('Refresh the case before deleting.')
        with connect() as conn, conn.transaction():
            row=visible_case(conn,case_id,lock=True)
            if not can_edit(row):
                raise PortalError('Only admins and the current sender can delete this case.',403)
            if row['revision']!=revision:
                raise PortalError('This case was changed. Refresh before deleting it.',409)
            conn.execute('''update public.violation_cases set deleted_at=now(),deleted_by=%s,
                revision=revision+1 where id=%s''',(g.portal_user['id'],row['id']))
        return jsonify(message='Case deleted from history, Inbox, and reports.')

    @app.post('/api/internal/cases/<case_id>/read')
    @require_user()
    def read_case(case_id):
        with connect() as conn:
            row = visible_case(conn, case_id)
            conn.execute('''update public.case_recipients set read_at=coalesce(read_at,now())
                where case_id=%s and user_id=%s''', (row['id'],g.portal_user['id']))
        return jsonify(message='Marked as read.')

    @app.patch('/api/internal/cases/<case_id>/review')
    @require_user(admin=True)
    def review_case(case_id):
        payload = body()
        status, revision = payload.get('status'), payload.get('revision')
        if status not in ('approved','not_approved') or type(revision) is not int or revision < 1:
            raise PortalError('Choose Approved or Not Approved.')
        with connect() as conn, conn.transaction():
            row = visible_case(conn, case_id)
            updated = conn.execute('''update public.violation_cases set status=%s,reviewed_by=%s,
                reviewed_at=now(),revision=revision+1 where id=%s and revision=%s and deleted_at is null returning id''',
                (status,g.portal_user['id'],row['id'],revision)).fetchone()
            if not updated:
                raise PortalError('Another administrator reviewed this case. Refresh before reviewing again.',409)
            conn.execute('insert into public.case_reviews(case_id,reviewed_by,status) values(%s,%s,%s)',
                         (row['id'],g.portal_user['id'],status))
            conn.execute('update public.case_recipients set read_at=null where case_id=%s',(row['id'],))
        return jsonify(message='Case '+('approved.' if status=='approved' else 'marked Not Approved.'))

    @app.get('/api/internal/cases/<case_id>/attachments/<attachment_id>')
    @require_user()
    def attachment(case_id, attachment_id):
        with connect() as conn:
            row = visible_case(conn, case_id)
            item = conn.execute('select filename,content_type,data from public.case_attachments where id=%s and case_id=%s',
                                (valid_id(attachment_id),row['id'])).fetchone()
        if not item:
            raise PortalError('Picture not found.',404)
        return send_file(BytesIO(bytes(item['data'])), mimetype=item['content_type'],
                         download_name=item['filename'], as_attachment=request.args.get('download')=='1', max_age=0)
