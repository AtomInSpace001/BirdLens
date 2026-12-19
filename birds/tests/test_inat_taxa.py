"""birds/data/inat_taxa.json: an iNaturalist number for the birds on the US list."""
import json

from django.test import SimpleTestCase

from birds.directory import all_birds
from birds.utils import INAT_TAXA_PATH, inat_taxa


class InatTaxaTests(SimpleTestCase):
    def test_nearly_every_us_bird_has_a_number(self):
        names = {b.scientific_name for b in all_birds()}
        missing = json.loads(INAT_TAXA_PATH.read_text(encoding="utf-8"))["missing"]
        self.assertLessEqual(len(missing), 10)
        self.assertEqual(set(inat_taxa()) | set(missing), names, "rebuild it with scripts/build_inat_taxa.py")

    def test_the_numbers_are_iNaturalists(self):
        self.assertEqual(inat_taxa()["Turdus migratorius"], 12727)   # inaturalist.org/taxa/12727
        self.assertTrue(all(isinstance(n, int) and n > 0 for n in inat_taxa().values()))
