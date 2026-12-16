"""UPI IDs: a format check before money is sent anywhere, and a masked form to show on screen.

The format is the one NPCI handles use: a name of letters, digits, dots, hyphens or underscores, then @ and a
bank or app handle of letters and digits (name@okhdfcbank, 98765.43210@ybl). This catches typos; it does not
prove who owns the account. That needs a payment provider's account check, which comes with the payout API.
"""
import re

_UPI = re.compile(r'^[a-z0-9][a-z0-9._-]{1,63}@[a-z][a-z0-9]{1,31}$')


def clean(upi_id):
    """The UPI ID in lower case without spaces, or None if it is not a UPI ID."""
    v = ''.join((upi_id or '').split()).lower()
    return v if _UPI.match(v) else None


def masked(upi_id):
    """ka*****@okhdfcbank: enough to recognise your own, not enough to copy."""
    if not upi_id or '@' not in upi_id:
        return upi_id or ''
    name, handle = upi_id.split('@', 1)
    return f'{name[:2]}{"*" * max(3, len(name) - 2)}@{handle}'
