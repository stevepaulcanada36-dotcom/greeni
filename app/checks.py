"""Start-up checks for a real (production) server.

A real server is one that sends sign-in codes by SMS (OTP_DEV_MODE=false). It must not start half-configured:
no SMS means nobody can sign in, test payments mean buyers get flowers without paying, and a missing gateway
secret would let forged payment confirmations through. A demo (codes shown on screen) only gets warnings.
"""


def problems(cfg):
    """Returns (errors, warnings) for this configuration."""
    errors, warnings = [], []
    if cfg['SECRET_KEY'] in ('dev-only-secret', 'change-me', '') or len(cfg['SECRET_KEY']) < 16:
        errors.append('Set SECRET_KEY to a long random value.')
    if cfg['PAYMENT_PROVIDER'] not in ('simulated', 'razorpay'):
        errors.append(f"PAYMENT_PROVIDER must be simulated or razorpay, not {cfg['PAYMENT_PROVIDER']!r}.")
    if cfg['PAYMENT_PROVIDER'] == 'razorpay':
        for key in ('RAZORPAY_KEY_ID', 'RAZORPAY_KEY_SECRET', 'RAZORPAY_WEBHOOK_SECRET'):
            if not cfg[key]:
                errors.append(f'PAYMENT_PROVIDER=razorpay needs {key}.')
    if cfg['STORAGE'] == 's3':
        for key in ('S3_BUCKET', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY'):
            if not cfg[key]:
                errors.append(f'STORAGE=s3 needs {key}.')
    elif cfg['STORAGE'] not in ('local', 'db'):
        errors.append(f"STORAGE must be local, db or s3, not {cfg['STORAGE']!r}.")

    provider = cfg.get('EMAIL_PROVIDER', 'none')
    if provider not in ('none', 'brevo', 'resend'):
        errors.append(f'EMAIL_PROVIDER must be brevo, resend or none, not {provider!r}.')
    elif provider != 'none':
        for key in ('EMAIL_API_KEY', 'EMAIL_FROM'):
            if not cfg.get(key):
                errors.append(f'EMAIL_PROVIDER={provider} needs {key}.')

    if cfg['OTP_DEV_MODE']:
        warnings.append('Demo mode: sign-in codes are shown on screen. Never use this with real customers.')
        if cfg['PAYMENT_PROVIDER'] == 'simulated':
            warnings.append('Test payments only: no real money moves.')
        return errors, warnings

    pilot = bool(cfg.get('PILOT'))
    sms = cfg['SMS_PROVIDER'] == 'msg91' and cfg['MSG91_AUTH_KEY'] and cfg['MSG91_OTP_TEMPLATE_ID']
    if cfg['SMS_PROVIDER'] != 'none' and not sms:
        errors.append('SMS_PROVIDER must be msg91 with MSG91_AUTH_KEY and MSG91_OTP_TEMPLATE_ID, or none.')
    if not sms and provider == 'none':
        errors.append('Codes are not shown on screen, so an email or SMS provider is required: set EMAIL_PROVIDER, '
                      'EMAIL_API_KEY and EMAIL_FROM, or SMS_PROVIDER=msg91, MSG91_AUTH_KEY and MSG91_OTP_TEMPLATE_ID '
                      '(or OTP_DEV_MODE=true for a demo).')
    if not sms and not pilot:
        warnings.append('Email sign-in only: mobile numbers are typed in and never checked. Call before you rely on one.')
    if pilot:
        warnings.append('PILOT: test payments, and every page says so. No real money moves.')
        if cfg['PAYMENT_PROVIDER'] != 'simulated':
            errors.append('PILOT=true tells people that payments are tests, so it needs PAYMENT_PROVIDER=simulated. '
                          'Remove PILOT to take real money.')
    elif cfg['PAYMENT_PROVIDER'] == 'simulated':
        errors.append('Real sign-ins with test payments would hand out flowers for free: set PAYMENT_PROVIDER=razorpay '
                      '(or PILOT=true for a public trial, or OTP_DEV_MODE=true for a demo).')
    elif (cfg['RAZORPAY_KEY_ID'] or '').startswith('rzp_test_'):
        errors.append('RAZORPAY_KEY_ID is a test-mode key: buyers would "pay" without real money moving. Use the live '
                      'key (rzp_live_...) and its secret and webhook secret (or OTP_DEV_MODE=true for a demo).')
    if cfg['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
        errors.append('A real server needs PostgreSQL: set DATABASE_URL. SQLite loses data on every deploy and '
                      "can't handle two orders at once safely.")
    missing = [k for k in ('LEGAL_NAME', 'LEGAL_ADDRESS', 'SUPPORT_EMAIL', 'SUPPORT_PHONE', 'GRIEVANCE_OFFICER',
                           'GRIEVANCE_EMAIL') if not cfg.get(k)]
    if missing:
        (warnings if pilot else errors).append('The e-commerce rules require showing who runs Greeni and how to reach support and the '
                      'grievance officer. Set: ' + ', '.join(missing) + '.')
    if cfg['STORAGE'] == 'local':
        warnings.append('Photos are on the server disk, which Render wipes on every deploy. Set STORAGE=s3 or STORAGE=db.')
    if not cfg.get('SENTRY_DSN'):
        warnings.append('No SENTRY_DSN: errors are only in the server log, nobody is alerted.')
    if not (cfg['ADMIN_PHONE'] and sms) and not (cfg.get('ADMIN_EMAIL') and provider != 'none'):
        warnings.append('No admin can sign in: set ADMIN_EMAIL (or ADMIN_PHONE with SMS), or run '
                        '`flask make-admin <phone or email>`.')
    if not cfg['SWEEP_TOKEN']:
        warnings.append('No SWEEP_TOKEN: timeouts and payouts only run when someone opens a page.')
    return errors, warnings
