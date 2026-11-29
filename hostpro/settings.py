"""
HostPro Production Settings
============================
All secrets loaded from environment via python-decouple.
Never hardcode credentials here.
"""

from datetime import timedelta
from pathlib import Path

from decouple import Csv, config

# ─── Base ─────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = config('SECRET_KEY')

# Use a safe boolean cast that won't fail on system env vars like DEBUG=release
def _safe_bool(val):
    """Cast to bool safely; non-standard values (e.g. 'release') default to False."""
    if isinstance(val, bool):
        return val
    return str(val).lower() in ('true', '1', 'yes')

DEBUG = config('DEBUG', default=False, cast=_safe_bool)
ALLOWED_HOSTS = config(
    'ALLOWED_HOSTS',
    default='host.webkoders.com,velohoster.com,www.velohoster.com,195.250.26.201,127.0.0.1,localhost,testserver',
    cast=Csv(),
)

CSRF_TRUSTED_ORIGINS = config(
    'CSRF_TRUSTED_ORIGINS',
    default='https://host.webkoders.com,https://velohoster.com,https://www.velohoster.com,http://127.0.0.1:8000,http://localhost:8000',
    cast=Csv(),
)
SITE_DOMAIN = config('SITE_DOMAIN', default='velohoster.com')
TRUSTED_PROXY_IPS = config('TRUSTED_PROXY_IPS', default='', cast=Csv())


# ─── Installed Apps ───────────────────────────────────────────────────────────
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sitemaps',

    # Third-party
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'django_filters',
    'drf_spectacular',
    'django_celery_beat',
    'django_celery_results',

    # Internal apps
    'core',
    'accounts',
    'billing',
    'hosting',
    'domains',
    'notifications',
    'tickets',
]

# ─── Middleware ────────────────────────────────────────────────────────────────
MIDDLEWARE = [
    'django.middleware.gzip.GZipMiddleware',  # High-speed HTTP response compression
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'hostpro.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'core.context_processors.global_brand_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'hostpro.wsgi.application'

# ─── Database ─────────────────────────────────────────────────────────────────

# Database: PostgreSQL for production, SQLite for local development.
DB_ENGINE = config('DB_ENGINE', default='sqlite')
if DB_ENGINE == 'postgresql':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': config('DB_NAME'),
            'USER': config('DB_USER'),
            'PASSWORD': config('DB_PASSWORD'),
            'HOST': config('DB_HOST', default='localhost'),
            'PORT': config('DB_PORT', default='5432'),
            'CONN_MAX_AGE': config('DB_CONN_MAX_AGE', default=60, cast=int),
            'CONN_HEALTH_CHECKS': True,
            'OPTIONS': {'connect_timeout': 5},
        },
    }
elif DB_ENGINE == 'sqlite':
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
            'CONN_MAX_AGE': 0,
            'OPTIONS': {'timeout': 30},
        },
    }
else:
    raise ValueError("DB_ENGINE must be either 'sqlite' or 'postgresql'.")

# ─── Cache Strategy (Redis with Seamless In-Memory Fallback) ─────────────────
REDIS_URL = config('REDIS_URL', default='redis://127.0.0.1:6379/1')
USE_REDIS = config('USE_REDIS', default=True, cast=_safe_bool)

CACHES = {
    'default': {
        'BACKEND': 'django_redis.cache.RedisCache' if USE_REDIS else 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': REDIS_URL if USE_REDIS else 'velohoster-fast-cache',
        'OPTIONS': {
            'CLIENT_CLASS': 'django_redis.client.DefaultClient',
            'CONNECTION_POOL_KWARGS': {'max_connections': 100, 'retry_on_timeout': True},
            'SOCKET_CONNECT_TIMEOUT': 3,
            'SOCKET_TIMEOUT': 3,
            'IGNORE_EXCEPTIONS': True,  # Fallback gracefully if Redis is momentarily unavailable
        } if USE_REDIS else {},
        'KEY_PREFIX': 'velohoster',
        'TIMEOUT': 600,  # 10 minutes default TTL
    }
}

# Use DB sessions so user login and authentication always works reliably
SESSION_ENGINE = 'django.contrib.sessions.backends.db'

# ─── Celery ───────────────────────────────────────────────────────────────────
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://127.0.0.1:6379/1')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='redis://127.0.0.1:6379/2')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = 'Asia/Dhaka'
CELERY_BEAT_SCHEDULER = 'django_celery_beat.schedulers:DatabaseScheduler'
# Retry failed tasks 3 times with exponential back-off
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_TASK_MAX_RETRIES = 3

# If Redis is disabled (e.g. local development), execute Celery tasks eagerly in-memory
CELERY_TASK_ALWAYS_EAGER = not USE_REDIS
CELERY_TASK_EAGER_PROPAGATES = True

