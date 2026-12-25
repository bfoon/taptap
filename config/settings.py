"""TapTap settings — every infrastructure choice comes from the environment so the
same image runs on a laptop, a LAN server over plain HTTP, or a cloud VPS behind
nginx / Traefik / Cloudflare, with or without Redis.
"""
from pathlib import Path
import os
import sys

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    return os.getenv(name, '1' if default else '0').strip().lower() in {'1', 'true', 'yes', 'on'}


def env_list(name, default=''):
    return [x.strip() for x in os.getenv(name, default).split(',') if x.strip()]


SECRET_KEY = os.getenv('SECRET_KEY', 'dev-only-change-me')
DEBUG = env_bool('DEBUG', True)
ALLOWED_HOSTS = env_list('ALLOWED_HOSTS', 'localhost,127.0.0.1')

# CSRF: trust explicit origins plus every non-wildcard allowed host on http and https,
# so a reverse proxy, a LAN IP or a custom port does not break login forms.
CSRF_TRUSTED_ORIGINS = env_list('CSRF_TRUSTED_ORIGINS')
for _host in ALLOWED_HOSTS:
    if _host not in {'*', ''} and not _host.startswith('.'):
        for _scheme in ('https', 'http'):
            _origin = f'{_scheme}://{_host}'
            if _origin not in CSRF_TRUSTED_ORIGINS:
                CSRF_TRUSTED_ORIGINS.append(_origin)

INSTALLED_APPS = ['django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes', 'django.contrib.sessions',
                  'django.contrib.messages', 'django.contrib.staticfiles', 'core']
MIDDLEWARE = ['django.middleware.security.SecurityMiddleware', 'whitenoise.middleware.WhiteNoiseMiddleware',
              'core.mobile_auth.MobileTokenMiddleware',   # the mobile app: Bearer token → its own session (before sessions)
              'django.contrib.sessions.middleware.SessionMiddleware', 'django.middleware.common.CommonMiddleware',
              'django.middleware.csrf.CsrfViewMiddleware', 'django.contrib.auth.middleware.AuthenticationMiddleware',
              'core.admin_otp.AdminOTPMiddleware',
              'django.contrib.messages.middleware.MessageMiddleware', 'django.middleware.clickjacking.XFrameOptionsMiddleware',
              'core.team.TeamAccessMiddleware', 'core.features.FeatureGateMiddleware', 'core.middleware.SubscriptionAccessMiddleware',
              'core.partners.PartnerGateMiddleware',   # agents and resellers see their own portal, not the Wi-Fi dashboard
              'core.instant.InstantMiddleware',        # staff saves never wait for a router (core/instant.py)
              'core.mobile_sync.MobileETagMiddleware']   # last: the app's GETs get an ETag / 304 (website untouched)
ROOT_URLCONF = 'config.urls'
TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates', 'DIRS': [BASE_DIR / 'templates'], 'APP_DIRS': True,
              'OPTIONS': {'context_processors': ['django.template.context_processors.request', 'django.contrib.auth.context_processors.auth',
                                                 'django.contrib.messages.context_processors.messages', 'core.context_processors.business_context']}}]
WSGI_APPLICATION = 'config.wsgi.application'

# Database: PostgreSQL by default; DB_ENGINE=sqlite for a single small box.
if os.getenv('DB_ENGINE', 'postgres').lower() == 'sqlite':
    # WAL + immediate transactions + busy timeout: parallel discovery requests
    # queue for the write lock instead of failing with "database is locked".
    DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': os.getenv('SQLITE_PATH', str(BASE_DIR / 'db.sqlite3')),
                             'OPTIONS': {'timeout': 30, 'transaction_mode': 'IMMEDIATE',
                                         'init_command': 'PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;'}}}
else:
    DATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql', 'NAME': os.getenv('POSTGRES_DB', 'taptap'),
                             'USER': os.getenv('POSTGRES_USER', 'taptap'), 'PASSWORD': os.getenv('POSTGRES_PASSWORD', 'taptap'),
                             'HOST': os.getenv('POSTGRES_HOST', 'db'), 'PORT': os.getenv('POSTGRES_PORT', '5432'),
                             'CONN_MAX_AGE': int(os.getenv('DB_CONN_MAX_AGE', '60')), 'CONN_HEALTH_CHECKS': True}}

