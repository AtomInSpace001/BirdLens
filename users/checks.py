"""Deployment checks for accounts, run by `manage.py check --deploy`."""
from django.conf import settings
from django.core.checks import Tags, Warning, register

CONSOLE_EMAIL = "django.core.mail.backends.console.EmailBackend"


@register(Tags.security, deploy=True)
def email_is_sent(app_configs, **kwargs):
    if settings.EMAIL_BACKEND != CONSOLE_EMAIL:
        return []
    return [Warning(
        "Emails are only written to the log, so nobody receives sign-up "
        "confirmations or password resets.",
        hint="Set DJANGO_EMAIL_HOST (and its user, password and port) to an SMTP server.",
        id="users.W001",
    )]
