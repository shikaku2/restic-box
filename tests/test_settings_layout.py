"""Settings-window layout guard: no overlapping grid cells, no cut-off text.

The checks (see _layout_probe.py) build the real SettingsDialog and verify:

* two widgets attached to the same grid cell — their text overlaps on screen
  (Gtk.Grid happily lets attach() do this; only looking at the attach
  coordinates catches it);
* a label whose text needs more room than it was allocated — GTK clips it
  (wrapped labels vertically, single-line labels horizontally). Measured
  against the label's own Pango layout, i.e. the exact geometry GTK laid the
  text out with.

Labels that deliberately ellipsize, labels inside the Directories tab's
scrolled TreeView, and hidden widgets (no_show_all rows like the rclone
fields) are excluded from the text check.

Every probe runs as a subprocess under xvfb-run so the dialog maps on a
private virtual display. Importing PyGObject's Gtk auto-connects to whatever
DISPLAY is set at import time, so building widgets in this test process would
open real Settings windows on the user's desktop — that must never happen.

Coverage runs every tab, in the default config, in the weekly-check variant
(which reveals the day row), and in the interval/daily backup-schedule
variants (which reveal the interval/hour rows).
"""
import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

XVFB_RUN = shutil.which("xvfb-run")
PROBE = os.path.join(os.path.dirname(__file__), "_layout_probe.py")


class SettingsLayoutTest(unittest.TestCase):
    def setUp(self):
        if XVFB_RUN is None:
            self.skipTest("xvfb-run not installed; cannot build GTK widgets headlessly")

    def test_no_grid_cells_overlap(self):
        """Every grid cell in every tab is occupied by at most one widget."""
        self.run_probe("overlap")

    def test_no_text_cut_off(self):
        """Every visible label's text fits inside its allocated box."""
        self.run_probe("labels")

    def test_revealed_variant_widgets_fit(self):
        """Widgets revealed by weekly check / interval+daily backup modes are
        shown, and their tabs stay overlap- and clipping-free."""
        self.run_probe("variants")

    def test_check_cache_checkbox_cell(self):
        """The 'Reuse cache for check' checkbox has its own cell beside the
        subset checkbox instead of stacking on it."""
        self.run_probe("cache-cell")

    def run_probe(self, scenario: str) -> None:
        proc = subprocess.run(
            [XVFB_RUN, "-a", sys.executable, PROBE, scenario],
            capture_output=True, text=True, timeout=120,
        )
        if proc.returncode != 0:
            self.fail(f"layout probe [{scenario!r}] failed (exit {proc.returncode}):\n"
                      f"--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr[-3000:]}")


if __name__ == "__main__":
    unittest.main()
