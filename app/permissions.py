"""Staff roles and what each may do. Everyone with is_admin and no staff_role is a full admin, as before."""

ROLES = ('support', 'operations', 'admin')
ROLE_LABEL = {'support': 'Support', 'operations': 'Operations', 'admin': 'Administrator'}

PERMISSIONS = {
    'view_admin':        ('support', 'operations', 'admin'),
    'resolve_complaints': ('support', 'operations', 'admin'),
    'support_tickets':   ('support', 'operations', 'admin'),
    'moderate_posts':    ('support', 'operations', 'admin'),
    'cancel_orders':     ('support', 'operations', 'admin'),
    'approve_people':    ('operations', 'admin'),
    'suspend_people':    ('operations', 'admin'),
    'ban_users':         ('operations', 'admin'),
    'payouts':           ('operations', 'admin'),
    'refunds':           ('operations', 'admin'),
    'promos':            ('operations', 'admin'),
    'delivery_windows':  ('operations', 'admin'),
    'approve_changes':   ('operations', 'admin'),   # the second person on large refunds and money settings
    'settings':          ('admin',),
    'staff':             ('admin',),
}


def allowed(role, permission):
    return role is not None and role in PERMISSIONS.get(permission, ())
