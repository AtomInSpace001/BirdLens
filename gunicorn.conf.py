"""Gunicorn settings for BirdLens. Each can be changed from the environment."""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"

# Pages wait on outside services (eBird, iNaturalist, the weather), so each
# worker runs threads: one slow lookup doesn't hold up other visitors.
workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))

# A place's first search can take 15 seconds or more while its lookups run
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 30
keepalive = 5

# Requests and errors to standard output, where hosts collect them. Pages only:
# not who asked, or the place they searched for
accesslog = "-"
access_log_format = '%(t)s "%(m)s %(U)s" %(s)s %(b)s %(L)ss'
errorlog = "-"

# The host's proxy terminates HTTPS and says so in X-Forwarded-Proto
forwarded_allow_ips = os.environ.get("FORWARDED_ALLOW_IPS", "*")