# Password rules for new accounts and password changes.
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]
LANGUAGE_CODE = 'en-us'; TIME_ZONE = os.getenv('TIME_ZONE', 'Africa/Banjul'); USE_I18N = True; USE_TZ = True
STATIC_URL = os.getenv('STATIC_URL', '/static/'); STATIC_ROOT = BASE_DIR / 'staticfiles'; STATICFILES_DIRS = [BASE_DIR / 'static']
# collectstatic also writes compressed copies (.gz, and .br when the brotli package is installed) that WhiteNoise sends
# to browsers which accept them: Bootstrap and its icons are served from TapTap itself (no wait for a CDN before the
# first page can draw — the blank screen after signing in), at a fraction of their size.
STORAGES = {'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'}}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
LOGIN_URL = 'login'; LOGIN_REDIRECT_URL = 'dashboard'; LOGOUT_REDIRECT_URL = 'home'

# Cookies: secure by default in production, but SECURE_COOKIES=0 lets a plain-HTTP
# LAN deployment log in (secure cookies are silently dropped over http).
SECURE_COOKIES = env_bool('SECURE_COOKIES', not DEBUG)
CSRF_COOKIE_SECURE = SECURE_COOKIES; SESSION_COOKIE_SECURE = SECURE_COOKIES
# Behind a reverse proxy (nginx, Traefik, Caddy, Cloudflare Tunnel).
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = env_bool('USE_X_FORWARDED_HOST', True)
USE_X_FORWARDED_PORT = env_bool('USE_X_FORWARDED_PORT', False)

TRIAL_DAYS = int(os.getenv('TRIAL_DAYS', '7'))
# TikLab, the free MikroTik simulator offered for download on the landing page (core/tiklab.py)
TIKLAB_REPO = os.getenv('TIKLAB_REPO', 'bfoon/mikrotik_simulation')        # where the files live on GitHub
TIKLAB_BRANCH = os.getenv('TIKLAB_BRANCH', 'main')
TIKLAB_DOWNLOAD_BASE = os.getenv('TIKLAB_DOWNLOAD_BASE', '')                 # your own CDN/bucket instead of GitHub
TIKLAB_LOCAL_DIR = os.getenv('TIKLAB_LOCAL_DIR', '')                         # or a folder on this server
TIKLAB_GITHUB_TOKEN = os.getenv('TIKLAB_GITHUB_TOKEN', '')                   # only if the repository becomes private
# Agents and resellers (core/partners.py): their free trial, then a monthly fee the platform confirms
PARTNER_TRIAL_DAYS = int(os.getenv('PARTNER_TRIAL_DAYS', str(TRIAL_DAYS)))
AGENT_MONTHLY_FEE = os.getenv('AGENT_MONTHLY_FEE', '50')
RESELLER_MONTHLY_FEE = os.getenv('RESELLER_MONTHLY_FEE', '50')
PARTNER_FEE_CURRENCY = os.getenv('PARTNER_FEE_CURRENCY', 'GMD')
PARTNER_PAY_TO = os.getenv('PARTNER_PAY_TO', '')          # how partners pay TapTap, e.g. "Wave 7xx xxxx (TapTap)"
# The TapTap phone app offered on the landing page and /app/ (core/app_download.py)
APP_REPO = os.getenv('APP_REPO', 'bfoon/taptap')                              # GitHub releases app-v<version>-<build>
APP_ANDROID_URL = os.getenv('APP_ANDROID_URL', '')                           # or your own link to the APK
APP_ANDROID_VERSION = os.getenv('APP_ANDROID_VERSION', '')
APP_LOCAL_DIR = os.getenv('APP_LOCAL_DIR', '')                               # or a folder on this server with TapTap*.apk
APP_GITHUB_TOKEN = os.getenv('APP_GITHUB_TOKEN', '')                         # only if the repository is private
APP_DISCOVER = env_bool('APP_DISCOVER', sys.argv[1:2] != ['test'])
TIKLAB_DISCOVER = env_bool('TIKLAB_DISCOVER', sys.argv[1:2] != ['test'])   # read the repo's file list (off in tests)
MIKROTIK_API_PORT = int(os.getenv('MIKROTIK_API_PORT', '8728'))
# Router connection behaviour — bounded so a dead router never hangs a page.
MIKROTIK_TIMEOUT = float(os.getenv('MIKROTIK_TIMEOUT', '10'))          # discovery / config reads
MIKROTIK_LIVE_TIMEOUT = float(os.getenv('MIKROTIK_LIVE_TIMEOUT', '5'))  # live traffic polls
MIKROTIK_SSL_VERIFY = env_bool('MIKROTIK_SSL_VERIFY', False)            # api-ssl uses self-signed certs by default
LIVE_CACHE_SECONDS = int(os.getenv('LIVE_CACHE_SECONDS', '2'))
TOPOLOGY_STALE_SECONDS = int(os.getenv('TOPOLOGY_STALE_SECONDS', '120'))

