"""Static files in development: each address carries the file's change time.

runserver sends static files without caching rules, so a browser can keep
using an old stylesheet or script for hours after it changes, and a new page
then shows with old styles. With the change time in the address, a changed
file gets a new address and is fetched again. Production doesn't need this:
CompressedManifestStaticFilesStorage puts a hash of each file in its name.
"""
import os

from django.contrib.staticfiles import finders
from django.contrib.staticfiles.storage import StaticFilesStorage


class FreshStaticFilesStorage(StaticFilesStorage):
    def url(self, name):
        url = super().url(name)
        path = finders.find(name) if name else None
        if isinstance(path, str):
            url += ("&" if "?" in url else "?") + "v=%d" % os.path.getmtime(path)
        return url
