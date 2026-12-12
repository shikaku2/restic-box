"""Check progress streaming and the --with-cache toggle.

restic has no JSON progress for check (cmd_check.go swaps in a printer whose
counters are no-ops under --json). In text mode the counters DO emit status
lines on a pipe, but only when RESTIC_PROGRESS_FPS requests them; run_check
sets it, parses the counter lines, and feeds them to on_progress. Like
backup's JSON status records, progress lines are consumed for the tray and
never retained or logged.

Acceptance coverage:
* parse_check_progress accepts the known-total and unknown-total counter
  shapes and rejects everything else restic check prints;
* run_check / run_check_full pass RESTIC_PROGRESS_FPS, route counter lines to
  on_progress only, and retain/log every other line;
* --with-cache follows cfg.check_with_cache (default on);
* the config field round-trips and validates like the other bools;
* the indicator's check-progress callback throttles at PROGRESS_REFRESH_SECONDS
  and stops on Stop All.
"""
import dataclasses
import os
import sys
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import restic_indicator  # noqa: E402
import restic_runner as runner  # noqa: E402
from restic_config import Config, ConfigError  # noqa: E402
from tests.fakeproc import FakeProc  # noqa: E402


def cfg(**over):
    base = dict(backend="local", repo_path="/repo-test",
                check_subset_current=3, check_subset_total=12)
    base.update(over)
    return Config(**base)


