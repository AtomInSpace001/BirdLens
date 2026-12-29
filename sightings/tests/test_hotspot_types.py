"""What kind of place a hotspot is, from its name."""
from django.test import SimpleTestCase

from sightings.services.hotspot_types import TYPES, type_choices, types_of


class HotspotTypeTests(SimpleTestCase):
    def test_known_names(self):
        cases = {
            "Everglades NP--Anhinga Trail": ["trail", "park"],
            "Bear River MBR--Auto Tour Loop": ["refuge", "water", "drive"],   # the refuge is on the river
            "Webb City WWTP": ["water"],
            "Cape May Point SP": ["park", "coast"],
            "Snoqualmie Wildlife Area--Stillwater Unit": ["refuge"],
            "San Rafael Grasslands": ["fields"],
            "Sapsucker Woods--Lab Building Area": ["woods"],
            "Magee Marsh (Lucas Co.)": ["marsh"],
            "Sabine NWR--Wetland Walkway": ["trail", "refuge", "marsh"],
            "Castroville Regional Pk (HOTE 113)": ["park"],
        }
        for name, types in cases.items():
            with self.subTest(name=name):
                self.assertEqual(types_of(name), types)

    def test_a_road_alone_has_no_type(self):
        for name in ("Egypt Road", "Haven Rd.", "Colding Loop Road", "Rte. 15 Overlook", ""):
            with self.subTest(name=name):
                self.assertEqual(types_of(name), [])

    def test_only_whole_words_count(self):
        # A parkway isn't a park, an airfield isn't a field, a pathway... is a path
        self.assertEqual(types_of("Blue Ridge Parkway"), [])
        self.assertEqual(types_of("Sedro-Woolley Airfield"), [])
        self.assertEqual(types_of("Lakewood Cemetery"), [])
        self.assertEqual(types_of("St. Mark's NWR"), ["refuge"])

    def test_case_doesnt_matter(self):
        self.assertEqual(types_of("COLUSA NWR--AUTO TOUR ROUTE"), ["refuge", "drive"])

    def test_the_maps_choices(self):
        choices = type_choices()
        self.assertEqual([c["label"] for c in choices], ["Trails", "Parks", "Refuges", "Lakes & rivers", "Marshes", "Coast",
                                                         "Woods", "Fields", "Wildlife drives"])
        self.assertEqual(len({c["key"] for c in choices}), len(TYPES))
        self.assertTrue(all(c["word"] for c in choices))
