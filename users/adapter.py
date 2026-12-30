"""The emails about an account, and what LeBird does when one can't be sent."""
import logging
from types import SimpleNamespace

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect

from core.alerts import private
from users.checks import CONSOLE_EMAIL

logger = logging.getLogger(__name__)

# What the password reset page sends, to someone with an account and to someone without
RESET = ("account/email/password_reset_key", "account/email/unknown_account")


class AccountAdapter(DefaultAccountAdapter):
    """allauth's own, except that no page breaks when the email service refuses: it's down,
    its key is wrong, or the day's allowance is used up. Nor does a public site without one
    say it sent an email. Signing up carries on, as nothing waits on its email. The password
    reset page says it couldn't send one, whoever asked, so it doesn't tell who has an account."""

    def send_mail(self, template_prefix, email, context):
        # Or its emails would say hello from a web address
        context = {**context, "current_site": SimpleNamespace(name="LeBird", domain=self.request.get_host())}
        try:
            if settings.EMAIL_BACKEND == CONSOLE_EMAIL and not settings.DEBUG:
                raise OSError("no email service is set (DJANGO_EMAIL_HOST)")
            super().send_mail(template_prefix, email, context)
        except OSError as error:   # every error of smtplib's is one, and so is a failed connection
            logger.error("An email couldn't be sent (%s): %s: %s", template_prefix, type(error).__name__, private(str(error)))
            if template_prefix in RESET:
                or_write = f", or write to {settings.CONTACT_EMAIL}" if settings.CONTACT_EMAIL else ""
                messages.error(self.request, f"LeBird couldn't send the email just now. Try again later{or_write}.")
                raise ImmediateHttpResponse(redirect("account_reset_password")) from error
            self.request.email_not_sent = True

    def add_message(self, request, level, message_template=None, message_context=None, extra_tags="", message=None):
        if message_template == "account/messages/email_confirmation_sent.txt" and getattr(request, "email_not_sent", False):
            level, message_template = messages.WARNING, "account/messages/email_confirmation_not_sent.txt"
        super().add_message(request, level, message_template, message_context, extra_tags, message)
