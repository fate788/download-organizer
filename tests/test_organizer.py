"""Platform checks for preview, durable move intents, and non-destructive undo."""

from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

import organizer
from organizer import Organizer


class SuddenExit(BaseException):
    pass


@unittest.skipUnless(os.name == "nt", "Exercises Windows files and native kernel handles")
class OrganizerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "chosen"
        self.root.mkdir()
        self.data = Path(self.temporary.name) / "journal"
        self.organizer = Organizer(self.data)

    def write(self, relative, content=b"fixture"):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_preview_is_read_only_and_classifies_immediate_files(self):
        for name in ("课件.PDF", "截图.jpg", "课程说明.txt", "资料.7Z", "安装.msi", "voice.wav"):
            self.write(name)
        self.write("草稿.pdf.crdownload")
        self.write("未知.foo")
        self.write("资料/内容.pdf")
        self.write("课程说明.txt", b"new")
        self.write("文档/课程说明.txt", b"old")
        snapshot = sorted(path.relative_to(self.root) for path in self.root.rglob("*"))
        plan = self.organizer.preview(self.root)
        self.assertEqual((plan.movable_count, plan.conflict_count, plan.skipped_count), (5, 1, 4))
        self.assertEqual(snapshot, sorted(path.relative_to(self.root) for path in self.root.rglob("*")))
        self.assertFalse(self.data.exists())

    def test_apply_and_restart_undo_preserve_original_bytes_and_conflicts(self):
        input_paths = {"a.pdf": b"document", "b.jpg": b"image", "c.exe": b"test fixture"}
        for name, contents in input_paths.items():
            self.write(name, contents)
        self.write("文档/existing.pdf", b"external")
        plan = self.organizer.preview(self.root)
        report = self.organizer.apply(plan)
        self.assertEqual(report.moved, 3)
        self.assertEqual((self.root / "文档/a.pdf").read_bytes(), b"document")
        restarted = Organizer(self.data)
        summaries = restarted.history(self.root)
        self.assertEqual((len(summaries), summaries[0].undoable), (1, 3))
        self.write("a.pdf", b"new original")
        partial = restarted.undo(report.run_id)
        self.assertEqual((partial.restored, partial.conflicts), (2, 1))
        self.assertEqual((self.root / "a.pdf").read_bytes(), b"new original")
        self.assertEqual((self.root / "文档/a.pdf").read_bytes(), b"document")
        (self.root / "a.pdf").rename(self.root / "new-original.pdf")
        self.assertEqual(restarted.undo(report.run_id).restored, 1)
        for name, value in input_paths.items():
            self.assertEqual((self.root / name).read_bytes(), value)
        self.assertEqual((self.root / "文档/existing.pdf").read_bytes(), b"external")

    def test_toctou_rename_refuses_destination_and_stale_source(self):
        a = self.write("a.pdf", b"one")
        b = self.write("b.pdf", b"two")
        plan = self.organizer.preview(self.root)
        self.write("文档/a.pdf", b"user content")
        b.write_bytes(b"updated after preview")
        result = self.organizer.apply(plan)
        self.assertEqual((result.moved, result.skipped, result.conflicts), (0, 2, 1))
        self.assertEqual(a.read_bytes(), b"one")
        self.assertEqual(b.read_bytes(), b"updated after preview")
        self.assertEqual((self.root / "文档/a.pdf").read_bytes(), b"user content")

    def test_crash_after_move_and_after_restoration_recovers_both(self):
        file = self.write("中断.pdf", b"exact bytes")
        plan = self.organizer.preview(self.root)
        real_move = organizer._move_file

        def finish_then_stop(*args):
            real_move(*args)
            raise SuddenExit

        with patch("organizer._move_file", finish_then_stop), self.assertRaises(SuddenExit):
            self.organizer.apply(plan)

        restarted = Organizer(self.data)
        history = restarted.history(self.root)
        self.assertEqual((len(history), history[0].moved, history[0].pending), (1, 1, 0))
        self.assertFalse(file.exists())
        self.assertEqual((self.root / "文档/中断.pdf").read_bytes(), b"exact bytes")

        with patch("organizer._move_file", finish_then_stop), self.assertRaises(SuddenExit):
            restarted.undo(history[0].run_id)
        final = Organizer(self.data).history(self.root)[0]
        self.assertEqual((final.restored, final.undoable, final.pending), (1, 0, 0))
        self.assertEqual(file.read_bytes(), b"exact bytes")

    def test_failure_and_cancellation_leave_unmoved_files_in_place(self):
        first = self.write("a.pdf", b"one")
        second = self.write("b.pdf", b"two")
        third = self.write("c.pdf", b"three")
        plan = self.organizer.preview(self.root)
        real_move = organizer._move_file
        completed = []

        def fail_first(source, destination, identity):
            if source.name == first.name:
                raise PermissionError("locked for regression")
            return real_move(source, destination, identity)

        with patch("organizer._move_file", fail_first):
            outcome = self.organizer.apply(plan, progress=lambda done, total: completed.append(done),
                                           cancelled=lambda: len(completed) >= 2)
        self.assertEqual((outcome.moved, outcome.failed, outcome.skipped, outcome.cancelled), (1, 1, 1, True))
        self.assertEqual(first.read_bytes(), b"one")
        self.assertFalse(second.exists())
        self.assertEqual(third.read_bytes(), b"three")
        self.assertEqual(self.organizer.undo(outcome.run_id).restored, 1)
        self.assertEqual(second.read_bytes(), b"two")

    def test_native_rename_keeps_file_that_wins_destination_race(self):
        source = self.write("race.pdf", b"source")
        plan = self.organizer.preview(self.root)
        real_move = organizer._move_file

        def racing_target(original, destination, expected):
            destination.write_bytes(b"occupied at last moment")
            return real_move(original, destination, expected)

        with patch("organizer._move_file", racing_target):
            result = self.organizer.apply(plan)
        self.assertEqual((result.moved, result.conflicts), (0, 1))
        self.assertEqual(source.read_bytes(), b"source")
        self.assertEqual((self.root / "文档/race.pdf").read_bytes(), b"occupied at last moment")


if __name__ == "__main__":
    unittest.main()
