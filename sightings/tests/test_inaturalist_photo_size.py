"""iNaturalist's photo sizes: the bird page's big photo asks for the large copy."""
from django.test import SimpleTestCase

from sightings.services.inaturalist import photo_size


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