# Background synchronization
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://redis:6379/0')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', 'redis://redis:6379/1')
CELERY_TASK_ALWAYS_EAGER = env_bool('CELERY_EAGER', False)  # no Redis/worker? run syncs inline
CELERY_TASK_TRACK_STARTED = True
# Live sync: how often routers are checked for new/used vouchers, sessions and IP bindings.
LIVE_WATCH_SECONDS = int(os.getenv('LIVE_WATCH_SECONDS', '15'))
PRESENCE_SECONDS = int(os.getenv('PRESENCE_SECONDS', '60'))          # device online/offline scan
TRAFFIC_APP_SECONDS = int(os.getenv('TRAFFIC_APP_SECONDS', '60'))    # app/site sampling from the connection table
TRAFFIC_MAX_CONNECTIONS = int(os.getenv('TRAFFIC_MAX_CONNECTIONS', '40000'))
CELERY_BEAT_SCHEDULE = {
    'taptap-live-watch': {'task': 'core.tasks.live_watch_all', 'schedule': float(LIVE_WATCH_SECONDS),
                          'options': {'expires': LIVE_WATCH_SECONDS * 2}},
}
# Live checks run on their own queue so they never wait behind a long full sync.
CELERY_TASK_ROUTES = {'core.tasks.live_watch_all': {'queue': 'live'}}
CELERY_TASK_TIME_LIMIT = int(os.getenv('CELERY_TASK_TIME_LIMIT', '1800'))
CELERY_TASK_SOFT_TIME_LIMIT = int(os.getenv('CELERY_TASK_SOFT_TIME_LIMIT', '1700'))
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_ACKS_LATE = True
# No code reads task results (no AsyncResult / .get()): storing one per task (the live loop alone runs every
# few seconds) only grew Redis and made its background saves slower.
CELERY_TASK_IGNORE_RESULT = env_bool('CELERY_TASK_IGNORE_RESULT', True)
CELERY_TASK_REJECT_ON_WORKER_LOST = True

# Shared cache for live telemetry (so every gunicorn worker/thread reuses one router read).
_cache_url = os.getenv('CACHE_URL', '')
if not _cache_url and CELERY_BROKER_URL.startswith('redis://') and not CELERY_TASK_ALWAYS_EAGER:
    _cache_url = CELERY_BROKER_URL.rsplit('/', 1)[0] + '/2'
if _cache_url.startswith(('redis://', 'rediss://')):
    # ResilientRedisCache: a slow or restarting Redis means "no cache" for a moment, never "Server Error (500)".
    # health_check_interval pings a pooled connection that sat idle, so a Redis restart does not fail the next request.
    CACHES = {'default': {'BACKEND': 'core.cache_backend.ResilientRedisCache', 'LOCATION': _cache_url,
                          'OPTIONS': {'socket_connect_timeout': float(os.getenv('CACHE_CONNECT_TIMEOUT', '1')),
                                      'socket_timeout': float(os.getenv('CACHE_SOCKET_TIMEOUT', '2')),
                                      'health_check_interval': 30, 'retry_on_timeout': True}}}
