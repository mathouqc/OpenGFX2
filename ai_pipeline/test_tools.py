#!/usr/bin/env python3
"""Tests of the sprite tools: each known defect must be found, and an approval must end when the pixels change.

    python -X utf8 ai_pipeline/test_tools.py      (after a build; writes only to a temporary folder)
"""
import base64
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "ai_pipeline")]
import batch as batch_tool  # noqa: E402
import check_sprites  # noqa: E402
from ai_pipeline import cargo, qa  # noqa: E402

LORRY = "ogfx21_base:baseset/nml/base/base-3092-road-vehicles.pnml:spr3492"


class PlacingTest(unittest.TestCase):
    def setUp(self):
        self.small_cell = np.full((20, 30, 3), (0, 0, 255), np.uint8)
        self.small_cell[8:18, 2:28] = (90, 90, 90)

    def vehicle(self, posts: int) -> np.ndarray:
        picture = np.zeros((100 + posts, 260, 4), np.uint8)
        picture[posts:] = (90, 90, 90, 255)
        picture[:posts, 100:110] = (200, 200, 200, 255)
        return picture

    def outline(self, posts: int) -> tuple:
        vehicle = self.vehicle(posts)
        cell = batch_tool.place(vehicle, self.small_cell, batch_tool.height_correction(self.vehicle(0), self.small_cell), False)
        return batch_tool.ingest_turnaround.tight_bbox((cell != (0, 0, 255)).any(2))

    def test_posts_do_not_shrink_the_vehicle(self):
        for posts in (0, 30, 60):
            left, _, right, bottom = self.outline(posts)
            self.assertEqual((left, right, bottom), (8, 112, 72), f"posts of {posts} pixels")

    def test_height_is_corrected_by_ten_percent_at_most(self):
        self.assertAlmostEqual(batch_tool.height_correction(np.zeros((300, 260, 4)), self.small_cell), 0.9)
        self.assertAlmostEqual(batch_tool.height_correction(np.zeros((50, 260, 4)), self.small_cell), 1.1)


class MaskTest(unittest.TestCase):
    def test_paint_recolours_but_glass_and_steel_do_not(self):
        colours = {(42, 91, 184): True, (130, 185, 235): True, (20, 45, 95): True, (70, 74, 84): False, (190, 196, 205): False, (0, 0, 255): False}
        cell = np.array([list(colours)], np.uint8)
        mask = batch_tool.company_mask(cell)[0]
        self.assertEqual([index == batch_tool.COMPANY_INDEX for index in mask], list(colours.values()))


    def test_blue_stays_blue_where_nothing_recolours(self):
        paper = np.full((4, 4, 3), (42, 91, 184), np.uint8)
        self.assertTrue((batch_tool.company_mask(paper) == batch_tool.COMPANY_INDEX).all())
        self.assertFalse((batch_tool.company_mask(paper, company=False) == batch_tool.COMPANY_INDEX).any())


class KeepBlueTest(unittest.TestCase):
    def setUp(self):
        self.mask = np.zeros((40, 40), np.uint8)
        self.mask[2:8, 2:8] = self.mask[20:26, 10:36] = batch_tool.COMPANY_INDEX

    def test_a_point_takes_the_whole_part_and_nothing_else(self):
        self.assertTrue(batch_tool.unpaint(self.mask, [4, 4]))
        self.assertEqual((self.mask > 0).sum(), 6 * 26)

    def test_a_rectangle_cuts_a_part(self):
        self.assertTrue(batch_tool.unpaint(self.mask, [8, 18, 6, 10]))
        self.assertEqual((self.mask > 0).sum(), 6 * 6 + 6 * 22)

    def test_a_wrong_place_is_reported(self):
        self.assertFalse(batch_tool.unpaint(self.mask, [30, 5]))

    def test_free_blue_never_gets_a_company_colour(self):
        cell = np.full((4, 4, 3), (40, 100, 180), np.uint8)
        mask = np.zeros((4, 4), np.uint8)
        batch_tool.keep_off_company_colour(cell, mask)
        self.assertTrue((mask > 0).all())
        self.assertFalse((((mask >= 198) & (mask <= 205)) | ((mask >= 80) & (mask <= 87)) | (mask >= 227)).any())


