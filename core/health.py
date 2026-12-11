"""A health check for hosting platforms: GET /healthz/.

Answered before any other middleware, so it works over plain HTTP and with
whatever Host header the platform's probe sends; the HTTPS redirect and the
allowed-hosts check would otherwise turn it into a redirect or a 400.
"""
from django.db import connection
from django.http import HttpResponse

PATH = "/healthz/"


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path != PATH:
            return self.get_response(request)
        try:
            connection.ensure_connection()
            response = HttpResponse("ok\n", content_type="text/plain")
        except Exception:
            # Accounts need the database; the rest of the app can't say it's well without it
            response = HttpResponse("database unavailable\n", content_type="text/plain", status=503)
        response["Cache-Control"] = "no-store"
        return response
