"""Photo ID's shared browser code (templates/partials/photo_id_core.html), run
in Node.js: the EXIF reader on JPEGs made with Pillow, framing for the two
models, the bird finder's answer (the same one the server's test reads),
which files go together, safe folder and file names, the review groups, and
copying or moving photos into bird folders and undoing it, on a stand-in for
the browser's folder handles."""
import base64
import io
import json
import os
import shutil
import subprocess
import tempfile

from django.template.loader import render_to_string
from django.test import SimpleTestCase
from PIL import Image

from birds.tests.helpers import inline_scripts

from .fixtures import FINDER_BIRDS, FINDER_ROWS

HARNESS = r"""
var window = {};
// A canvas that records what's drawn on it
function FakeCanvas() {
    var self = this;
    this.width = 0; this.height = 0; this.calls = [];
    this.ctx = {
        fillRect: function (x, y, w, h) { self.calls.push(["fillRect", x, y, w, h, self.ctx.fillStyle]); },
        drawImage: function (img) { self.calls.push(["drawImage"].concat([].slice.call(arguments, 1))); },
    };
}
FakeCanvas.prototype.getContext = function () { return this.ctx; };
var document = {createElement: function () { return new FakeCanvas(); }};

// Folders and files shaped like the File System Access API's handles; names
// are matched without case, as on Windows and macOS
var MOVABLE = true;
function FakeFile(name, data, parent) {
    this.kind = "file"; this.name = name; this.data = data; this.parent = parent;
    if (MOVABLE) {
        this.move = async function (dir, newName) {
            if (dir.entries.has(newName.toLowerCase())) throw new Error("NoModificationAllowedError");
            this.parent.entries.delete(this.name.toLowerCase());
            this.name = newName; this.parent = dir;
            dir.entries.set(newName.toLowerCase(), this);
        };
    }
}
FakeFile.prototype.getFile = async function () { return {name: this.name, size: this.data.length, data: this.data}; };
FakeFile.prototype.createWritable = async function () {
    var self = this, buffer = "";
    return {write: async function (file) { buffer = file.data; }, close: async function () { self.data = buffer; }};
};
function FakeDir(name, parent) { this.kind = "directory"; this.name = name; this.parent = parent; this.entries = new Map(); }
FakeDir.prototype.values = async function* () { for (var e of Array.from(this.entries.values())) yield e; };
FakeDir.prototype.getFileHandle = async function (name, opts) {
    var e = this.entries.get(name.toLowerCase());
    if (e) { if (e.kind !== "file") throw new Error("TypeMismatchError"); return e; }
    if (!(opts && opts.create)) throw new Error("NotFoundError");
    e = new FakeFile(name, "", this);
    this.entries.set(name.toLowerCase(), e);
    return e;
};
FakeDir.prototype.getDirectoryHandle = async function (name, opts) {
    var e = this.entries.get(name.toLowerCase());
    if (e) { if (e.kind !== "directory") throw new Error("TypeMismatchError"); return e; }
    if (!(opts && opts.create)) throw new Error("NotFoundError");
    e = new FakeDir(name, this);
    this.entries.set(name.toLowerCase(), e);
    return e;
};
FakeDir.prototype.removeEntry = async function (name) {
    var e = this.entries.get(name.toLowerCase());
    if (!e) throw new Error("NotFoundError");
    if (e.kind === "directory" && e.entries.size) throw new Error("InvalidModificationError");
    this.entries.delete(name.toLowerCase());
};
FakeDir.prototype.add = function (name, data) {
    var e = data === undefined ? new FakeDir(name, this) : new FakeFile(name, data, this);
    this.entries.set(name.toLowerCase(), e);
    return e;
};
function tree(dir) {
    var out = {};
    Array.from(dir.entries.values()).sort(function (a, b) { return a.name < b.name ? -1 : 1; })
        .forEach(function (e) { out[e.name] = e.kind === "file" ? e.data : tree(e); });
    return out;
}
function bytes(b64) { var b = Buffer.from(b64, "base64"); return b.buffer.slice(b.byteOffset, b.byteOffset + b.length); }
function finderOutput(rows) {
    var out = new Float32Array(8400 * 85);
    Object.keys(rows).forEach(function (i) { rows[i].forEach(function (v, j) { out[i * 85 + j] = v; }); });
    return out;
}
%(script)s
var PID = window.BirdLensPhotoId;
(async function () { %(scenario)s }()).then(function (out) {
    process.stdout.write(JSON.stringify(out === undefined ? null : out));
}).catch(function (e) { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
"""

