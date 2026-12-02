import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZipFile

from folioimpose.imposition import KeepRange, PlanningConflict, Stock, plan
from folioimpose.job import Job
from folioimpose.manuscript import Page, read_pages
from folioimpose.output import export_job, preflight
from folioimpose.proofs import fingerprint

SAMPLES = Path(__file__).resolve().parent.parent / "samples"


def page_material(name):
    return Page.read(json.loads((SAMPLES / name).read_text(encoding="utf-8")))


def make_pages(count, width=135, height=200, id_prefix="p"):
    return read_pages([
        {
            "id": f"{id_prefix}{index:02d}", "revision": "r1", "title": f"Page {index}",
            "lines": [f"Body line for page {index}"], "width": width, "height": height,
        }
        for index in range(1, count + 1)
    ])


def sheet_pages(sheet, side):
    return tuple(p.slot.number if p.slot.page else None for p in getattr(sheet, side))


class PressWorkflow(unittest.TestCase):
    def setUp(self):
        self.job = Job.read(SAMPLES / "field-notes.json")

    def sign_all(self):
        return [self.job.sign(n, f"Proofreader {n}") for n in (1, 2)]

    def test_booklet_side_assignments_and_tail_padding(self):
        outer, inner = self.job.layout[0].sheets
        expected = ((8, 1), (2, 7), (6, 3), (4, 5))
        actual = tuple(sheet_pages(sheet, side) for sheet in (outer, inner) for side in ("front", "back"))
        self.assertEqual(actual, expected)
        tail_outer, tail_inner = self.job.layout[1].sheets
        self.assertEqual(sheet_pages(tail_outer, "front"), (None, 9))
        self.assertEqual(sheet_pages(tail_outer, "back"), (10, None))
        self.assertEqual(sheet_pages(tail_inner, "front"), (None, 11))
        self.assertEqual(sheet_pages(tail_inner, "back"), (None, None))
        self.assertEqual([s.binding for s in self.job.layout[1].slots], list(range(1, 9)))

    def test_alternate_device_turn_rotates_only_back_side(self):
        self.sign_all()
        self.job.configure(Stock("Mill B", 425, 301, 12, "short"), 8)
        outer = self.job.layout[0].sheets[0]
        self.assertEqual(sheet_pages(outer, "front"), (8, 1))
        self.assertEqual(sheet_pages(outer, "back"), (7, 2))
        self.assertEqual([p.rotation for p in (*outer.front, *outer.back)], [0, 0, 180, 180])
        self.assertEqual(len(preflight(self.job)), 2)

    def test_substitution_preserves_placement_and_requires_fresh_signature(self):
        prior = self.sign_all()
        replacement = page_material("tide-window-r2.json")
        original = self.job.pages[2]
        self.job.replace_page("p03", replacement)
        inner_right = self.job.layout[0].sheets[1].front[1]
        self.assertEqual((inner_right.slot.number, inner_right.slot.page), (3, replacement))
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual(self.job.approval_for(self.job.layout[1]), prior[1])
        self.assertEqual(prior[0].signature.slots[2].page, original)
        self.job.replace_page("p03", original)
        self.assertEqual(fingerprint(self.job.layout[0]), prior[0].digest)
        self.assertIsNone(self.job.approval_for(self.job.layout[0]))
        self.assertEqual([finding.signature for finding in preflight(self.job)], [1])

    def test_oversize_page_blocks_sign_and_export_without_overwriting(self):
        self.sign_all()
        self.job.replace_page("p03", page_material("wide-tide-map-r3.json"))
        self.assertTrue(any("Sheet 2 front right" in issue.message for issue in preflight(self.job)))
        with self.assertRaisesRegex(ValueError, "trim"):
            self.job.sign(1, "Proofreader")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "press.zip"
            target.write_bytes(b"previous package")
            with self.assertRaisesRegex(ValueError, "page 3"):
                export_job(self.job, target)
            self.assertEqual(target.read_bytes(), b"previous package")

    def test_release_contains_signed_sides_with_artwork_and_dimensions(self):
        self.sign_all()
        with tempfile.TemporaryDirectory() as folder:
            target = export_job(self.job, Path(folder) / "press.zip")
            with ZipFile(target) as archive:
                self.assertEqual(archive.namelist(), ["imposed.ps", "manifest.json"])
                layout = json.loads(archive.read("manifest.json"))
                ps = archive.read("imposed.ps").decode("ascii")
        rows = layout["signatures"]
        self.assertEqual([s["signed_by"] for s in rows], ["Proofreader 1", "Proofreader 2"])
        page = rows[0]["sheets"][1]["front"][1]
        self.assertEqual(page["trim"], {"x": 245.25, "y": 50.5, "width": 135, "height": 200})
        self.assertIn("%%Pages: 8", ps)
        self.assertIn("%%Page: S1-2-front 3\n", ps)
        self.assertIn("245.25 50.5 translate", ps)
        self.assertIn("(Tide Window) show", ps)

    def test_existing_v1_history_has_active_and_superseded_proofs(self):
        job = Job.read(SAMPLES / "field-notes-v1-proof-history.json")
        self.assertEqual(job.pages[2].revision, "r2")
        self.assertEqual(job.history[0].signature.slots[2].page.revision, "r1")
        self.assertIsNone(job.approval_for(job.layout[0]))
        self.assertEqual(job.approval_for(job.layout[1]).signer, "Ivo Proof")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "saved.json"
            job.save(target)
            self.assertEqual(Job.read(target).record(), job.record())

    def test_mixed_signature_lengths_cover_continuous_reading_order(self):
        pages = make_pages(13)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        layout = plan(pages, stock, (4, 8, 12))
        self.assertEqual([signature.capacity for signature in layout], [12, 4])
        ordered = [
            slot.number
            for signature in layout
            for slot in signature.slots
            if slot.page is not None
        ]
        self.assertEqual(ordered, list(range(1, 14)))
        firsts = [signature.first for signature in layout]
        self.assertEqual(firsts, [1, 13])
        self.assertEqual(len(layout[0].sheets), 3)
        self.assertEqual(len(layout[1].sheets), 1)
        # The short tail signature keeps three padding slots at the end.
        self.assertEqual([slot.number for slot in layout[1].slots], [13, 14, 15, 16])
        self.assertIsNone(layout[1].slots[1].page)

    def test_keep_together_span_forces_a_longer_signature(self):
        pages = make_pages(11)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        # Pages 3..7 are five unbreakable pages: no length-4 cut may land inside them.
        layout = plan(pages, stock, (4, 8), (KeepRange("p03", "p07"),))
        self.assertEqual([signature.capacity for signature in layout], [8, 4])
        self.assertEqual(layout[0].first, 1)
        self.assertEqual(layout[1].first, 9)
        cut_positions = {signature.first - 1 for signature in layout[1:]}
        self.assertFalse(any(cut in range(3, 7) for cut in cut_positions))

    def test_adjacent_keep_together_spans_merge_across_one_book(self):
        pages = make_pages(12)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        layout = plan(
            pages, stock, (4, 8),
            (KeepRange("p01", "p04"), KeepRange("p05", "p08")),
        )
        self.assertEqual([signature.capacity for signature in layout], [8, 4])
        self.assertEqual(layout[0].first, 1)
        self.assertEqual(layout[1].first, 9)

    def test_infeasible_span_names_conflicting_pages_and_keeps_the_old_layout(self):
        pages = make_pages(14)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        job = Job("Mixed job", pages, stock, (8,))
        previous = tuple(job.layout)
        previous_fingerprints = [fingerprint(signature) for signature in previous]
        job.keep_together = (KeepRange("p03", "p12"),)
        with self.assertRaises(PlanningConflict) as caught:
            job.replan(job.pages, stock, (8,), job.keep_together)
        conflict = caught.exception.conflicts[0]
        self.assertEqual((conflict.first_page, conflict.last_page), (3, 12))
        self.assertEqual((conflict.first_id, conflict.last_id), ("p03", "p12"))
        self.assertEqual(conflict.length, 10)
        self.assertIn("pages 3-12", str(caught.exception))
        # The old imposition survives untouched and remains releasable.
        self.assertEqual(job.layout, previous)
        self.assertEqual([fingerprint(signature) for signature in job.layout], previous_fingerprints)
        [job.sign(n, f"Proofreader {n}") for n in (1, 2)]
        self.assertEqual(preflight(job), ())
        with tempfile.TemporaryDirectory() as folder:
            with ZipFile(export_job(job, Path(folder) / "press.zip")) as archive:
                self.assertEqual(archive.namelist(), ["imposed.ps", "manifest.json"])

    def test_inserting_pages_reselects_lengths_and_keeps_identical_signature_proof(self):
        pages = make_pages(8)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        job = Job("Insert job", pages, stock, (4, 8))
        self.assertEqual([s.capacity for s in job.layout], [8])
        approval = job.sign(1, "Ellen Proof")
        inserted = make_pages(4, id_prefix="i")
        job.insert_pages("p08", inserted)
        self.assertEqual(len(job.pages), 12)
        self.assertEqual([s.capacity for s in job.layout], [8, 4])
        # Signature 1 still owns the same eight pages in identical slots.
        self.assertEqual(job.approval_for(job.layout[0]), approval)
        self.assertIsNone(job.approval_for(job.layout[1]))
        inserted_number = next(
            slot.number for slot in job.layout[1].slots if slot.page and slot.page.id == "i01"
        )
        self.assertEqual(inserted_number, 9)

    def test_granularity_conflict_reports_the_span_without_false_overrun_claim(self):
        pages = make_pages(12)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        # The seven-page span does not exceed the 8-page signature, but with only
        # length-8 signatures the sole boundary position (page 8) lands inside it.
        with self.assertRaises(PlanningConflict) as caught:
            plan(pages, stock, (8,), (KeepRange("p03", "p09"),))
        conflict = caught.exception.conflicts[0]
        self.assertEqual((conflict.first_page, conflict.last_page), (3, 9))
        self.assertEqual(conflict.length, 7)
        self.assertNotIn("longest signature holds", str(caught.exception))
        self.assertIn("cannot align a signature boundary", str(caught.exception))

    def test_v2_project_round_trips_capacities_and_keep_together(self):
        pages = make_pages(10)
        stock = Stock("Mill 425", 425, 301, 12, "long")
        job = Job("Span job", pages, stock, (4, 8, 12), (KeepRange("p02", "p05"),))
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "project.json"
            job.save(target)
            payload = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(payload["format"], 2)
            self.assertEqual(payload["capacities"], [4, 8, 12])
            self.assertEqual(payload["keep_together"], [{"first_page": "p02", "last_page": "p05"}])
            reopened = Job.read(target)
            self.assertEqual(reopened.record(), job.record())
            self.assertEqual(reopened.capacities, (4, 8, 12))
            self.assertEqual(reopened.keep_together, (KeepRange("p02", "p05"),))

    def test_v1_project_still_opens_with_a_single_signature_length(self):
        job = Job.read(SAMPLES / "field-notes.json")
        self.assertEqual(job.capacities, (8,))
        self.assertEqual(job.keep_together, ())
        self.assertEqual(job.capacity, 8)
        self.assertEqual([s.capacity for s in job.layout], [8, 8])