# ─── Authentication ───────────────────────────────────────────────────────────
AUTH_USER_MODEL = 'accounts.User'  # Custom user model in accounts app

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 25,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'EXCEPTION_HANDLER': 'core.exceptions_handler.custom_exception_handler',
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(
        minutes=config('JWT_ACCESS_TOKEN_LIFETIME_MINUTES', default=60, cast=int)
    ),
    'REFRESH_TOKEN_LIFETIME': timedelta(
        days=config('JWT_REFRESH_TOKEN_LIFETIME_DAYS', default=7, cast=int)
    ),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'UPDATE_LAST_LOGIN': True,
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': config('SECRET_KEY'),
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# ─── DRF Spectacular (OpenAPI) ────────────────────────────────────────────────
SPECTACULAR_SETTINGS = {
    'TITLE': 'HostPro API',
    'DESCRIPTION': 'Web Hosting Automation & Billing Platform',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'ENUM_NAME_OVERRIDES': {
        'InvoiceStatusEnum': [
            ('draft', 'Draft'), ('unpaid', 'Unpaid'), ('paid', 'Paid'),
            ('overdue', 'Overdue'), ('cancelled', 'Cancelled'), ('refunded', 'Refunded'),
        ],
        'TransactionStatusEnum': [
            ('pending', 'Pending'), ('success', 'Success'),
            ('failed', 'Failed'), ('refunded', 'Refunded'),
        ],
        'HostingAccountStatusEnum': [
            ('pending', 'Pending Provisioning'), ('active', 'Active'),
            ('suspended', 'Suspended'), ('terminated', 'Terminated'),
            ('failed', 'Provisioning Failed'),
        ],
        'DomainStatusEnum': [
            ('pending', 'Pending Payment'), ('processing', 'Processing Registration'),
            ('active', 'Active'), ('suspended', 'Suspended'), ('expired', 'Expired'),
            ('cancelled', 'Cancelled'),
        ],
        'TicketStatusEnum': [
            ('open', 'Open'), ('answered', 'Staff Replied'),
            ('customer_reply', 'Customer Reply'), ('in_progress', 'In Progress'),
            ('closed', 'Closed'),
        ],
    },
}

# ─── Password Validation ──────────────────────────────────────────────────────
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
     'OPTIONS': {'min_length': 10}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ─── Internationalisation ─────────────────────────────────────────────────────
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Dhaka'
USE_I18N = True
USE_TZ = True

# ─── Static & Media ───────────────────────────────────────────────────────────
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static'] if (BASE_DIR / 'static').exists() else []
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'mediafiles'

WHATSAPP_SUPPORT_NUMBER = config('WHATSAPP_SUPPORT_NUMBER', default='8801700000000')
WHATSAPP_DISPLAY_NUMBER = config('WHATSAPP_DISPLAY_NUMBER', default='+880 1700-000000')

# ─── Email ────────────────────────────────────────────────────────────────────
EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
EMAIL_HOST = config('EMAIL_HOST', default='s4765.use1.stableserver.net')
EMAIL_PORT = config('EMAIL_PORT', default=587, cast=int)
EMAIL_HOST_USER = config('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = config('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = config('EMAIL_USE_TLS', default=True, cast=bool)
DEFAULT_FROM_EMAIL = config('DEFAULT_FROM_EMAIL', default='VeloHoster <noreply@velohoster.com>')


# ─── Encryption ───────────────────────────────────────────────────────────────
FIELD_ENCRYPTION_KEY = config('FIELD_ENCRYPTION_KEY')

# ─── Billing Settings ─────────────────────────────────────────────────────────
RENEWAL_INVOICE_DAYS_BEFORE = config('RENEWAL_INVOICE_DAYS_BEFORE', default=7, cast=int)
AUTO_SUSPEND_GRACE_DAYS = config('AUTO_SUSPEND_GRACE_DAYS', default=3, cast=int)

# WebKoders Payment Gateway
GATEWAY_BASE_URL = config('GATEWAY_BASE_URL', default='https://payment.webkoders.com')
GATEWAY_API_KEY = config('GATEWAY_API_KEY', default='')
GATEWAY_API_SECRET = config('GATEWAY_API_SECRET', default='')

# ─── Google OAuth & Social Login ──────────────────────────────────────────────
GOOGLE_CLIENT_ID = config('GOOGLE_CLIENT_ID', default='')
GOOGLE_CLIENT_SECRET = config('GOOGLE_CLIENT_SECRET', default='')

# ─── Security Headers & Hardening ───────────────────────────────────────────
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

if not DEBUG:
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=True, cast=_safe_bool)
    SESSION_COOKIE_SECURE = config('SESSION_COOKIE_SECURE', default=True, cast=_safe_bool)
    CSRF_COOKIE_SECURE = config('CSRF_COOKIE_SECURE', default=True, cast=_safe_bool)
    SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000, cast=int)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False, cast=_safe_bool)
    SECURE_HSTS_PRELOAD = config('SECURE_HSTS_PRELOAD', default=False, cast=_safe_bool)

# ─── Logging ──────────────────────────────────────────────────────────────────
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {process:d} {thread:d} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'file_error': {
            'class': 'logging.handlers.RotatingFileHandler',
            'filename': str(BASE_DIR / 'django_errors.log'),
            'maxBytes': 5 * 1024 * 1024,
            'backupCount': 3,
            'formatter': 'verbose',
            'level': 'ERROR',
        },
    },
    'root': {
        'handlers': ['console', 'file_error'],
        'level': 'INFO',
    },
    'loggers': {
        'django': {'handlers': ['console', 'file_error'], 'level': 'WARNING', 'propagate': False},
        'django.request': {'handlers': ['console', 'file_error'], 'level': 'ERROR', 'propagate': False},
        'hostpro': {'handlers': ['console', 'file_error'], 'level': 'DEBUG', 'propagate': False},
        'billing': {'handlers': ['console', 'file_error'], 'level': 'DEBUG', 'propagate': False},
        'hosting': {'handlers': ['console', 'file_error'], 'level': 'DEBUG', 'propagate': False},
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ─── Celery Beat Schedule ────────────────────────────────────────────────────
from hostpro.beat_schedule import CELERY_BEAT_SCHEDULE  # noqa: F401