else:
    CACHES = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'taptap'}}

LOGGING = {'version': 1, 'disable_existing_loggers': False,
           'handlers': {'console': {'class': 'logging.StreamHandler'}},
           'root': {'handlers': ['console'], 'level': os.getenv('LOG_LEVEL', 'INFO')}}


# ─── Email (notifications) ───────────────────────────────────────────────
# Without EMAIL_HOST emails are only written to the log (console backend).
EMAIL_HOST = os.getenv('EMAIL_HOST', '')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = env_bool('EMAIL_USE_TLS', EMAIL_PORT == 587)
EMAIL_USE_SSL = env_bool('EMAIL_USE_SSL', EMAIL_PORT == 465)
EMAIL_TIMEOUT = int(os.getenv('EMAIL_TIMEOUT', '15'))
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', EMAIL_HOST_USER or 'TapTap <no-reply@localhost>')
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.smtp.EmailBackend' if EMAIL_HOST else 'django.core.mail.backends.console.EmailBackend')

# Public address of this TapTap (used in emails and in the TapTap Link router script).
SITE_URL = os.getenv('SITE_URL', '').rstrip('/')
# TapTap Link: routers verify the server certificate (turn off only for testing with self-signed certificates).
AGENT_VERIFY_TLS = env_bool('AGENT_VERIFY_TLS', True)
# TapTap Link routers re-upload their full inventory this often (minutes).
LINK_SYNC_MINUTES = int(os.getenv('LINK_SYNC_MINUTES', '30'))

CELERY_BEAT_SCHEDULE['taptap-notifications'] = {'task': 'core.tasks.deliver_notifications', 'schedule': 60.0, 'options': {'expires': 120}}
CELERY_TASK_ROUTES['core.tasks.deliver_notifications'] = {'queue': 'live'}
# Voucher work has its own queue + worker: a new or changed voucher never waits behind a full sync or the live loop.
CELERY_TASK_ROUTES['core.tasks.push_vouchers_task'] = {'queue': 'vouchers'}
CELERY_TASK_ROUTES['core.tasks.forget_mac_task'] = {'queue': 'vouchers'}
CELERY_TASK_ROUTES['core.tasks.push_members_task'] = {'queue': 'vouchers'}
CELERY_TASK_ROUTES['core.tasks.instant_router_task'] = {'queue': 'vouchers'}
CELERY_TASK_ROUTES['core.tasks.plan_rollout_task'] = {'queue': 'vouchers'}
# Internet lines › Automatic main line (core/line_speed.py): due speed tests and a fresh look every 10 minutes.
CELERY_BEAT_SCHEDULE['taptap-line-auto'] = {'task': 'core.tasks.line_auto_task', 'schedule': 600.0, 'options': {'expires': 300}}

# Ready to browse (core/voucher_ready.py): vouchers whose push failed are retried every few seconds instead of
# waiting for the next full sync; the login page waits at most READY_API_WAIT s for a Direct API / Tunnel push.
VOUCHER_SWEEP_SECONDS = int(os.getenv('VOUCHER_SWEEP_SECONDS', '10'))
READY_API_WAIT = float(os.getenv('READY_API_WAIT', '2.0'))
CELERY_BEAT_SCHEDULE['taptap-voucher-sweep'] = {'task': 'core.tasks.sweep_vouchers_task', 'schedule': float(VOUCHER_SWEEP_SECONDS),
                                                'options': {'expires': VOUCHER_SWEEP_SECONDS * 2}}
CELERY_TASK_ROUTES['core.tasks.sweep_vouchers_task'] = {'queue': 'vouchers'}
# Router-served login pages are re-installed by themselves when TapTap's copy is newer (needs SITE_URL).
PORTAL_AUTO_REFRESH = env_bool('PORTAL_AUTO_REFRESH', True)
CELERY_BEAT_SCHEDULE['taptap-portal-refresh'] = {'task': 'core.tasks.refresh_portals_task', 'schedule': 3600.0, 'options': {'expires': 1800}}
CELERY_TASK_ROUTES['core.tasks.refresh_portals_task'] = {'queue': 'live'}
# TapTap Link: vouchers per command (RouterOS 7 / RouterOS 6) and follow-up check-ins per minute while a customer waits.
LINK_VOUCHER_CHUNK = int(os.getenv('LINK_VOUCHER_CHUNK', '25'))
LINK_VOUCHER_CHUNK_V6 = int(os.getenv('LINK_VOUCHER_CHUNK_V6', '8'))
LINK_TURBO_PER_MINUTE = int(os.getenv('LINK_TURBO_PER_MINUTE', '12'))


