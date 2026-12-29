"""What a public site still needs, said by `manage.py check --deploy`."""
from pathlib import Path

from django.conf import settings
from django.core.checks import Info, Tags, Warning, register

from sightings.services.local_rates import data_file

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


@register(deploy=True)
def data_can_be_read(app_configs, **kwargs):
    """Only a note, as LeBird runs without any of it, and says so on no page."""
    missing = [f"{file} ({what})" for file, what in (
        (data_file("rates20.parquet", "birds"), "how often birds are reported"),
        (data_file("rates_hs.parquet", "birds"), "the same at each hotspot"),
        (Path(settings.SOUNDS_DIR) / "sounds.json", "its recordings"),
        (Path(settings.PHOTO_ID_DIR) / "manifest.json", "Photo ID's models"),
    ) if not _readable(file)]
    if not missing:
        return []
    return [Info(
        f"LeBird does without what it can't read: {', '.join(missing)}.",
        hint="Copy the data folder there, or set BIRDLENS_DATA_DIR to where it is.",
        id="users.I001",
    )]


def _readable(file) -> bool:
    try:
        with open(file, "rb") as f:
            return bool(f.read(1))
    except OSError:
        return False