def capture_popen(lines, returncode=0):
    """A Popen replacement that records argv/kwargs and yields one FakeProc."""
    calls = []

    def _open(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return FakeProc(lines, returncode)

    return _open, calls


class ParseTest(unittest.TestCase):
    def test_known_total_line(self):
        prog = runner.parse_check_progress("[0:12] 45.00%  12 / 27 snapshots")
        self.assertIsNotNone(prog)
        pct, done, total, phase = prog
        self.assertAlmostEqual(pct, 12 / 27)
        self.assertEqual((done, total, phase), (12, 27, "snapshots"))

    def test_final_line_of_a_pack_phase(self):
        prog = runner.parse_check_progress("[2:01] 100.00%  2 / 2 packs")
        self.assertEqual((prog[1], prog[2], prog[3]), (2, 2, "packs"))
        self.assertAlmostEqual(prog[0], 1.0)

    def test_unknown_total_line(self):
        prog = runner.parse_check_progress("[0:00]          3 snapshots")
        self.assertEqual(prog, (0.0, 3, 0, "snapshots"))

    def test_zero_total_does_not_divide(self):
        prog = runner.parse_check_progress("[0:00] 0.00%  0 / 0 snapshots")
        self.assertEqual((prog[0], prog[1]), (0.0, 0))

    def test_everything_else_is_not_progress(self):
        for line in (
            "load indexes",
            "check all packs",
            "check snapshots, trees and blobs",
            "read all data",
            "read group #3 of 210 data packs (out of total 1200 packs in 12 groups",
            "no errors were found",
            "using temporary cache in /tmp/restic-check-cache-123",
            'error for tree 1234abcd:',
            "[restic-box: dropped 3 lines]",
            '{"message_type":"summary","num_errors":0}',
        ):
            self.assertIsNone(runner.parse_check_progress(line), line)


class RunCheckTest(unittest.TestCase):
    LINES = [
        "create exclusive lock for repository",
        "load indexes",
        "check all packs",
        "check snapshots, trees and blobs",
        "[0:01] 20.00%  2 / 10 snapshots",
        "[0:05] 100.00%  10 / 10 snapshots",
        "read group #3 of 210 data packs (out of total 1200 packs in 12 groups",
        "[0:20] 50.00%  105 / 210 packs",
        "no errors were found",
    ]

    def _run(self, fn=runner.run_check, cfg_obj=None, **over):
        cfg_obj = cfg_obj or cfg()
        popen, calls = capture_popen(self.LINES)
        progress, logged = [], []
        with mock.patch.object(runner.subprocess, "Popen", popen):
            rc, out = fn(cfg_obj, on_output=logged.append,
                         on_progress=lambda *p: progress.append(p), **over)
        return rc, out, calls, progress, logged

    def test_check_command_carries_subset_progress_env_and_cache(self):
        rc, out, calls, progress, logged = self._run()
        self.assertEqual(rc, 0)
        cmd, kwargs = calls[0]
        self.assertIn("check", cmd)
        self.assertIn("--read-data-subset=3/12", cmd)
        self.assertIn("--with-cache", cmd)
        self.assertEqual(kwargs["env"]["RESTIC_PROGRESS_FPS"], runner.CHECK_PROGRESS_FPS)

    def test_with_cache_toggle_off_removes_the_flag(self):
        _rc, _out, calls, _p, _l = self._run(cfg_obj=cfg(check_with_cache=False))
        self.assertNotIn("--with-cache", calls[0][0])

    def test_full_check_gets_cache_and_read_data_too(self):
        _rc, _out, calls, _p, _l = self._run(fn=runner.run_check_full)
        self.assertIn("--read-data", calls[0][0])
        self.assertIn("--with-cache", calls[0][0])

    def test_progress_lines_reach_on_progress_only(self):
        rc, out, calls, progress, logged = self._run()
        self.assertEqual([(p[1], p[2], p[3]) for p in progress],
                         [(2, 10, "snapshots"), (10, 10, "snapshots"),
                          (105, 210, "packs")])
        # the tray gets fractions for the arc
        self.assertAlmostEqual(progress[0][0], 0.2)
        # diagnostic text and the caller's log keep every NON-progress line,
        # in order, and nothing else (same policy as backup status records)
        expected = [l for l in self.LINES
                    if not l.startswith("[")]
        self.assertEqual(out.splitlines(), expected)
        self.assertEqual(logged, expected)

    def test_missing_callback_is_tolerated(self):
        cfg_obj = cfg()
        popen, _calls = capture_popen(self.LINES, returncode=1)
        with mock.patch.object(runner.subprocess, "Popen", popen):
            rc, out = runner.run_check(cfg_obj)   # no on_output, no on_progress
        self.assertEqual(rc, 1)
        self.assertIn("no errors were found", out)


class ConfigFieldTest(unittest.TestCase):
    def test_default_is_on(self):
        self.assertTrue(Config().check_with_cache)

    def test_round_trip_keeps_both_values(self):
        for value in (True, False):
            cfg_obj = Config.from_dict(
                dataclasses.asdict(cfg(check_with_cache=value)))
            self.assertIs(cfg_obj.check_with_cache, value)

    def test_non_bool_rejected(self):
        with self.assertRaises(ConfigError):
            Config.from_dict({"check_with_cache": "yes"})

    def test_field_is_not_part_of_config_identity(self):
        # like compression and scheduling, this must not make a repository
        # look never checked when the toggle changes
        self.assertEqual(cfg_mod_identity(cfg(check_with_cache=True)),
                         cfg_mod_identity(cfg(check_with_cache=False)))


def cfg_mod_identity(c):
    import restic_config as cfg_mod
    return cfg_mod.config_identity(c)


class IndicatorCheckProgressTest(unittest.TestCase):
    def make_indicator(self):
        ind = object.__new__(restic_indicator.ResticIndicator)
        ind._stop_requested = threading.Event()
        ind._last_progress_ts = 0.0
        return ind

    def test_message_arc_and_throttle(self):
        ind = self.make_indicator()
        with mock.patch.object(restic_indicator, "GLib") as glib:
            ind._on_check_progress(0.2, 2, 10, "snapshots")
            self.assertEqual(glib.idle_add.call_count, 1)
            _idle_fn, state, msg, arc = glib.idle_add.call_args[0]
            self.assertIs(state, restic_indicator.BackupState.CHECKING)
            self.assertIn("snapshots 2/10 (20%)", msg)
            self.assertAlmostEqual(arc, 0.2)

            # a second line inside the refresh window must not redraw
            ind._on_check_progress(0.3, 3, 10, "snapshots")
            self.assertEqual(glib.idle_add.call_count, 1)

            # once the window passes, the next line redraws
            ind._last_progress_ts -= restic_indicator.PROGRESS_REFRESH_SECONDS + 1
            ind._on_check_progress(0.5, 105, 210, "packs")
            self.assertEqual(glib.idle_add.call_count, 2)
            _idle_fn, _state, msg2, arc2 = glib.idle_add.call_args[0]
            self.assertIn("packs 105/210 (50%)", msg2)
            self.assertAlmostEqual(arc2, 0.5)

    def test_unknown_total_message(self):
        ind = self.make_indicator()
        with mock.patch.object(restic_indicator, "GLib") as glib:
            ind._on_check_progress(0.0, 3, 0, "snapshots")
            _idle_fn, _state, msg, arc = glib.idle_add.call_args[0]
            self.assertIn("snapshots 3", msg)
            self.assertNotIn("/0", msg)

    def test_stop_all_silences_progress(self):
        ind = self.make_indicator()
        ind._stop_requested.set()
        with mock.patch.object(restic_indicator, "GLib") as glib:
            ind._on_check_progress(0.5, 5, 10, "snapshots")
            glib.idle_add.assert_not_called()


if __name__ == "__main__":
    unittest.main()
