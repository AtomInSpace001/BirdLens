"""iNaturalist's photo sizes: the bird page's big photo asks for the large copy."""
from django.test import SimpleTestCase

from sightings.services.inaturalist import photo_page, photo_size


class PhotoSizeTests(SimpleTestCase):
    def test_swaps_the_size_in_the_url(self):
        self.assertEqual(photo_size("https://inaturalist-open-data.s3.amazonaws.com/photos/189434971/medium.jpg", "large"),
                         "https://inaturalist-open-data.s3.amazonaws.com/photos/189434971/large.jpg")
        self.assertEqual(photo_size("https://static.inaturalist.org/photos/5108/square.jpeg?1545", "large"),
                         "https://static.inaturalist.org/photos/5108/large.jpeg?1545")

    def test_only_the_file_name_changes(self):
        url = "https://static.inaturalist.org/photos/medium/7/medium.png"
        self.assertEqual(photo_size(url, "large"), "https://static.inaturalist.org/photos/medium/7/large.png")

    def test_other_urls_have_no_sizes(self):
        self.assertEqual(photo_size("", "large"), "")
        self.assertEqual(photo_size("https://example.org/bird.jpg", "large"), "")

    def test_a_photos_own_page(self):
        for url, page in (
            ("https://inaturalist-open-data.s3.amazonaws.com/photos/189434971/medium.jpg", "189434971"),
            ("https://static.inaturalist.org/photos/5108/square.jpeg?1545", "5108"),
        ):
            self.assertEqual(photo_page(url), f"https://www.inaturalist.org/photos/{page}")
        self.assertEqual(photo_page("https://example.org/photos/5108/medium.jpg"), "")
        self.assertEqual(photo_page(""), "")
