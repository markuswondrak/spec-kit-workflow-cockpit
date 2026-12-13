import json
import os
import tempfile
import unittest
from pathlib import Path

from workflow_cockpit.services.feature_review import (
    DEFAULT_PREVIEW_BYTES,
    SPECIFY_FEATURE_DIRECTORY_ENV,
    FeatureReviewService,
    is_markdown_path,
    resolve_feature_directory,
    resolve_feature_directory_info,
)


class FeatureDirectoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "specs" / "demo" / "nested").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _declare(self, value) -> None:
        (self.root / ".specify").mkdir(exist_ok=True)
        (self.root / ".specify" / "feature.json").write_text(
            json.dumps({"feature_directory": value}), encoding="utf-8"
        )

    def test_declared_directory_is_returned(self):
        self._declare("specs/demo")
        self.assertEqual(resolve_feature_directory(self.root, env={}), "specs/demo")

    def test_missing_or_invalid_declarations_yield_none(self):
        self.assertIsNone(resolve_feature_directory(self.root, env={}))
        self._declare("../nonexistent-outside")
        self.assertIsNone(resolve_feature_directory(self.root, env={}))
        self._declare(str(self.root / "does-not-exist-anywhere"))
        self.assertIsNone(resolve_feature_directory(self.root, env={}))
        regular_file = self.root / "specs" / "file.txt"
        regular_file.write_text("not a dir\n", encoding="utf-8")
        self._declare("specs/file.txt")
        self.assertIsNone(resolve_feature_directory(self.root, env={}))
        self._declare("specs/demo\x00evil")
        self.assertIsNone(resolve_feature_directory(self.root, env={}))
        self._declare("specs/missing")
        self.assertIsNone(resolve_feature_directory(self.root, env={}))

    def test_env_var_takes_precedence_over_feature_json(self):
        self._declare("specs/demo")
        override = self.root / "specs" / "override"
        override.mkdir(parents=True)
        info = resolve_feature_directory_info(
            self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: "specs/override"}
        )
        self.assertIsNotNone(info)
        self.assertEqual(info.canonical, "specs/override")
        self.assertFalse(info.is_external)
        self.assertEqual(info.source, SPECIFY_FEATURE_DIRECTORY_ENV)

    def test_blank_env_var_falls_back_to_feature_json(self):
        self._declare("specs/demo")
        for value in ("", "   "):
            with self.subTest(value=value):
                info = resolve_feature_directory_info(
                    self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: value}
                )
                self.assertIsNotNone(info)
                self.assertEqual(info.canonical, "specs/demo")
                self.assertEqual(info.source, ".specify/feature.json")

    def test_invalid_env_var_does_not_fall_back_to_feature_json(self):
        self._declare("specs/demo")
        self.assertIsNone(
            resolve_feature_directory_info(
                self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: "specs/missing"}
            )
        )
        self.assertIsNone(
            resolve_feature_directory_info(
                self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: "specs/demo\x00bad"}
            )
        )

    def test_no_persist_mode_uses_env_without_feature_json(self):
        info = resolve_feature_directory_info(
            self.root,
            env={
                SPECIFY_FEATURE_DIRECTORY_ENV: "specs/demo",
                "SPECIFY_FEATURE_NO_PERSIST": "1",
            },
        )
        self.assertIsNotNone(info)
        self.assertEqual(info.canonical, "specs/demo")
        self.assertFalse(info.is_external)

    def test_in_repo_absolute_path_normalizes_to_project_relative(self):
        absolute_in_repo = (self.root / "specs" / "demo").resolve()
        self._declare(str(absolute_in_repo))
        info = resolve_feature_directory_info(self.root, env={})
        self.assertIsNotNone(info)
        self.assertEqual(info.canonical, "specs/demo")
        self.assertFalse(info.is_external)

    def test_external_relative_and_absolute_feature_directories(self):
        with tempfile.TemporaryDirectory() as external_tmp:
            external_dir = Path(external_tmp).resolve() / "shared-feature"
            external_dir.mkdir()

            # Absolute external path
            info_abs = resolve_feature_directory_info(
                self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: str(external_dir)}
            )
            self.assertIsNotNone(info_abs)
            self.assertEqual(info_abs.canonical, external_dir.as_posix())
            self.assertTrue(info_abs.is_external)

            # Relative external path (e.g. ../shared-feature)
            rel_external = os.path.relpath(external_dir, self.root.resolve())
            self._declare(rel_external)
            info_rel = resolve_feature_directory_info(self.root, env={})
            self.assertIsNotNone(info_rel)
            self.assertEqual(info_rel.canonical, external_dir.as_posix())
            self.assertTrue(info_rel.is_external)


class FeatureReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.feature = self.root / "specs" / "demo"
        self.feature.mkdir(parents=True)
        (self.root / ".specify").mkdir()
        (self.root / ".specify" / "feature.json").write_text(
            json.dumps({"feature_directory": "specs/demo"}), encoding="utf-8"
        )
        self.service = FeatureReviewService(self.root, env={})

    def tearDown(self):
        self.tmp.cleanup()

    def test_lists_files_recursively_sorted(self):
        (self.feature / "spec.md").write_text("spec\n", encoding="utf-8")
        nested = self.feature / "nested"
        nested.mkdir()
        (nested / "plan.md").write_text("plan\n", encoding="utf-8")

        snapshot = self.service.refresh()
        self.assertEqual(snapshot.status, "ready")
        self.assertEqual(snapshot.feature_dir, "specs/demo")
        self.assertEqual(
            [item.path for item in snapshot.files],
            ["specs/demo/nested/plan.md", "specs/demo/spec.md"],
        )
        # Display labels drop the repeated feature-directory prefix.
        self.assertEqual(
            [item.label for item in snapshot.files],
            ["nested/plan.md", "spec.md"],
        )

    def test_empty_feature_directory_is_ready(self):
        snapshot = self.service.refresh()
        self.assertTrue(snapshot.empty)
        self.assertEqual(snapshot.status, "ready")

    def test_missing_feature_json_is_an_error(self):
        (self.root / ".specify" / "feature.json").unlink()
        snapshot = self.service.refresh()
        self.assertEqual(snapshot.status, "error")
        self.assertIn("feature.json", snapshot.error)

    def test_markdown_detection_is_extension_based(self):
        for path in ("a.md", "a.markdown", "a.MD", "nested/x.Markdown"):
            with self.subTest(path=path):
                self.assertTrue(is_markdown_path(path))
        for path in ("a.txt", "a.mdx", "README", "", None):
            with self.subTest(path=path):
                self.assertFalse(is_markdown_path(path))

    def test_document_renders_text(self):
        (self.feature / "spec.md").write_text("hello\n", encoding="utf-8")
        document = self.service.document("specs/demo/spec.md")
        self.assertEqual(document.path, "specs/demo/spec.md")
        self.assertEqual(document.display, "spec.md")
        self.assertEqual(document.text, "hello\n")
        self.assertFalse(document.binary)
        self.assertFalse(document.truncated)

    def test_document_display_is_relative_to_the_feature_directory(self):
        nested = self.feature / "nested"
        nested.mkdir()
        (nested / "plan.md").write_text("plan\n", encoding="utf-8")
        document = self.service.document("specs/demo/nested/plan.md")
        self.assertEqual(document.path, "specs/demo/nested/plan.md")
        self.assertEqual(document.display, "nested/plan.md")

    def test_markdown_flag_is_set_for_markdown_extensions(self):
        (self.feature / "spec.md").write_text("# Title\n", encoding="utf-8")
        (self.feature / "notes.txt").write_text("plain\n", encoding="utf-8")
        self.assertTrue(self.service.document("specs/demo/spec.md").markdown)
        self.assertFalse(self.service.document("specs/demo/notes.txt").markdown)

    def test_binary_markdown_stays_metadata_only(self):
        (self.feature / "spec.md").write_bytes(b"\x00\x01\x02binary")
        document = self.service.document("specs/demo/spec.md")
        self.assertTrue(document.binary)
        self.assertEqual(document.text, "")

    def test_large_markdown_honors_bounded_preview_then_full(self):
        big = "# Heading\n\n" + ("line\n" * (DEFAULT_PREVIEW_BYTES // 4))
        (self.feature / "spec.md").write_text(big, encoding="utf-8")
        preview = self.service.document("specs/demo/spec.md")
        self.assertTrue(preview.markdown)
        self.assertTrue(preview.truncated)
        self.assertEqual(preview.limit_bytes, DEFAULT_PREVIEW_BYTES)
        full = self.service.document("specs/demo/spec.md", full=True)
        self.assertTrue(full.markdown)
        self.assertFalse(full.truncated)

    def test_binary_file_reports_metadata(self):
        (self.feature / "blob.bin").write_bytes(b"\x00\x01\x02binary")
        document = self.service.document("specs/demo/blob.bin")
        self.assertTrue(document.binary)
        self.assertIn("Binary", document.note)
        self.assertEqual(document.text, "")

    def test_large_file_is_bounded_then_full(self):
        big = "line\n" * (DEFAULT_PREVIEW_BYTES // 4)
        (self.feature / "big.txt").write_text(big, encoding="utf-8")
        preview = self.service.document("specs/demo/big.txt")
        self.assertTrue(preview.truncated)
        self.assertEqual(preview.limit_bytes, DEFAULT_PREVIEW_BYTES)
        full = self.service.document("specs/demo/big.txt", full=True)
        self.assertFalse(full.truncated)

    def test_missing_file_is_reported(self):
        document = self.service.document("specs/demo/absent.md")
        self.assertTrue(document.error)

    def test_path_traversal_is_rejected(self):
        self.assertIsNone(self.service.resolve_path("../outside.txt"))
        self.assertIsNone(self.service.resolve_path("specs/demo/../../outside.txt"))
        self.assertIsNone(self.service.resolve_path("/etc/passwd"))
        self.assertIsNone(self.service.resolve_path(".specify/feature.json"))
        self.assertIsNotNone(self.service.resolve_path("specs/demo/spec.md"))

    def test_in_repo_absolute_path_document_normalizes_to_relative(self):
        spec = self.feature / "spec.md"
        spec.write_text("hello\n", encoding="utf-8")
        document = self.service.document(str(spec.resolve()))
        self.assertEqual(document.error, "")
        self.assertEqual(document.path, "specs/demo/spec.md")
        self.assertEqual(document.display, "spec.md")
        self.assertEqual(document.text, "hello\n")

    def test_invalid_env_var_reports_error_without_fallback(self):
        service = FeatureReviewService(
            self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: "specs/missing"}
        )
        snapshot = service.refresh()
        self.assertEqual(snapshot.status, "error")
        self.assertIn(SPECIFY_FEATURE_DIRECTORY_ENV, snapshot.error)
        self.assertIsNone(service.resolve_path("specs/demo/spec.md"))

    def test_external_feature_directory_lists_and_reads_files(self):
        with tempfile.TemporaryDirectory() as external_tmp:
            external_dir = Path(external_tmp).resolve() / "ext-feature"
            (external_dir / "nested").mkdir(parents=True)
            (external_dir / "spec.md").write_text("# External\n", encoding="utf-8")
            (external_dir / "nested" / "plan.md").write_text("plan\n", encoding="utf-8")

            service = FeatureReviewService(
                self.root, env={SPECIFY_FEATURE_DIRECTORY_ENV: str(external_dir)}
            )
            snapshot = service.refresh()
            self.assertEqual(snapshot.status, "ready")
            self.assertEqual(snapshot.feature_dir, external_dir.as_posix())
            self.assertEqual(
                [item.path for item in snapshot.files],
                [
                    (external_dir / "nested" / "plan.md").as_posix(),
                    (external_dir / "spec.md").as_posix(),
                ],
            )
            self.assertEqual(
                [item.label for item in snapshot.files],
                ["nested/plan.md", "spec.md"],
            )

            doc = service.document((external_dir / "spec.md").as_posix())
            self.assertEqual(doc.error, "")
            self.assertEqual(doc.path, (external_dir / "spec.md").as_posix())
            self.assertEqual(doc.display, "spec.md")
            self.assertEqual(doc.text, "# External\n")

            # Confinement: in-repo files outside the external feature dir are rejected.
            self.assertIsNone(service.resolve_path("specs/demo/spec.md"))
            self.assertIsNone(service.resolve_path(f"{external_dir}/../outside.md"))

    def test_symlink_escape_is_blocked_in_refresh_and_resolve(self):
        with tempfile.TemporaryDirectory() as outside_tmp:
            secret = Path(outside_tmp) / "secret.txt"
            secret.write_text("top secret\n", encoding="utf-8")
            link = self.feature / "escape.txt"
            link.symlink_to(secret)
            (self.feature / "spec.md").write_text("ok\n", encoding="utf-8")

            snapshot = self.service.refresh()
            self.assertEqual([item.path for item in snapshot.files], ["specs/demo/spec.md"])
            self.assertIsNone(self.service.resolve_path("specs/demo/escape.txt"))
            doc = self.service.document("specs/demo/escape.txt")
            self.assertTrue(doc.error)


if __name__ == "__main__":
    unittest.main()