DUVALL = (47.742, -121.985)


def jpeg(exif=None, size=(64, 48)) -> str:
    buffer = io.BytesIO()
    image = Image.new("RGB", size, (80, 120, 60))
    if exif is None:
        image.save(buffer, "JPEG")
    else:
        image.save(buffer, "JPEG", exif=exif)
    return base64.b64encode(buffer.getvalue()).decode()


def dms(value):
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    return (float(d), float(m), round(((value - d) * 60 - m) * 60, 3))


def exif_with(taken=None, changed=None, lat=None, lon=None, orientation=None) -> Image.Exif:
    exif = Image.Exif()
    if changed:
        exif[0x0132] = changed
    if orientation:
        exif[0x0112] = orientation
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken
    if lat is not None:
        gps = exif.get_ifd(0x8825)
        gps[1], gps[2] = ("N" if lat >= 0 else "S"), dms(lat)
        gps[3], gps[4] = ("E" if lon >= 0 else "W"), dms(lon)
    return exif


class CoreScriptTestCase(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        html = render_to_string("partials/photo_id_core.html")
        cls.script, = inline_scripts(html)

    def run_js(self, scenario):
        node = shutil.which("node")
        if not node:
            if os.environ.get("CI"):
                self.fail("Node.js is required in CI to check Photo ID's browser code.")
            self.skipTest("Node.js isn't installed, so Photo ID's browser code can't be checked.")
        source = HARNESS % {"script": self.script, "scenario": scenario}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "photo_id.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(source)
            result = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class ExifTests(CoreScriptTestCase):
    def read(self, b64):
        return self.run_js(f"return PID.readExif(bytes({json.dumps(b64)}));")

    def test_the_day_and_place_a_camera_saved(self):
        out = self.read(jpeg(exif_with(taken="2026:05:14 07:31:02", lat=DUVALL[0], lon=DUVALL[1])))
        self.assertEqual(out["date"], "2026-05-14")
        self.assertAlmostEqual(out["lat"], DUVALL[0], places=4)
        self.assertAlmostEqual(out["lon"], DUVALL[1], places=4)
        self.assertEqual(out["orientation"], 1)

    def test_south_and_east_and_a_turned_photo(self):
        out = self.read(jpeg(exif_with(taken="2025:01:02 10:00:00", lat=-33.86, lon=151.21, orientation=6)))
        self.assertAlmostEqual(out["lat"], -33.86, places=4)
        self.assertAlmostEqual(out["lon"], 151.21, places=4)
        self.assertEqual(out["orientation"], 6)

    def test_the_day_it_was_changed_when_the_day_taken_is_missing(self):
        out = self.read(jpeg(exif_with(changed="2024:08:30 18:00:00")))
        self.assertEqual(out, {"date": "2024-08-30", "lat": None, "lon": None, "orientation": 1})

    def test_a_blank_day_and_a_place_at_zero_are_no_day_and_no_place(self):
        out = self.read(jpeg(exif_with(taken="0000:00:00 00:00:00", lat=0.0, lon=0.0)))
        self.assertEqual((out["date"], out["lat"], out["lon"]), (None, None, None))

    def test_no_exif_or_not_a_jpeg_is_nothing(self):
        self.assertIsNone(self.read(jpeg()))
        png = io.BytesIO()
        Image.new("RGB", (4, 4)).save(png, "PNG")
        self.assertIsNone(self.read(base64.b64encode(png.getvalue()).decode()))

    def test_a_broken_exif_block_is_nothing_not_an_error(self):
        whole = base64.b64decode(jpeg(exif_with(taken="2026:05:14 07:31:02", lat=DUVALL[0], lon=DUVALL[1])))
        start = whole.index(b"Exif\x00\x00")
        broken = bytearray(whole)
        broken[start + 10:start + 14] = b"\xff\xff\xff\x7f"   # the first IFD's offset points far past the end
        self.assertIsNone(self.read(base64.b64encode(bytes(broken)).decode()))
        cut = self.read(base64.b64encode(whole[:start + 20]).decode())   # cut off part way
        self.assertIsNone(cut and (cut["date"] or cut["lat"]))


class FramingTests(CoreScriptTestCase):
    def test_places_are_rounded_to_about_10_km(self):
        self.assertEqual(self.run_js("return PID.roundPlace(47.742, -121.985);"), {"lat": 47.7, "lon": -122.0})

    def test_the_finders_copy_fits_640_pixels(self):
        out = self.run_js("""
            var c = PID.finderCopy("bitmap", 4000, 3000);
            return {fit: PID.letterbox(4000, 3000), small: PID.letterbox(300, 200), width: c.width, height: c.height,
                    calls: c.calls};
        """)
        self.assertEqual(out["fit"], {"scale": 0.16, "width": 640, "height": 480})
        self.assertEqual((out["small"]["width"], out["small"]["height"]), (640, 427))
        self.assertEqual((out["width"], out["height"]), (640, 480))
        self.assertEqual(out["calls"], [["drawImage", 0, 0, 640, 480]])

    def test_the_square_the_model_sees(self):
        out = self.run_js("""
            return {
                middle: PID.cropSquare(null, 400, 300),
                bird: PID.cropSquare([100, 100, 140, 120], 400, 300),
                edge: PID.cropSquare([0, 0, 40, 20], 400, 300),
                big: PID.cropSquare([0, 0, 400, 300], 400, 300),
            };
        """)
        self.assertEqual(out["middle"], {"x": 50, "y": 0, "side": 300})
        self.assertEqual(out["bird"], {"x": 94, "y": 84, "side": 52})   # 1.3 times the box, around it
        self.assertEqual(out["edge"], {"x": 0, "y": 0, "side": 52})     # kept inside the photo
        self.assertEqual(out["big"], {"x": 0, "y": -50, "side": 400})   # taller than the photo: it sits in the middle

    def test_beyond_the_photos_edge_the_square_is_black(self):
        out = self.run_js("""var c = PID.frameSquare("bitmap", [0, 0, 400, 300], 400, 300);
                             return {size: [c.width, c.height], fill: c.calls[0], draw: c.calls[1]};""")
        self.assertEqual(out["size"], [224, 224])
        self.assertEqual(out["fill"], ["fillRect", 0, 0, 224, 224, "#000"])
        self.assertEqual(out["draw"][0], "drawImage")
        for got, want in zip(out["draw"][1:], [0, 0, 400, 300, 0, 28, 224, 168]):   # the photo, 28 px down
            self.assertAlmostEqual(got, want, places=6)

    def test_boxes_as_shares_rounded_as_the_server_rounds_them(self):
        out = self.run_js("""return {share: PID.shareBox([68, 154, 100, 170], 400, 300),
                                     clamped: PID.shareBox([-5, 10, 500, 310], 400, 300),
                                     photo: PID.photoBox([0.25, 0.5, 0.75, 1], 4000, 3000)};""")
        self.assertEqual(out["share"], [0.17, 0.5133, 0.25, 0.5667])
        self.assertEqual(out["clamped"], [0, 0.0333, 1, 1])
        self.assertEqual(out["photo"], [1000, 1500, 3000, 3000])

    def test_a_bird_is_framed_only_when_the_finder_is_sure_enough(self):
        out = self.run_js("""return [PID.pickBird([{score: 0.29}]), PID.pickBird([{score: 0.3}, {score: 0.9}]),
                                     PID.pickBird([]), PID.pickBird(null)];""")
        self.assertEqual(out, [None, {"score": 0.3}, None, None])

    def test_pixels_for_the_bird_id_model(self):
        out = self.run_js("""
            var rgba = new Uint8ClampedArray(224 * 224 * 4).fill(128);
            rgba.set([255, 0, 10, 255], 0);
            var x = PID.modelInput(rgba), n = 224 * 224;
            return [x.length, x[0], x[n], x[2 * n], x[5]];
        """)
        self.assertEqual(out[0], 3 * 224 * 224)
        self.assertAlmostEqual(out[1], (1 - 0.48145466) / 0.26862954, places=5)
        self.assertAlmostEqual(out[2], (0 - 0.4578275) / 0.26130258, places=5)
        self.assertAlmostEqual(out[3], (10 / 255 - 0.40821073) / 0.27577711, places=5)
        self.assertAlmostEqual(out[4], (128 / 255 - 0.48145466) / 0.26862954, places=5)

    def test_pixels_for_the_finder_top_left_on_grey_in_blue_green_red(self):
        out = self.run_js("""
            var rgba = new Uint8ClampedArray(3 * 2 * 4);
            for (var i = 0; i < 6; i++) rgba.set([200, 100, 50 + i, 255], i * 4);
            var x = PID.detectorInput(rgba, 3, 2), n = 640 * 640;
            return {length: x.length, first: [x[0], x[n], x[2 * n]], last: x[640 + 2], right: x[3], below: x[2 * 640]};
        """)
        self.assertEqual(out["length"], 3 * 640 * 640)
        self.assertEqual(out["first"], [50, 100, 200])
        self.assertEqual(out["last"], 55)      # x 2, y 1: the sixth pixel's blue
        self.assertEqual(out["right"], 114)
        self.assertEqual(out["below"], 114)


class FinderTests(CoreScriptTestCase):
    def test_birds_are_read_as_the_server_reads_them(self):
        out = self.run_js(f"""var out = finderOutput({json.dumps({str(k): v for k, v in FINDER_ROWS.items()})});
                              return {{one: PID.findBirds(out, 1), half: PID.findBirds(out, 0.5), sure: PID.findBirds(out, 1, 0.8)}};""")
        self.assertEqual(len(out["one"]), len(FINDER_BIRDS))
        for got, want in zip(out["one"], FINDER_BIRDS):
            self.assertAlmostEqual(got["score"], want["score"], places=5)
            for a, b in zip(got["box"], want["box"]):
                self.assertAlmostEqual(a, b, places=3)
        self.assertAlmostEqual(out["half"][0]["box"][2], 200, places=3)
        self.assertEqual(out["sure"], [])


class FilesAndNamesTests(CoreScriptTestCase):
    def test_raw_files_and_edit_settings_go_with_their_photo(self):
        out = self.run_js("""return PID.planFiles(["IMG_1.JPG", "IMG_1.CR3", "img_1.xmp", "IMG_2.jpeg", "IMG_3.NEF",
                                                   "notes.txt", "IMG_4.png", "IMG_4.dng", "clip.mp4"]);""")
        self.assertEqual(out["photos"], [
            {"name": "IMG_1.JPG", "sidecars": ["IMG_1.CR3", "img_1.xmp"]},
            {"name": "IMG_2.jpeg", "sidecars": []},
            {"name": "IMG_4.png", "sidecars": ["IMG_4.dng"]},
        ])
        self.assertEqual(out["others"], ["IMG_3.NEF", "clip.mp4", "notes.txt"])   # a raw file alone stays put

    def test_folder_names_any_computer_accepts(self):
        out = self.run_js("""return ["Bald Eagle", 'Greater/Lesser: "Yellowlegs"?', "Trailing. . ", "CON", "nul.txt",
                                     "", "x".repeat(119) + " .tail"].map(PID.folderName);""")
        self.assertEqual(out[:6], ["Bald Eagle", "Greater Lesser Yellowlegs", "Trailing", "CON bird", "nul.txt bird",
                                   "Unnamed bird"])
        self.assertEqual(out[6], "x" * 119)   # cut to 120, then no space or dot at the end

    def test_a_taken_name_gets_a_number(self):
        out = self.run_js("""
            var taken = new Set(["a.jpg", "a (2).jpg", "readme"]);
            return [PID.freeName("a.jpg", taken), PID.freeName("A.JPG", new Set(["a.jpg"])),
                    PID.freeName("b.jpg", taken), PID.freeName("README", taken), PID.freeName(".hidden", new Set([".hidden"]))];
        """)
        self.assertEqual(out, ["a (3).jpg", "A (2).JPG", "b.jpg", "README (2)", ".hidden (2)"])

    def test_review_groups_biggest_first_then_unsure_then_no_bird(self):
        out = self.run_js("""
            var eagle = {common: "Bald Eagle", sci: "Haliaeetus leucocephalus"}, crow = {common: "American Crow", sci: "Corvus brachyrhynchos"};
            var items = [{choice: crow}, {choice: eagle}, {choice: null, verdict: "unsure"}, {choice: eagle},
                         {choice: null, verdict: "none"}, {choice: eagle, verdict: "none"}];
            return PID.groups(items).map(function (g) { return [g.key, g.label, g.items.length]; });
        """)
        self.assertEqual(out, [["Haliaeetus leucocephalus", "Bald Eagle", 3], ["Corvus brachyrhynchos", "American Crow", 1],
                               ["unsure", "Unsure", 1], ["none", "No bird found", 1]])


SHOOT = """
    var shoot = new FakeDir("Shoot");
    function photo(name, data) { return {name: name, handle: shoot.add(name, data)}; }
    var downy = {common: "Downy Woodpecker", sci: "Dryobates pubescens"};
    var eagle = {common: "Bald Eagle", sci: "Haliaeetus leucocephalus"};
    var library = shoot.add("Haliaeetus leucocephalus");   // a folder already there, by scientific name
    library.add("IMG_2.JPG", "bb");                       // the same photo, sorted before
    library.add("IMG_4.JPG", "zzzz");                     // a different photo of the same name
    var items = [
        {photo: photo("IMG_1.JPG", "aaaa"), sidecars: [photo("IMG_1.CR3", "rawraw")], choice: downy, confidence: 0.91},
        {photo: photo("IMG_2.JPG", "bb"), sidecars: [], choice: eagle, confidence: 0.88},
        {photo: photo("IMG_3.JPG", "cccc"), sidecars: [], choice: downy, confidence: 0.5},
        {photo: photo("IMG_4.JPG", "dd"), sidecars: [], choice: eagle, confidence: 0.75},
    ];
    var progress = [];
    var opts = {source: shoot, dest: shoot, items: items, mode: MODE,
                onProgress: function (done, total) { progress.push(done + "/" + total); }};
    var result = await PID.sortPhotos(opts);
    var after = tree(shoot);
    var log = result.log.map(function (r) { return [r.file, r.action, r.folder, r.name]; });
    var undo = await PID.undoSort(opts, result);
    return {after: after, log: log, progress: progress, created: result.created.map(function (d) { return d.name; }),
            undo: undo, undone: tree(shoot)};
"""

BEFORE = {
    "Haliaeetus leucocephalus": {"IMG_2.JPG": "bb", "IMG_4.JPG": "zzzz"},
    "IMG_1.CR3": "rawraw", "IMG_1.JPG": "aaaa", "IMG_2.JPG": "bb", "IMG_3.JPG": "cccc", "IMG_4.JPG": "dd",
}
SORTED_LOG = [
    ["IMG_1.JPG", "{done}", "Downy Woodpecker", "IMG_1.JPG"],
    ["IMG_1.CR3", "{done}", "Downy Woodpecker", "IMG_1.CR3"],
    ["IMG_2.JPG", "already there", "Haliaeetus leucocephalus", "IMG_2.JPG"],
    ["IMG_3.JPG", "{done}", "Downy Woodpecker", "IMG_3.JPG"],
    ["IMG_4.JPG", "{done}", "Haliaeetus leucocephalus", "IMG_4 (2).JPG"],
]


def expected_log(done):
    return [[cell.replace("{done}", done) for cell in row] for row in SORTED_LOG]


class SortingTests(CoreScriptTestCase):
    def sort(self, mode, movable=True):
        return self.run_js(f"MOVABLE = {json.dumps(movable)}; var MODE = {json.dumps(mode)};" + SHOOT)

    def test_copying_leaves_the_photos_and_never_overwrites(self):
        out = self.sort("copy")
        self.assertEqual(out["log"], expected_log("copied"))
        self.assertEqual(out["after"], {
            **BEFORE,
            "Downy Woodpecker": {"IMG_1.CR3": "rawraw", "IMG_1.JPG": "aaaa", "IMG_3.JPG": "cccc"},
            "Haliaeetus leucocephalus": {"IMG_2.JPG": "bb", "IMG_4 (2).JPG": "dd", "IMG_4.JPG": "zzzz"},
        })
        self.assertEqual(out["created"], ["Downy Woodpecker"])
        self.assertEqual(out["progress"], ["1/4", "2/4", "3/4", "4/4"])

    def test_undoing_a_copy_removes_the_copies_and_the_new_folder(self):
        out = self.sort("copy")
        self.assertEqual(out["undo"], {"undone": 4, "failed": []})
        self.assertEqual(out["undone"], BEFORE)

    def test_moving_with_the_browsers_move(self):
        out = self.sort("move")
        self.assertEqual(out["log"], expected_log("moved"))
        self.assertEqual(out["after"], {
            "Downy Woodpecker": {"IMG_1.CR3": "rawraw", "IMG_1.JPG": "aaaa", "IMG_3.JPG": "cccc"},
            "Haliaeetus leucocephalus": {"IMG_2.JPG": "bb", "IMG_4 (2).JPG": "dd", "IMG_4.JPG": "zzzz"},
            "IMG_2.JPG": "bb",   # already in its folder: left where it was
        })
        self.assertEqual(out["undone"], BEFORE)

    def test_moving_without_it_copies_checks_and_removes(self):
        out = self.sort("move", movable=False)
        self.assertEqual(out["log"], expected_log("moved"))
        self.assertNotIn("IMG_1.JPG", out["after"])
        self.assertEqual(out["after"]["Downy Woodpecker"]["IMG_1.JPG"], "aaaa")
        self.assertEqual(out["undone"], BEFORE)

    def test_a_folder_that_cant_be_made_fails_its_photos_and_the_rest_go_on(self):
        out = self.run_js("""
            var shoot = new FakeDir("Shoot");
            shoot.add("Downy Woodpecker", "a file, not a folder");
            var items = [
                {photo: {name: "IMG_1.JPG", handle: shoot.add("IMG_1.JPG", "aaaa")}, sidecars: [],
                 choice: {common: "Downy Woodpecker", sci: "Dryobates pubescens"}, confidence: 0.9},
                {photo: {name: "IMG_2.JPG", handle: shoot.add("IMG_2.JPG", "bb")}, sidecars: [],
                 choice: {common: "Bald Eagle", sci: "Haliaeetus leucocephalus"}, confidence: 0.9},
            ];
            var result = await PID.sortPhotos({source: shoot, dest: shoot, items: items, mode: "copy"});
            return {log: result.log.map(function (r) { return [r.file, r.action, r.error || ""]; }), after: tree(shoot)};
        """)
        self.assertEqual(out["log"][0][:2], ["IMG_1.JPG", "failed"])
        self.assertIn("Couldn't make the folder Downy Woodpecker", out["log"][0][2])
        self.assertEqual(out["log"][1], ["IMG_2.JPG", "copied", ""])
        self.assertEqual(out["after"]["Bald Eagle"], {"IMG_2.JPG": "bb"})
        self.assertEqual(out["after"]["IMG_1.JPG"], "aaaa")

    def test_the_sort_log(self):
        out = self.run_js("""
            var rows = [{file: "IMG_1.JPG", action: "copied", bird: 'Hairy, "Woody"', scientific: "Leuconotopicus villosus",
                         confidence: 0.873, folder: "Hairy Woodpecker", name: "IMG_1.JPG"},
                        {file: "IMG_2.JPG", action: "failed", bird: "Bald Eagle", scientific: "Haliaeetus leucocephalus",
                         confidence: null, folder: "Bald Eagle", name: "IMG_2.JPG"}];
            return [PID.logCsv(rows, "2026-12-11 10:00", true), PID.logCsv(rows.slice(1), "2026-12-11 10:05", false)];
        """)
        self.assertEqual(out[0], 'When,Photo,Action,Bird,Scientific name,Confidence,Folder,Saved as\r\n'
                                 '2026-12-11 10:00,IMG_1.JPG,copied,"Hairy, ""Woody""",Leuconotopicus villosus,87%,'
                                 'Hairy Woodpecker,IMG_1.JPG\r\n'
                                 '2026-12-11 10:00,IMG_2.JPG,failed,Bald Eagle,Haliaeetus leucocephalus,,Bald Eagle,IMG_2.JPG\r\n')
        self.assertEqual(out[1], "2026-12-11 10:05,IMG_2.JPG,failed,Bald Eagle,Haliaeetus leucocephalus,,Bald Eagle,"
                                 "IMG_2.JPG\r\n")
