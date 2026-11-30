"""Mandatory account restrictions, independent of editable page/role grants.

Portal usernames cannot be renamed through account administration. Keep this
policy server-side; request filters and display names never grant access.
"""
from flask import g, has_request_context

SCOPED_USERNAME = 'abdulmuqtadir'
SCOPED_PAGES = ('sales', 'spreadsheet', 'compliance')


def dealer_scope(user=None):
    if user is None:
        user = getattr(g, 'portal_user', {}) if has_request_context() else {}
    return ('SRH',) if user.get('username', '').casefold() == SCOPED_USERNAME else None


def scoped_rows(rows, field='dealer', sources=None):
    scope = dealer_scope()
    if scope is None:
        return rows
    return [row for row in rows if (sources.get(row.get(field)) if sources else row.get(field)) in scope]


def check_scope(user):
    """Deny every route except the explicitly reviewed read surface."""
    from flask import request
    from api.portal import PortalError
    scope = dealer_scope(user)
    if scope is None:
        return
    path = request.path.removeprefix('/api/internal/')
    reads = {'me', 'sales', 'sales/export'}
    for base in ('store-hours', 'compliance'):
        reads.update(base + suffix for suffix in ('', '/export', '/sheet', '/sheet/export', '/sheet/updates'))
    presence = {base + '/sheet/presence' for base in ('store-hours', 'compliance')}
    if not ((request.method in ('GET', 'HEAD') and path in reads)
            or (request.method == 'POST' and path in presence | {'password'})):
        raise PortalError('This account has view-only access to SRH reports.', 403)
    if any(value and value not in scope for value in request.args.getlist('dealer')):
        raise PortalError('This account can only access SRH.', 403)
    if any(value and value.split(':', 1)[0] not in scope for value in request.args.getlist('store')):
        raise PortalError('This account can only access SRH stores.', 403)
