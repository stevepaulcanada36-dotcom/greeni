"""Greeni configuration (same shape as tcp_platform's config)."""
import os
from datetime import timedelta

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


def _database_url():
    url = os.getenv('DATABASE_URL') or 'sqlite:///' + os.path.join(BASE_DIR, 'instance', 'greeni.db')
    # Render gives postgres://, SQLAlchemy 2 wants postgresql://
    if url.startswith('postgres://'):
        url = url.replace('postgres://', 'postgresql://', 1)
    return url


def _flag(name, default):
    return os.getenv(name, default).strip().lower() == 'true'


class Config:
    SECRET_KEY = os.getenv('SECRET_KEY', 'dev-only-secret')
    SQLALCHEMY_DATABASE_URI = _database_url()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {'pool_pre_ping': True, 'pool_recycle': 300}
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    PERMANENT_SESSION_LIFETIME = timedelta(days=30)
    MAX_CONTENT_LENGTH = 8 * 1024 * 1024
    UPLOAD_FOLDER = os.getenv('UPLOAD_FOLDER', os.path.join(BASE_DIR, 'instance', 'uploads'))

    # Live freshness checks: the AI runs on this server (services/vision.py). Off: photos are stamped, not judged.
    FRESHNESS_AI = _flag('FRESHNESS_AI', 'true')
    MODEL_DIR = os.getenv('MODEL_DIR', os.path.join(BASE_DIR, 'instance', 'models'))

    APP_NAME = 'Greeni'
    ADMIN_PHONE = os.getenv('ADMIN_PHONE', '9000000000')
    OTP_DEV_MODE = _flag('OTP_DEV_MODE', 'true')
    PAYMENT_PROVIDER = os.getenv('PAYMENT_PROVIDER', 'simulated')   # simulated | razorpay

    # Razorpay (https://dashboard.razorpay.com > Account & settings > API keys / Webhooks)
    RAZORPAY_KEY_ID = os.getenv('RAZORPAY_KEY_ID', '')
    RAZORPAY_KEY_SECRET = os.getenv('RAZORPAY_KEY_SECRET', '')
    RAZORPAY_WEBHOOK_SECRET = os.getenv('RAZORPAY_WEBHOOK_SECRET', '')

    # SMS through MSG91 (DLT-registered sender and templates are required in India)
    SMS_PROVIDER = os.getenv('SMS_PROVIDER', 'none')                 # none | msg91
    MSG91_AUTH_KEY = os.getenv('MSG91_AUTH_KEY', '')
    MSG91_OTP_TEMPLATE_ID = os.getenv('MSG91_OTP_TEMPLATE_ID', '')
    MSG91_ALERT_TEMPLATE_ID = os.getenv('MSG91_ALERT_TEMPLATE_ID', '')
    # Email through an HTTPS API (Render's free plan blocks SMTP). With it, people can sign in with an email code.
    EMAIL_PROVIDER = os.getenv('EMAIL_PROVIDER', 'none')             # none | brevo | resend
    EMAIL_API_KEY = os.getenv('EMAIL_API_KEY', '')
    EMAIL_FROM = os.getenv('EMAIL_FROM', '')                         # an address the provider has verified
    EMAIL_ALERTS_PER_DAY = int(os.getenv('EMAIL_ALERTS_PER_DAY', '150'))   # the rest of the allowance is for codes
    ADMIN_EMAIL = os.getenv('ADMIN_EMAIL', '').strip().lower()       # becomes admin when it signs in

    # A trial on a public server: real sign-ins and lasting data, but test payments. Every page says so.
    PILOT = _flag('PILOT', 'false')
    OTP_PER_IP_PER_HOUR = int(os.getenv('OTP_PER_IP_PER_HOUR', '20'))

    # Photo storage: local disk, the database, or an S3-compatible bucket such as Cloudflare R2
    STORAGE = os.getenv('STORAGE', 'local')                          # local | db | s3
    S3_BUCKET = os.getenv('S3_BUCKET', '')
    S3_ENDPOINT_URL = os.getenv('S3_ENDPOINT_URL', '')               # R2: https://<account>.r2.cloudflarestorage.com
    S3_REGION = os.getenv('S3_REGION', 'auto')
    S3_ACCESS_KEY_ID = os.getenv('S3_ACCESS_KEY_ID', '')
    S3_SECRET_ACCESS_KEY = os.getenv('S3_SECRET_ACCESS_KEY', '')
    MAX_PHOTO_PIXELS = 40_000_000

    # Who runs Greeni, shown on every page and in the policies (Consumer Protection (E-Commerce) Rules).
    LEGAL_NAME = os.getenv('LEGAL_NAME', '')                 # registered business name
    LEGAL_ADDRESS = os.getenv('LEGAL_ADDRESS', '')           # principal place of business
    FSSAI_LICENCE = os.getenv('FSSAI_LICENCE', '')           # food categories stay off until this is set
    WEBSITE = os.getenv('WEBSITE', '')
    SUPPORT_PHONE = os.getenv('SUPPORT_PHONE', '')
    SUPPORT_EMAIL = os.getenv('SUPPORT_EMAIL', '')
    GRIEVANCE_OFFICER = os.getenv('GRIEVANCE_OFFICER', '')   # name and designation
    GRIEVANCE_EMAIL = os.getenv('GRIEVANCE_EMAIL', '')
    GRIEVANCE_PHONE = os.getenv('GRIEVANCE_PHONE', '')
    DARK_PATTERN_AUDIT_DATE = os.getenv('DARK_PATTERN_AUDIT_DATE', '')   # date of the latest self-audit

    # Optional: a number-masking line (Exotel, Knowlarity...) that connects buyer and rider when they dial it
    # and enter the order number. Without it, buyer, grower and rider use the in-app chat.
    CALL_BRIDGE_NUMBER = os.getenv('CALL_BRIDGE_NUMBER', '')

    # Optional: error reports to Sentry (https://sentry.io), and Web Push keys (see docs/LAUNCH.md)
    SENTRY_DSN = os.getenv('SENTRY_DSN', '')
    VAPID_PUBLIC_KEY = os.getenv('VAPID_PUBLIC_KEY', '')
    VAPID_PRIVATE_KEY = os.getenv('VAPID_PRIVATE_KEY', '')
    VAPID_CONTACT = os.getenv('VAPID_CONTACT', '')           # mailto: address push services can reach

    # Shared secret for the scheduler that calls POST /internal/sweep
    SWEEP_TOKEN = os.getenv('SWEEP_TOKEN', '')

    # Business rules from the workflow blueprint. Admins can change the
    # money and time values on the Settings page; these are the defaults.
    DEFAULT_SETTINGS = {
        'commission_pct': 20,       # taken from the seller's price
        'delivery_fee': 38,         # rupees, all to the rider
        'delivery_per_km': 0,       # extra rupees per km beyond 2 km (0 = flat fee)
        'min_order': 150,           # rupees, goods only
        'radius_km': 5,
        'pay_minutes': 15,          # unpaid orders are cancelled and their held stock freed
        'absent_wait_minutes': 10,  # rider waits this long at the door before marking the buyer absent
        'dual_approval_rupees': 500,  # refunds above this need a second admin
        'accept_minutes': 10,       # seller must accept within
        'ready_minutes': 40,        # buyer may cancel free after this
        'rider_minutes': 10,        # no rider by then: cancel and refund
        'complaint_hours': 3,       # buyer's check window after delivery
        'evening_hour': 17,         # India hour when growers' evening price drops start
        'gateway_pct': 2,           # payment gateway fee, paid by us
        'auto_refund_limit': 100,
        'sell_veg': 0,              # 1 once FSSAI registration is done
        'sell_fruit': 0,            # 1 once FSSAI registration is done
        'window_capacity': 20,      # orders per area in each delivery window (morning, evening)
        'sub_cutoff_hour': 18,      # daily flower orders for tomorrow are made at this hour (IST)   # first small complaints refunded automatically
    }