class CorrectionTest(unittest.TestCase):
    def test_green_leftovers_take_the_tint_next_to_them(self):
        cell, mask = np.full((6, 6, 3), (0, 0, 255), np.uint8), np.zeros((6, 6), np.uint8)
        cell[1:5, 1:4], mask[1:5, 1:4] = (40, 90, 180), batch_tool.COMPANY_INDEX
        cell[1:5, 4] = (20, 120, 110)
        batch_tool.without_green(cell, mask, 3)
        self.assertTrue((cell[1:5, 4, 2] > cell[1:5, 4, 1]).all())
        self.assertTrue((mask[1:5, 4] == batch_tool.COMPANY_INDEX).all())
        self.assertTrue((cell[0] == (0, 0, 255)).all())

    def test_the_background_stays_transparent(self):
        random = np.random.default_rng(1)
        cell = random.integers(0, 255, (60, 60, 3)).astype(np.uint8)
        background = random.random((60, 60)) < 0.4
        cell[background] = (0, 0, 255)
        self.assertTrue((np.array(batch_tool.fast_dither.fast_make_8bpp(Image.fromarray(cell), None))[background] == 0).all())


class CargoTest(unittest.TestCase):
    def setUp(self):
        self.empty = np.full((40, 80, 3), (0, 0, 255), np.uint8)
        self.empty[20:36, 4:76] = (130, 60, 40)
        self.empty[14:26, 38:41] = (200, 200, 200)  # a post in front of the cargo
        self.empty_mask = np.zeros((40, 80), np.uint8)
        self.empty_mask[20:36, 60:76] = batch_tool.COMPANY_INDEX
        self.loaded = self.empty.copy()
        self.loaded[8:24, 20:56] = (90, 90, 95)
        self.loaded[14:26, 38:41] = (200, 200, 200)
        self.area = np.zeros((40, 80), bool)
        self.area[12:24, 24:52] = True

    def view(self, loaded: np.ndarray) -> tuple:
        return *cargo.cut_cargo(self.empty, loaded, np.zeros((40, 80), np.uint8), self.area), self.empty

    def test_only_the_cargo_is_kept(self):
        drawing = self.loaded.copy()
        drawing[30:36, 4:76] = (30, 30, 30)  # the drawing has another chassis
        view = self.view(drawing)
        self.assertTrue(view[2][10, 22] and not view[2][20, 39] and not view[2][30:].any())
        self.assertTrue((cargo.put_on(self.empty, self.empty_mask, view)[0] == self.loaded).all())

    def test_a_strip_of_the_vehicle_next_to_the_cargo_is_left_out(self):
        drawing = self.loaded.copy()
        drawing[24:26, 20:70] = (200, 200, 200)  # the drawing has the edge of the deck a little lower
        view = cargo.cut_cargo(self.empty, drawing, np.zeros((40, 80), np.uint8), self.area, [[16, 24, 64, 3]])
        self.assertTrue(view[2][22, 30] and not view[2][25].any() and not view[2][24:26, 58:].any())

    def test_a_drawing_a_little_aside_is_moved_back(self):
        view = self.view(cargo.shifted(self.loaded, 2, -3, (0, 0, 255)))
        self.assertTrue((cargo.put_on(self.empty, self.empty_mask, view)[0] == self.loaded).all())

    def test_a_cargo_that_hides_nearly_all_the_vehicle_stays_in_place(self):
        self.area[:, 8:72] = True  # hardly anything of the vehicle is left outside
        self.loaded[36:38, 74:76] = (130, 60, 40)
        self.assertTrue((self.view(self.loaded)[0] == self.loaded).all())

    def test_a_hole_in_the_cargo_can_be_filled(self):
        self.loaded[20:24, 44:52] = (140, 70, 45)  # nearly the colour of the deck
        nothing = np.zeros((40, 80), np.uint8)
        self.assertFalse(cargo.cut_cargo(self.empty, self.loaded, nothing, self.area)[2][21:23, 46:50].any())
        self.assertTrue(cargo.cut_cargo(self.empty, self.loaded, nothing, self.area, (), [[44, 20, 8, 4]])[2][20:24, 44:52].all())

    def test_a_heap_has_no_holes(self):
        self.loaded[21:23, 30:36] = (118, 50, 35)  # a dark lump, nearly the colour of the wall behind it
        nothing = np.zeros((40, 80), np.uint8)
        self.assertFalse(cargo.cut_cargo(self.empty, self.loaded, nothing, self.area)[2][21:23, 31:35].any())
        found = cargo.cut_cargo(self.empty, self.loaded, nothing, self.area, heap=True)[2]
        self.assertTrue(found[21:23, 30:36].all() and not found[:, :18].any() and not found[28:].any())

    def test_a_correction_of_the_vehicle_reaches_the_loaded_one(self):
        view = self.view(self.loaded)
        self.empty[32:36, 10:16] = (20, 20, 20)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "block.png"
            cargo.save_layer(path, [view])
            view = cargo.load_layer(path, [(80, 40)])[0]
        colours, mask = cargo.put_on(self.empty, self.empty_mask, view)
        self.assertTrue((colours[32:36, 10:16] == 20).all() and (colours[10, 22] == (90, 90, 95)).all())
        self.assertTrue((mask[20:36, 60:76] == batch_tool.COMPANY_INDEX).all())
        self.assertFalse(cargo.moved_away(self.empty, view))
        self.assertTrue(cargo.moved_away(cargo.shifted(self.empty, 6, 0, (0, 0, 255)), view))


class LoadedBlocksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = check_sprites.SpriteCatalog(ROOT / "ai_pipeline/reviews.json")

    def uid(self, block: str) -> str:
        return next(uid for uid, item in self.catalog.items.items() if item["block_id"] == block)

    def test_a_vehicle_changed_alone_is_found(self):
        self.assertEqual(check_sprites.check_load(self.catalog, self.uid("spr3212")), [])
        cells = check_sprites.source_cells

        def with_other_wheels(catalog, uid):
            found = cells(catalog, uid)
            if uid == self.uid("spr3164"):
                found[2][0][52:56, 30:40] = (20, 20, 20)
            return found
        with mock.patch.object(check_sprites, "source_cells", with_other_wheels):
            self.assertIn("sprite 3: not the vehicle of spr3164", check_sprites.check_load(self.catalog, self.uid("spr3212"))[0])


class GuideTest(unittest.TestCase):
    def test_sprites_larger_than_a_cell_are_reduced(self):
        batch = mock.Mock(columns=1, rows=1)
        guide = batch_tool.on_grid(batch, [np.full((300, 700, 3), (90, 90, 90), np.uint8)], (0, 0, 255))
        self.assertEqual(guide.size, (batch_tool.CELL_WIDTH, batch_tool.CELL_HEIGHT))
        self.assertTrue((np.array(guide) == 90).all(2).any())

    def test_the_style_can_come_from_another_batch(self):
        arctic, temperate = batch_tool.Batch("road_lorries_gen3_arctic"), batch_tool.Batch("road_lorries_gen3")
        picture = batch_tool.style_picture(arctic, "arctic_spr3484")
        self.assertTrue(picture.is_file() and picture.is_relative_to(temperate.work) and "spr3484" in picture.name)


class OutlineTest(unittest.TestCase):
    def test_one_pixel_is_allowed_but_not_three(self):
        """A post two pixels wide: moved by one pixel of the 1x it overlaps by a third only, and is still right."""
        post = np.zeros((80, 80), bool)
        post[8:72, 36:44] = True
        for pixels, right in ((1, True), (3, False)):
            sprite = mock.Mock(solid=np.roll(post, pixels * 4, 1), old_solid=post[::4, ::4])
            self.assertEqual(check_sprites.stray_share(sprite) <= check_sprites.STRAY_SHARE, right)

    def test_only_a_hole_inside_counts(self):
        empty = np.ones((9, 9), bool)
        empty[2:7, 2:7] = False
        empty[4, 4] = True
        self.assertEqual(np.argwhere(check_sprites.enclosed(empty)).tolist(), [[4, 4]])