# ─── Sign-in security ───────────────────────────────────────────────────
# Email codes at sign-up and on new devices; trusted devices skip the code for TRUSTED_DEVICE_DAYS.
AUTH_EMAIL_OTP = env_bool('AUTH_EMAIL_OTP', True)
# Plans (core/features.py, core/plans.py): a business whose trial or paid plan ended keeps the Free plan (0 = locked
# out as before); Basic costs this share of the Pro price.
FREE_PLAN_FALLBACK = env_bool('FREE_PLAN_FALLBACK', True)
PLAN_BASIC_RATIO = os.getenv('PLAN_BASIC_RATIO', '0.6')
# Landing page (core/landing.py): live figures appear once TapTap has this many businesses.
LANDING_STATS_MIN = int(os.getenv('LANDING_STATS_MIN', '10'))
TRUSTED_DEVICE_DAYS = int(os.getenv('TRUSTED_DEVICE_DAYS', '30'))
# Reject addresses whose domain cannot receive mail (DNS MX lookup; skipped when DNS is unreachable).
EMAIL_CHECK_DOMAIN = env_bool('EMAIL_CHECK_DOMAIN', True)

CELERY_BEAT_SCHEDULE['taptap-chat-email'] = {'task': 'core.tasks.chat_email_missed', 'schedule': 60.0, 'options': {'expires': 120}}
CELERY_TASK_ROUTES['core.tasks.chat_email_missed'] = {'queue': 'live'}
# Chat photos are deleted for good after CHAT_IMAGE_DAYS (default 7) — checked hourly.
CELERY_BEAT_SCHEDULE['taptap-chat-purge-images'] = {'task': 'core.tasks.chat_purge_images', 'schedule': 3600.0, 'options': {'expires': 1800}}
CELERY_TASK_ROUTES['core.tasks.chat_purge_images'] = {'queue': 'live'}
# Voice messages are deleted 1 minute after they are first played — swept every 15 seconds.
CELERY_BEAT_SCHEDULE['taptap-chat-purge-voice'] = {'task': 'core.tasks.chat_purge_voice', 'schedule': 15.0, 'options': {'expires': 14}}
CELERY_TASK_ROUTES['core.tasks.chat_purge_voice'] = {'queue': 'live'}
# Old finished TapTap Link commands are deleted hourly (a huge command table made Link check-ins time out).
CELERY_BEAT_SCHEDULE['taptap-prune-link-commands'] = {'task': 'core.tasks.prune_agent_commands', 'schedule': 3600.0, 'options': {'expires': 1800}}
# Investors: earnings are booked for every finished day and the daily summaries go out at each business's hour.
CELERY_BEAT_SCHEDULE['taptap-router-schedules'] = {'task': 'core.tasks.router_schedules_task', 'schedule': 60.0, 'options': {'expires': 55}}
# Fit missions: jobs Fit does later by itself (a time, a timetable, a quiet moment, something that happens) — every minute.
CELERY_BEAT_SCHEDULE['taptap-fit-missions'] = {'task': 'core.tasks.fit_missions_task', 'schedule': 60.0, 'options': {'expires': 55}}
CELERY_BEAT_SCHEDULE['taptap-investors'] = {'task': 'core.tasks.investor_tick', 'schedule': 900.0, 'options': {'expires': 800}}
# TapTap Market: reservations, hand-overs of finished batches and Wave payouts (core/market_owner.py) — every 5 minutes.
CELERY_BEAT_SCHEDULE['taptap-market'] = {'task': 'core.tasks.market_tick', 'schedule': 300.0, 'options': {'expires': 280}}
# Online sales (core/online_pool.py): ready vouchers kept on each selling hotspot; hotspot leases (core/market_lease.py).
CELERY_BEAT_SCHEDULE['taptap-online-pool'] = {'task': 'core.tasks.online_pool_tick', 'schedule': 180.0, 'options': {'expires': 170}}
CELERY_TASK_ROUTES['core.tasks.online_pool_tick'] = {'queue': 'vouchers'}
CELERY_TASK_ROUTES['core.tasks.online_pool_refill'] = {'queue': 'vouchers'}
# TapTap Community (core/community.py): hourly; it only does something on Monday mornings.
CELERY_BEAT_SCHEDULE['taptap-community'] = {'task': 'core.tasks.community_tick', 'schedule': 3600.0, 'options': {'expires': 3000}}
# Share of each market payment kept when TapTap's Wave pays it out to the owner (covers Wave's fees), 0–20 %.
MARKET_PAYOUT_FEE_PERCENT = os.getenv('MARKET_PAYOUT_FEE_PERCENT', '0')
# Optional hosted checkout for investor payments (same contract as the member portal checkout; HMAC-SHA256 webhook).
INVESTOR_PAYMENT_CHECKOUT_URL = os.getenv('INVESTOR_PAYMENT_CHECKOUT_URL', '')
INVESTOR_PAYMENT_WEBHOOK_SECRET = os.getenv('INVESTOR_PAYMENT_WEBHOOK_SECRET', '')

