"""What a public site still needs, said by `manage.py check --deploy`."""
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


@register(Tags.security, deploy=True)
def questions_can_be_private(app_configs, **kwargs):
    if settings.CONTACT_EMAIL:
        return []
    return [Warning(
        "The privacy page has no email address, so questions about someone's data can only be asked in public.",
        hint="Set LEBIRD_CONTACT_EMAIL to an address you read.",
        id="users.W002",
    )]


@register(Tags.security, deploy=True)
def someone_hears_of_errors(app_configs, **kwargs):
    if settings.ALERT_EMAIL:
        return []
    return [Warning(
        "Nobody is told when a page breaks: errors only go to the log.",
        hint="Set LEBIRD_ALERT_EMAIL to an address you read. It isn't shown on the site.",
        id="users.W003",
    )]