class DevelopmentConfig(Config):
    # Only for demo/record.py, which shows its own local copy inside a phone frame. Never read in production.
    ALLOW_FRAMING = os.getenv('GREENI_ALLOW_FRAMING') == '1'
    DEBUG = True


class TestingConfig(Config):
    TESTING = True
    FRESHNESS_AI = False        # tests that need a verdict set their own
    # CI also runs the suite on PostgreSQL (TEST_DATABASE_URL), where the threaded race tests run too.
    SQLALCHEMY_DATABASE_URI = os.getenv('TEST_DATABASE_URL') or 'sqlite://'
    WTF_CSRF_ENABLED = False
    OTP_DEV_MODE = True
    SECRET_KEY = 'test'


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    REMEMBER_COOKIE_SECURE = True
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'
    PREFERRED_URL_SCHEME = 'https'
    OTP_DEV_MODE = _flag('OTP_DEV_MODE', 'false')
    # A real server (codes sent by SMS) never gets a made-up admin number. A demo shows codes on screen,
    # so anyone can sign in as anyone there anyway; it keeps the sample admin.
    ADMIN_PHONE = os.getenv('ADMIN_PHONE', '9000000000' if OTP_DEV_MODE else '')


config_map = {
    'development': DevelopmentConfig,
    'testing': TestingConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig,
}