# Map tiles (Topology › Geo map, field mapping). OpenStreetMap's own servers only serve sites that say who they
# are (the Referer header) and are meant for light use; set your own provider here for heavy use.
MAP_TILE_URL = os.getenv('MAP_TILE_URL', 'https://tile.openstreetmap.org/{z}/{x}/{y}.png')
MAP_TILE_ATTRIBUTION = os.getenv('MAP_TILE_ATTRIBUTION', '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors')
MAP_TILE_MAX_ZOOM = int(os.getenv('MAP_TILE_MAX_ZOOM', '19'))
# Used automatically when the main provider refuses the tiles (e.g. "403 Blocked"); empty = no fallback.
MAP_TILE_FALLBACK_URL = os.getenv('MAP_TILE_FALLBACK_URL', 'https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png')
MAP_TILE_FALLBACK_ATTRIBUTION = os.getenv('MAP_TILE_FALLBACK_ATTRIBUTION', '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors &copy; <a href="https://carto.com/attributions">CARTO</a>')

# Router up/down (core/uptime_guard.py): a router is shown offline after ROUTER_OFFLINE_CHECKS failed checks in a row
# spanning ROUTER_OFFLINE_SECONDS (Direct API / Tunnel; TapTap Link: no check-in for 90 s), and the owner is emailed only
# when it stays unreachable for ROUTER_OFFLINE_ALERT_MINUTES. Several drops in 30 min send one "connection unstable" email.
ROUTER_OFFLINE_ALERT_MINUTES = int(os.getenv('ROUTER_OFFLINE_ALERT_MINUTES', '3'))
ROUTER_OFFLINE_CHECKS = int(os.getenv('ROUTER_OFFLINE_CHECKS', '3'))
ROUTER_OFFLINE_SECONDS = int(os.getenv('ROUTER_OFFLINE_SECONDS', '40'))

# Router pulse (core/router_pulse.py): a quick connection check (TCP knock on the API port, no login) of every Direct API /
# Tunnel router every ROUTER_PULSE_SECONDS, all in parallel — independent of the heavier full live sync.
ROUTER_PULSE_SECONDS = int(os.getenv('ROUTER_PULSE_SECONDS', '10'))
ROUTER_PULSE_TIMEOUT = float(os.getenv('ROUTER_PULSE_TIMEOUT', '4'))
CELERY_BEAT_SCHEDULE['taptap-router-pulse'] = {'task': 'core.tasks.router_pulse_task', 'schedule': float(ROUTER_PULSE_SECONDS),
                                               'options': {'expires': ROUTER_PULSE_SECONDS}}