class WiringTest(unittest.TestCase):
    def test_zoom_is_found_wherever_the_template_has_it(self):
        batch = batch_tool.Batch("road_lorries_gen3")
        batch.base_line = lambda block: ("", "", " template_house_1x1(0,150, 1, 74)\n template_house_1x1(0, 75, 1, 74) // roof ")
        self.assertEqual(batch.enlarged_body("house"), "\n\ttemplate_house_1x1(0, 150, 4, 74)\n\ttemplate_house_1x1(0, 75, 4, 74)\n")

    def test_lines_are_those_of_the_approved_blocks(self):
        """Take the 4x lines of an approved block away: `wire` must write the very same ones."""
        batch = batch_tool.Batch("road_lorries_gen3")
        original = batch.source.read_bytes()
        kept = [line for line in original.splitlines(keepends=True) if b"alternative_sprites(spr3492," not in line]
        with tempfile.TemporaryDirectory() as folder:
            batch.source = Path(folder) / "blocks.pnml"
            batch.source.write_bytes(b"".join(kept))
            batch_tool.wire(batch, ["spr3492"])
            self.assertEqual(batch.source.read_bytes(), original)


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.catalog = check_sprites.SpriteCatalog(Path(cls.folder.name) / "reviews.json")
        cls.sprites = [check_sprites.Sprite(cls.catalog, LORRY, number) for number in range(8)]

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def kinds(self, sprite) -> set:
        return {kind for kind, _ in check_sprites.check_sprite(sprite)}

    def test_good_sprites_pass(self):
        for sprite in self.sprites:
            self.assertEqual(self.kinds(sprite), set())

    def test_each_defect_is_found(self):
        def changed(**values):
            sprite = copy.copy(self.sprites[2])
            for name, value in values.items():
                setattr(sprite, name, value)
            return self.kinds(sprite)

        sprite = self.sprites[2]
        nothing = np.zeros_like(sprite.solid)
        self.assertIn("empty", changed(solid=nothing))
        narrow = sprite.solid.copy()
        narrow[:, :20] = False
        self.assertIn("size", changed(solid=narrow))
        self.assertIn("outline", changed(overlap=0.7))
        leak = sprite.indices.copy()
        leak[np.nonzero(sprite.solid)[0][:60], np.nonzero(sprite.solid)[1][:60]] = 82
        self.assertNotIn("second", changed(indices=leak))
        with_leak = copy.copy(sprite)
        with_leak.indices = leak
        self.assertIn("second", {kind for kind, _ in check_sprites.check_sprite(with_leak, "Stations, Depots & Airports")})
        self.assertIn("company", changed(indices=np.where(sprite.solid, 5, 0)))
        ones = np.ones((4, 4), bool)
        self.assertIn("enlarged", changed(solid=np.kron(sprite.old_solid, ones), colours=np.kron(sprite.old_colours, ones[..., None])))

    def test_swapped_views_are_found(self):
        self.assertNotIn("direction", check_sprites.check_block(self.catalog, LORRY)[1])
        swapped = copy.deepcopy(self.catalog.items[LORRY])
        boxes = swapped["boxes_4x"]
        boxes[3], boxes[7] = boxes[7], boxes[3]
        with mock.patch.dict(self.catalog.items, {LORRY: swapped}):
            self.assertIn("direction", check_sprites.check_block(self.catalog, LORRY)[1])

    def test_an_approval_ends_when_the_pixels_change(self):
        image = self.catalog.image_of(LORRY)
        neighbour = LORRY.replace("spr3492", "spr3508")
        self.assertNotEqual(image, self.catalog.image_of(neighbour))
        for status, after in (("approved", "pending"), ("rejected", "rejected")):
            self.catalog.set_review(LORRY, {"status": status, "image": image})
            self.assertEqual(self.catalog.review_of(LORRY), ({"status": status, "image": image}, False))
            self.catalog.set_review(LORRY, {"status": status, "image": "0" * 16})
            review, changed = self.catalog.review_of(LORRY)
            self.assertEqual((review["status"], changed), (after, True))
            with mock.patch.dict(self.catalog.items[LORRY], changed_in_branch=False):  # work on another batch must not hide it
                self.assertTrue(self.catalog.to_look_at(LORRY))

    def test_a_corrected_block_put_back_to_review_is_shown(self):
        with mock.patch.dict(self.catalog.items[LORRY], changed_in_branch=False):
            for status, shown in (("pending", True), ("approved", False)):
                self.catalog.set_review(LORRY, {"status": status, "image": self.catalog.image_of(LORRY)})
                self.assertEqual(self.catalog.to_look_at(LORRY), shown)

    def test_a_block_put_back_without_a_note_stays_in_the_list(self):
        nothing_said = {"status": "pending", "tags": [], "note": ""}
        with mock.patch.dict(self.catalog.items[LORRY], changed_in_branch=False):
            self.catalog.set_review(LORRY, {"status": "approved", "image": self.catalog.image_of(LORRY)})
            self.catalog.record_decision(LORRY, nothing_said)
            self.assertTrue(self.catalog.to_look_at(LORRY))
            self.catalog.set_review(LORRY, None)
            self.catalog.record_decision(LORRY, nothing_said)  # never reviewed: nothing to remember
            self.assertFalse(self.catalog.to_look_at(LORRY))

    def test_only_the_changed_block_loses_its_approval(self):
        before = {block: self.catalog.image_of(LORRY.replace("spr3492", block)) for block in ("spr3492", "spr3508")}
        sheet = check_sprites.source_sheet(self.catalog.items[LORRY]["hd_png"])
        real = self.catalog._open_image_cached
        box = self.catalog.items[LORRY]["boxes_4x"][0]

        def repainted(name):
            picture = real(name)
            if name == sheet:
                picture = picture.copy()
                picture.putpixel((box["x"] + 9, box["y"] + 60), (1, 2, 3))
            return picture

        with mock.patch.object(self.catalog, "_open_image_cached", repainted), mock.patch.dict(self.catalog.fingerprints, clear=True):
            self.assertNotEqual(self.catalog.image_of(LORRY), before["spr3492"])
            self.assertEqual(self.catalog.image_of(LORRY.replace("spr3492", "spr3508")), before["spr3508"])

    def test_a_first_mask_matters_only_where_it_says_something(self):
        sheet = check_sprites.source_sheet(self.catalog.items[LORRY]["hd_png"])
        box = self.catalog.items[LORRY]["boxes_4x"][0]
        real = self.catalog._open_image_cached
        with mock.patch.object(self.catalog, "_sheets_to_fingerprint", lambda uid: [sheet]), mock.patch.dict(self.catalog.fingerprints, clear=True):
            approved = self.catalog.image_of(LORRY)
        for painted in (False, True):
            mask = Image.new("RGB", real(sheet).size, (0, 0, 255))
            if painted:
                mask.putpixel((box["x"] + 9, box["y"] + 60), (32, 68, 112))
            opened = lambda name: mask if name.endswith("_palmask.png") else real(name)
            with mock.patch.object(self.catalog, "_open_image_cached", opened), mock.patch.dict(self.catalog.fingerprints, clear=True):
                self.assertEqual(self.catalog.is_image_of(LORRY, approved), not painted)

    def test_a_mask_over_true_colours_only_animates_its_pixels(self):
        uid = next(name for name in self.catalog.items if name.endswith(":spr708"))
        self.assertEqual(self.catalog.items[uid]["mode"], "bt32bpp")
        payload = self.catalog.get_sprite_payload(uid, 0)
        self.assertTrue(payload["diagnostics"]["hd_has_anim"])
        overlay = np.frombuffer(base64.b64decode(payload["hd_overlay_idx_b64"]), np.uint8)
        self.assertEqual(overlay.size, payload["hd_w"] * payload["hd_h"])
        self.assertIn(0, overlay)
        self.assertNotIn("animated", check_sprites.check_block(self.catalog, uid)[1])


