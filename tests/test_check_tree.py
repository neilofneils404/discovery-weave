"""Fictional regression checks for tracked asset and source layout rules."""

import importlib.util
from pathlib import Path
import unittest


def load_check_tree():
    script_path = Path(__file__).resolve().parent.parent / "scripts" / "check_tree.py"
    spec = importlib.util.spec_from_file_location("check_tree", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Failed to locate scripts/check_tree.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_tree = load_check_tree()


class CheckTreeRulesTests(unittest.TestCase):
    def test_allowed_paths(self):
        for name in (
            "assets/logo.svg",
            "assets/how-it-works.jpg",
            "assets/diagram.png",
        ):
            with self.subTest(name=name):
                self.assertTrue(check_tree.allowed(name))

    def test_disallowed_paths(self):
        for name in (
            "docs/image.png",
            "src/binary.png",
            "assets/note.txt",
            "assets/archive.zip",
            "assets/../logo.svg",
        ):
            with self.subTest(name=name):
                self.assertFalse(check_tree.allowed(name))

    def test_validate_tracked_file_accepts_valid_inputs(self):
        valid_svg = (
            b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            b'<rect width="10" height="10"/></svg>'
        )
        valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        valid_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"

        self.assertTrue(check_tree.validate_tracked_file("assets/logo.svg", valid_svg))
        self.assertTrue(check_tree.validate_tracked_file("assets/demo.png", valid_png))
        self.assertTrue(check_tree.validate_tracked_file("assets/demo.jpg", valid_jpg))
        self.assertTrue(
            check_tree.validate_tracked_file("src/x.py", b"print('fiction')\n")
        )
        self.assertTrue(
            check_tree.validate_tracked_file("README.md", b"# Fictional Readme\n")
        )

    def test_validate_tracked_file_rejects_mismatched_and_unsafe_inputs(self):
        png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        jpg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"

        # Format mismatches
        self.assertFalse(check_tree.validate_tracked_file("assets/fake.svg", png_bytes))
        self.assertFalse(check_tree.validate_tracked_file("assets/fake.png", jpg_bytes))
        self.assertFalse(check_tree.validate_tracked_file("assets/fake.jpg", png_bytes))

        # Active/unsafe SVG constructs
        unsafe_svgs = [
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"/></svg>',
            b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>',
        ]
        for payload in unsafe_svgs:
            with self.subTest(payload=payload):
                self.assertFalse(
                    check_tree.validate_tracked_file("assets/bad.svg", payload)
                )

        # Non-UTF-8 / NUL-byte content in text files
        self.assertFalse(
            check_tree.validate_tracked_file("src/bad.py", b"x = 1\x00\n")
        )
        self.assertFalse(
            check_tree.validate_tracked_file("docs/bad.md", b"\xff\xfeinvalid")
        )

        # Oversized files (> MAX_FILE_SIZE)
        oversized_bytes = check_tree.MAX_FILE_SIZE + 1
        self.assertFalse(
            check_tree.validate_tracked_file("src/big.py", b"a" * oversized_bytes)
        )
        self.assertFalse(
            check_tree.validate_tracked_file(
                "assets/big.png", png_bytes + b"0" * oversized_bytes
            )
        )


if __name__ == "__main__":
    unittest.main()
