"""Checks a running BirdLens end to end: its pages, the health check, and an
account's whole life (sign up, mark a bird found, delete the account), so a
deployment is known to work with its real database, cache and settings.

    python scripts/smoke_test.py http://127.0.0.1:8000 --forwarded-https

--forwarded-https sends X-Forwarded-Proto: https, as a host's HTTPS proxy
would; use it when talking to gunicorn directly with DJANGO_DEBUG=0, so
Django's secure cookies and CSRF checks behave as they do behind the proxy.

--email you@outlook.com is for a site that really sends email. The account signs
up as you+smoke-1a2b3c@outlook.com, which Outlook, Gmail and most others deliver
to you, so you see that the confirmation arrives. Without it the address is made
up, and the confirmation bounces, which email services count against a sender.

Uses only the standard library, so it runs anywhere Python 3 does. The account
it makes is deleted before it finishes, even when a check fails.
"""
import argparse
import http.client
import re
import secrets
import sys
import urllib.parse


class Site:
    def __init__(self, base: str, forwarded_https: bool):
        url = urllib.parse.urlsplit(base)
        self.scheme, self.netloc = url.scheme, url.netloc
        self.forwarded_https = forwarded_https
        self.cookies: dict[str, str] = {}

    def request(self, method: str, path: str, form: dict | None = None):
        conn_class = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_class(self.netloc, timeout=60)
        headers = {"User-Agent": "BirdLens smoke test"}
        if self.forwarded_https:
            headers["X-Forwarded-Proto"] = "https"
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form)
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            # Django checks that a secure form post came from this site
            headers["Referer"] = f"https://{self.netloc}{path}"
        conn.request(method, path, body, headers)
        response = conn.getresponse()
        text = response.read().decode("utf-8", "replace")
        for name, value in response.getheaders():
            if name.lower() == "set-cookie":
                key, _, rest = value.partition("=")
                self.cookies[key] = rest.split(";", 1)[0]
        conn.close()
        return response.status, response.getheader("Location", ""), text

    def csrf(self, html: str) -> str:
        match = (re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', html)
                 or re.search(r'<meta name="csrf-token" content="([^"]+)"', html))
        if not match:
            raise AssertionError("No CSRF token on the page")
        return match.group(1)


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {label}{f'  ({detail})' if detail and not ok else ''}")
    if not ok:
        raise AssertionError(label)


def an_address(inbox: str | None) -> str:
    """A new address each time: the inbox's with a label of its own, or one nobody has."""
    label = f"smoke-{secrets.token_hex(6)}"
    name, _, host = (inbox or "").rpartition("@")
    return f"{name}+{label}@{host}" if name else f"{label}@example.com"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("base_url")
    parser.add_argument("--forwarded-https", action="store_true")
    parser.add_argument("--email", metavar="ADDRESS", help="an inbox of yours, on a site that really sends email")
    args = parser.parse_args()
    site = Site(args.base_url, args.forwarded_https)

    status, _, body = site.request("GET", "/healthz/")
    check("health check", status == 200 and body.strip() == "ok", f"{status} {body[:80]}")
    for path in ("/", "/map/", "/birds/", "/migration/", "/learn/", "/photo-id/", "/photo-id/sort/", "/accounts/login/",
                 "/accounts/signup/", "/privacy/", "/terms/", "/credits/", "/robots.txt"):
        status, _, _ = site.request("GET", path)
        check(f"GET {path}", status == 200, str(status))

    email = an_address(args.email)
    password = secrets.token_urlsafe(18)
    signed_up = False
    try:
        _, _, page = site.request("GET", "/accounts/signup/")
        status, where, _ = site.request("POST", "/accounts/signup/", {
            "csrfmiddlewaretoken": site.csrf(page), "email": email, "password1": password, "password2": password,
        })
        signed_up = status == 302
        check("sign up", signed_up and where.endswith("/accounts/"), f"{status} {where}")

        status, _, page = site.request("GET", "/accounts/")
        check("account page", status == 200 and email in page, str(status))
        if args.email:   # so the site should send one; its page says when it couldn't (users/adapter.py)
            check("the confirmation was emailed", "email you to confirm" not in page, "the site's log says why it wasn't")

        status, where, _ = site.request("POST", "/accounts/birds/Strix%20varia/", {
            "csrfmiddlewaretoken": site.csrf(page), "action": "found", "next": "/accounts/",
        })
        check("mark a bird found", status == 302, f"{status} {where}")
        status, _, page = site.request("GET", "/accounts/")
        check("the account lists it", "Barred Owl" in page)
    finally:
        if signed_up:
            delete_account(site, password)
    return 0


def delete_account(site: Site, password: str) -> None:
    """Deletes the smoke test's account: confirm, then give the password."""
    _, _, page = site.request("GET", "/accounts/delete/")
    status, where, _ = site.request("POST", "/accounts/delete/", {"csrfmiddlewaretoken": site.csrf(page)})
    check("deleting asks for the password", status == 302 and "/accounts/reauthenticate/" in where, where)
    path = urllib.parse.urlsplit(where)
    path = path.path + (f"?{path.query}" if path.query else "")
    _, _, page = site.request("GET", path)
    status, where, _ = site.request("POST", path, {"csrfmiddlewaretoken": site.csrf(page), "password": password})
    check("account deleted", status == 302 and urllib.parse.urlsplit(where).path == "/", f"{status} {where}")
    status, where, _ = site.request("GET", "/accounts/")
    check("and signed out", status == 302 and "/accounts/login/" in where, f"{status} {where}")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AssertionError as failure:
        print(f"Smoke test failed: {failure}", file=sys.stderr)
        sys.exit(1)