CELERY_TASK_ROUTES['core.tasks.router_pulse_task'] = {'queue': 'live'}
CELERY_TASK_ROUTES['core.tasks.watch_router_task'] = {'queue': 'live'}
# Full live checks of several routers run side by side; a pass no longer waits for a router that answers slowly.
LIVE_PARALLEL = int(os.getenv('LIVE_PARALLEL', '8'))
LIVE_HOUSEKEEPING_SECONDS = int(os.getenv('LIVE_HOUSEKEEPING_SECONDS', '30'))
CELERY_BEAT_SCHEDULE['taptap-live-housekeeping'] = {'task': 'core.tasks.live_housekeeping_task', 'schedule': float(LIVE_HOUSEKEEPING_SECONDS),
                                                    'options': {'expires': LIVE_HOUSEKEEPING_SECONDS}}
CELERY_TASK_ROUTES['core.tasks.live_housekeeping_task'] = {'queue': 'live'}

# Platform › Server (core/views_server.py): the host monitor agent — the "monitor" service in docker-compose.yml,
# reached on the internal Docker network only. MONITOR_TOKEN (same value for web and monitor) is recommended.
MONITOR_URL = os.getenv('MONITOR_URL', 'http://monitor:9100')
MONITOR_TOKEN = os.getenv('MONITOR_TOKEN', '')
# Server alerts by email (memory, swap, disk, unhealthy or restarting containers, OOM kills, TapTap not answering):
# to MONITOR_ALERT_EMAILS, or every superuser with an email address when empty.
MONITOR_ALERT_EMAIL = env_bool('MONITOR_ALERT_EMAIL', True)
MONITOR_ALERT_EMAILS = env_list('MONITOR_ALERT_EMAILS')
MONITOR_ALERT_AFTER_SECONDS = int(os.getenv('MONITOR_ALERT_AFTER_SECONDS', '120'))
MONITOR_ALERT_REPEAT_MINUTES = int(os.getenv('MONITOR_ALERT_REPEAT_MINUTES', '360'))
CELERY_BEAT_SCHEDULE['taptap-server-alerts'] = {'task': 'core.tasks.server_monitor_alerts', 'schedule': 60.0, 'options': {'expires': 55}}
CELERY_TASK_ROUTES['core.tasks.server_monitor_alerts'] = {'queue': 'live'}
# Expired-voucher archiving (core/voucher_archive.py) runs from the live loop at most this often (retention is in days).
ARCHIVE_SWEEP_SECONDS = int(os.getenv('ARCHIVE_SWEEP_SECONDS', '300'))
# Platform › Server › Backups (core/server_backup.py): the backup helper — the "backup" service in docker-compose.yml.
BACKUP_URL = os.getenv('BACKUP_URL', 'http://backup:9200')
# Platform › Server › Disk (core/disk_care.py): the disk helper — the "janitor" service in docker-compose.yml. Its
# auto-clean settings live on the page; TapTap's own safe clean-ups run from Celery when the disk runs low.
JANITOR_URL = os.getenv('JANITOR_URL', 'http://janitor:9300')
CELERY_BEAT_SCHEDULE['taptap-disk-care'] = {'task': 'core.tasks.disk_care_tick', 'schedule': 600.0, 'options': {'expires': 550}}

# EasyHotSpot fleet (core/ehs_fleet.py): every box on Platform › EasyHotSpot boxes. Places from core/ip_geo.py
# (GEOIP_CITY_DB, IPINFO_TOKEN, IP_GEO_ONLINE); the newest version from EHS_FLEET_REPO / EHS_FLEET_BRANCH (GITHUB_TOKEN).
CELERY_BEAT_SCHEDULE['taptap-ehs-fleet'] = {'task': 'core.tasks.fleet_housekeeping', 'schedule': 300.0, 'options': {'expires': 280}}
# TapTap CDN (core/cdn.py): fingerprints, vendor checks, releases, the monthly close of the boxes' payouts
CELERY_BEAT_SCHEDULE['taptap-cdn'] = {'task': 'core.tasks.cdn_housekeeping', 'schedule': 120.0, 'options': {'expires': 110}}
