"""Mandatory account restrictions, independent of editable page/role grants.

Portal usernames cannot be renamed through account administration. Keep this
policy server-side; request filters and display names never grant access.
"""
from flask import g, has_request_context

SCOPED_USERNAME = 'abdulmuqtadir'
SCOPED_PAGES = ()


def dealer_scope(user=None):
    if user is None:
        user = getattr(g, 'portal_user', {}) if has_request_context() else {}
    return () if user.get('username', '').casefold() == SCOPED_USERNAME else None


def scoped_rows(rows, field='dealer', sources=None):
    scope = dealer_scope()
    if scope is None:
        return rows
    return [row for row in rows if (sources.get(row.get(field)) if sources else row.get(field)) in scope]


def check_scope(user):
    """An empty scope permits account identity and password changes only."""
    from flask import request
    from api.portal import PortalError
    scope = dealer_scope(user)
    if scope is None:
        return
    path = request.path.removeprefix('/api/internal/')
    if not ((request.method in ('GET', 'HEAD') and path == 'me')
            or (request.method == 'POST' and path == 'password')):
        raise PortalError('This account has no portal access. Contact your administrator.', 403)
