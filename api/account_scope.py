"""Mandatory read-only store access, independent of editable roles and grants."""
from flask import g, has_request_context

SCOPED_USERNAME = 'abdulmuqtadir'
SCOPED_PAGES = ('callingtree', 'spreadsheet', 'compliance')
SCOPED_STORES = frozenset({
    ('Gas Station', 'WB-80afa3d29cbc80b2b7957e05'),
    ('MONSOON', 'WB-4b84b88d70ae6d441e71e234'),
})


def dealer_scope(user=None):
    if user is None:
        user = getattr(g, 'portal_user', {}) if has_request_context() else {}
    return tuple(sorted({dealer for dealer, _ in SCOPED_STORES})) if user.get('username', '').casefold() == SCOPED_USERNAME else None


def scoped_rows(rows, field='dealer', sources=None):
    if dealer_scope() is None:
        return rows
    return [row for row in rows if
            (sources.get(row.get(field)) if sources else row.get(field), row.get('store_id')) in SCOPED_STORES]


def check_scope(user):
    """Deny every route except the explicit read-only report and account routes."""
    from flask import request
    from api.portal import PortalError
    if dealer_scope(user) is None:
        return
    path = request.path.removeprefix('/api/internal/')
    reads = {'me', 'calling-tree'} | {
        base + suffix for base in ('store-hours', 'compliance')
        for suffix in ('', '/export', '/sheet', '/sheet/export', '/sheet/updates')}
    if request.method in ('GET', 'HEAD') and path in reads:
        return
    if request.method == 'POST' and path in ('password', 'store-hours/sheet/presence', 'compliance/sheet/presence'):
        return
    raise PortalError('This account has read-only access to its assigned stores.', 403)