class QaTest(unittest.TestCase):
    def test_every_block_needs_a_readable_answer(self):
        good = {"case_01": [], "case_02": [{"view": None, "kind": "wheels", "what": "cut off"}]}
        self.assertEqual(qa.wrong_answers(["case_01", "case_02"], good), [])
        self.assertEqual(len(qa.wrong_answers(["case_01", "case_03"], good)), 1)
        self.assertEqual(len(qa.wrong_answers(["case_01"], {"case_01": [{"view": 1, "kind": "ugly", "what": "ugly"}]})), 1)

    def test_a_defect_is_found_in_its_view_only(self):
        defect = {"views": [2], "kinds": ["wheels"], "note": ""}
        self.assertTrue(qa.is_found(defect, [(2, "wheels", "")]))
        self.assertTrue(qa.is_found(defect, [(None, "wheels", "")]))
        self.assertFalse(qa.is_found(defect, [(1, "wheels", ""), (2, "edges", "")]))

    def test_the_parts_of_an_exam_cover_it_once(self):
        cases = {f"case{number}": {} for number in range(10)}
        shares = [list(qa.exam_names(cases, 3, f"{part}/3").values()) for part in (1, 2, 3)]
        self.assertEqual(sorted(sum(shares, [])), sorted(cases))

    def test_a_rejected_block_is_kept_as_a_case(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            catalog = check_sprites.SpriteCatalog(folder / "reviews.json")
            review = {"status": "rejected", "tags": ["recolour"], "note": "Red windows", "sprite_idx": 2, "image": catalog.image_of(LORRY)}
            qa.remember_review(catalog, LORRY, review, folder / "cases")
            (name, facts), = qa.load_cases(folder / "cases").items()
            self.assertEqual(facts["defects"], [{"views": [3], "kinds": ["company"], "note": "Red windows"}])
            stored, live = qa.case_sprites(name, facts, catalog.palette_rgb, folder / "cases")[2], check_sprites.Sprite(catalog, LORRY, 2)
            self.assertTrue(np.array_equal(stored.solid, live.solid))
            self.assertTrue(np.array_equal(stored.colours[stored.solid], live.colours[live.solid]))
            self.assertAlmostEqual(stored.overlap, live.overlap, 2)
            qa.remember_review(catalog, LORRY, {**review, "status": "approved"}, folder / "cases")
            kept = qa.load_cases(folder / "cases")[name]
            self.assertFalse(kept["counted"])
            self.assertEqual(kept["defects"], facts["defects"])
            self.assertTrue((folder / "cases" / f"{name}.npz").is_file())


if __name__ == "__main__":
    unittest.main()
