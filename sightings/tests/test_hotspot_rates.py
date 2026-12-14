"""How often each eBird hotspot's checklists reported a bird, from tiny
rates_hs.parquet and denom_hs.parquet files written for each test."""
from django.test import SimpleTestCase

from core.testing import DataFolderMixin, write_parquet
from sightings.services import hotspot_rates as hr


DENOM = [("L1", 20, 120), ("L2", 20, 60), ("L3", 20, 30), ("L1", 21, 100)]
RATES = [
    ("Willet", "L1", 20, 30, 120),
    ("Western Willet", "L1", 20, 6, 120),   # an older name for the same bird
    ("Willet", "L1", 21, 90, 100),           # another week
    ("Red Knot", "L2", 20, 12, 60),          # another bird
    ("Rock Pigeon", "L1", 20, 5, 120),       # undercounted: see NOT_COVERED
]


class HotspotRatesTests(DataFolderMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.start_clean(hr, _cache={})

    def write_files(self):
        write_parquet(self.data_dir / hr.DENOM_FILE, '"LOCALITY ID" VARCHAR, wk BIGINT, checklists BIGINT', DENOM)
        write_parquet(
            self.data_dir / hr.RATES_FILE,
            'species VARCHAR, "LOCALITY ID" VARCHAR, wk INTEGER, detections BIGINT, checklists BIGINT', RATES)

    def test_every_hotspot_in_the_week_with_the_birds_reports(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20), {
            "L1": {"checklists": 120, "detections": 30},
            "L2": {"checklists": 60, "detections": 0},    # checklists there, no Willet
            "L3": {"checklists": 30, "detections": 0},
        })

    def test_older_names_are_counted_with_the_current_one(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet", "Western Willet"], 20)["L1"],
                         {"checklists": 120, "detections": 36})

    def test_each_week_is_its_own(self):
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 21), {"L1": {"checklists": 100, "detections": 90}})

    def test_birds_the_data_cannot_measure_have_none(self):
        self.write_files()
        self.assertIsNone(hr.get_hotspot_rates(["Rock Pigeon"], 20))
        self.assertIsNone(hr.get_hotspot_rates([], 20))

    def test_missing_files_give_none_and_are_not_cached(self):
        self.assertIsNone(hr.get_hotspot_rates(["Willet"], 20))
        self.write_files()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20)["L1"]["detections"], 30)

    def test_several_birds_at_chosen_hotspots(self):
        self.write_files()
        names = ["Willet", "Western Willet", "Red Knot", "Rock Pigeon"]
        # L3 has too few checklists to go by, and Rock Pigeon is undercounted
        self.assertEqual(hr.get_rates_at(["L1", "L2", "L3"], names, 20),
                         ({"L1": 120, "L2": 60},
                          {("L1", "Willet"): 30, ("L1", "Western Willet"): 6, ("L2", "Red Knot"): 12}))
        self.assertEqual(hr.get_rates_at(["L2"], names, 20), ({"L2": 60}, {("L2", "Red Knot"): 12}))

    def test_chosen_hotspots_without_hotspots_birds_or_files(self):
        self.assertIsNone(hr.get_rates_at(["L1"], ["Willet"], 20))
        self.write_files()
        self.assertEqual(hr.get_rates_at([], ["Willet"], 20), ({}, {}))
        self.assertEqual(hr.get_rates_at(["L1"], ["Rock Pigeon"], 20), ({}, {}))

    def test_species_of_each_group_at_each_hotspot(self):
        self.write_files()
        groups = {"Willet": ("shorebird", "Tringa semipalmata"), "Western Willet": ("shorebird", "Tringa semipalmata"),
                  "Red Knot": ("shorebird", "Calidris canutus")}
        self.assertEqual(hr.get_group_counts(["L1", "L2", "L3", "L9", None], groups, 20), {
            # Two names, one bird; 36 reports on 120 checklists. Rock Pigeon has no group here.
            "L1": {"shorebird": {"per_list": 0.3, "then": 1, "ever": 1}},
            "L2": {"shorebird": {"per_list": 0.2, "then": 1, "ever": 1}},
            # L3 has only 30 checklists then, too few to say; L9 isn't in the data
        })

    def test_a_group_reported_only_in_other_weeks_averages_none(self):
        self.write_files()
        groups = {"Western Willet": ("shorebird", "Tringa semipalmata")}
        self.assertEqual(hr.get_group_counts(["L1", "L2"], groups, 21),
                         {"L1": {"shorebird": {"per_list": 0, "then": 0, "ever": 1}}})

    def test_group_counts_without_the_files_are_none(self):
        with self.assertLogs("sightings.services.hotspot_rates", "WARNING"):
            self.assertIsNone(hr.get_group_counts(["L1"], {"Willet": ("shorebird", "x")}, 20))
        self.assertEqual(hr.get_group_counts([], {}, 20), {})

    def test_answers_are_cached(self):
        self.write_files()
        first = hr.get_hotspot_rates(["Willet"], 20)
        (self.data_dir / hr.RATES_FILE).unlink()
        self.assertEqual(hr.get_hotspot_rates(["Willet"], 20), first)
