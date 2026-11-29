# VeloHoster

Django based web hosting billing and automation platform. The repository includes a client portal, accounts and email OTP verification, invoices and payment gateways, domain registrar integrations, cPanel provisioning, support tickets, and scheduled automation.

## Stack

- Python 3.12 and Django 6.x
- Django REST Framework and SimpleJWT
- SQLite for local development; PostgreSQL for production
- Redis cache and Celery background tasks
- Node.js and Tailwind CSS for stylesheet builds

## Local setup

1. Create and activate a Python virtual environment.
2. Install dependencies: `pip install -r requirements.txt`.
3. Copy `.env.example` to `.env` and configure development values. Never commit production secrets.
4. Apply database migrations: `python manage.py migrate`.
5. Start the server: `python manage.py runserver`.

After changing styles, run `npm install` and `npm run build:css`.

## Checks and tests

- Tests: `python manage.py test` or `pytest`
- Django configuration: `python manage.py check`
- Deployment settings: `python manage.py check --deploy`
- Migration drift: `python manage.py makemigrations --check --dry-run`

Test dependencies are included in `requirements.txt`. Automated tests live in `tests/`. Manual scripts named `check_*.py` are not part of the test suite and may contact external systems if explicitly run.

## Production deployment

- Set `DEBUG=False`, a unique random `SECRET_KEY`, and a valid `FIELD_ENCRYPTION_KEY`.
- Configure `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, PostgreSQL, and HTTPS proxy settings.
- Set `TRUSTED_PROXY_IPS` to the exact proxy IPs/CIDRs in front of Django; forwarded client IP headers are ignored otherwise.
- Set TLS, SMTP, payment gateway, and registrar credentials in environment variables.
- Run `python manage.py collectstatic` for static assets.
- Keep a Celery worker and beat scheduler running for provisioning, renewals, and suspension automation.
- Maintain and periodically verify database backups and restores.
- Run `python manage.py migrate` after deploying a new version. The OTP security migration invalidates and erases existing codes; affected users can request new codes.
