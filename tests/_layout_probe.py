"""Headless layout probe for the settings dialog tabs — run by
tests/test_settings_layout.py inside xvfb-run, never imported directly.

Usage: python _layout_probe.py <scenario>
Scenarios: overlap | labels | variants | cache-cell
Exit 0 when clean, 1 with one FAIL line per problem.
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

import restic_config as cfg_mod  # noqa: E402  (imports Gtk after DISPLAY already points at the Xvfb display)
import restic_settings  # noqa: E402

# Clipping tolerance in px: 1-2 px differences between the natural size we
# measure and the allocation GTK gives are normal (hinted fonts, rounding);
# anything larger is a real cut-off.
CLIP_TOLERANCE_PX = 2


def spin(seconds=2.0):
    """Pump the GLib main context until event delivery settles, so the real
    window has been mapped and every widget has received its size-allocate."""
    if not Gtk.init_check():
        raise SystemExit("FAIL: Gtk.init_check() failed under Xvfb")
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    idle_rounds = 0
    while time.monotonic() < deadline and idle_rounds < 5:
        if ctx.pending():
            ctx.iteration(False)
            idle_rounds = 0
        else:
            idle_rounds += 1
            time.sleep(0.02)


def descendants(widget):
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            yield child
            yield from descendants(child)


def in_scrolled_window(widget):
    parent = widget.get_parent()
    while parent is not None:
        if isinstance(parent, Gtk.ScrolledWindow):
            return True
        parent = parent.get_parent()
    return False


def describe(widget) -> str:
    text = ""
    for getter in ("get_text", "get_label"):
        if hasattr(widget, getter):
            try:
                text = getattr(widget, getter)() or ""
                break
            except TypeError:
                pass
    return f"{type(widget).__name__}({text!r})"


def attach_cell(grid: Gtk.Grid, child) -> tuple[int, int, int, int]:
    """Final attach (left, top, width, height) of a grid child.

    Child-property nicks differ between GTK 3 builds ("left"/"top" vs
    "left-attach"/"top-attach"); probe both.
    """
    for names in (("left-attach", "top-attach"), ("left", "top")):
        if grid.find_child_property(names[0]) is not None:
            left = grid.child_get_property(child, names[0])
            top = grid.child_get_property(child, names[1])
            wide = max(1, grid.child_get_property(child, "width"))
            high = max(1, grid.child_get_property(child, "height"))
            return left, top, wide, high
    raise LookupError(f"no attach child properties found on {type(grid).__name__}")


def test_config(**over):
    base = dict(
        backend="sftp",
        ssh_host="example.invalid",
        ssh_user="u1",
        # Hermetic: never read or report the real account's password file.
        password_file=os.path.join(tempfile.gettempdir(), "restic-box-layout-pw"),
        directories=[
            cfg_mod.Directory(path="/home/user/documents"),
            cfg_mod.Directory(path="/mnt/nas/media", excludes=["*.tmp", "cache/**"], enabled=False),
        ],
    )
    base.update(over)
    return cfg_mod.Config(**base)


def make_dialog(**cfg_over):
    dlg = restic_settings.SettingsDialog(None, test_config(**cfg_over))
    spin()
    if not dlg.get_mapped():
        raise SystemExit("FAIL: settings dialog did not map under Xvfb")
    return dlg


def pages(dlg):
    notebook = next((w for w in descendants(dlg) if isinstance(w, Gtk.Notebook)), None)
    if notebook is None:
        raise SystemExit("FAIL: no Gtk.Notebook found in the settings dialog")
    if notebook.get_n_pages() < 5:
        raise SystemExit(f"FAIL: expected >=5 notebook tabs, found {notebook.get_n_pages()}")
    for i in range(notebook.get_n_pages()):
        page = notebook.get_nth_page(i)
        tab = notebook.get_tab_label(page)
        name = tab.get_text() if isinstance(tab, Gtk.Label) else f"page {i}"
        notebook.set_current_page(i)
        spin()   # only the current notebook page is allocated/laid out
        yield name, page


def grid_overlap_problems(page, page_name: str, label: str):
    problems = []
    for widget in [page, *descendants(page)]:
        if not isinstance(widget, Gtk.Grid):
            continue
        cells: dict[tuple[int, int], Gtk.Widget] = {}
        for child in widget.get_children():
            left, top, wide, high = attach_cell(widget, child)
            for col in range(left, left + wide):
                for row in range(top, top + high):
                    other = cells.get((col, row))
                    if other is not None and other is not child:
                        problems.append(
                            f"grid overlap {label} on tab {page_name!r}: {describe(child)} "
                            f"vs {describe(other)} at cell ({col},{row})"
                        )
                    cells[(col, row)] = child
    return problems


def measurable_labels(page):
    for widget in [page, *descendants(page)]:
        if not isinstance(widget, Gtk.Label):
            continue
        if not widget.get_visible() or not widget.get_mapped():
            continue
        if widget.get_ellipsize() != 0:
            continue          # deliberate "…" truncation (enum NONE == 0)
        if in_scrolled_window(widget):
            continue          # Directories tab TreeView scrolls by design
        if widget.get_text().strip():
            yield widget


def clipping_problems(page, page_name: str):
    problems = []
    for label in measurable_labels(page):
        want_w, want_h = label.get_layout().get_pixel_size()
        if want_w == 0 or want_h == 0:
            continue
        alloc_w = label.get_allocated_width()
        alloc_h = label.get_allocated_height()
        if alloc_w <= 0:
            problems.append(f"label never allocated a width on tab {page_name!r}: {describe(label)}")
            continue
        if label.get_line_wrap():
            # The layout is already wrapped to the allocated width, so its
            # height is the height the wrapped text needs right now.
            if alloc_h < want_h - CLIP_TOLERANCE_PX:
                problems.append(
                    f"wrapped label clipped vertically on tab {page_name!r}: needs {want_h}px, "
                    f"got {alloc_h}px — {describe(label)}"
                )
        else:
            if alloc_w < want_w - CLIP_TOLERANCE_PX:
                problems.append(
                    f"label text cut off on tab {page_name!r}: needs {want_w}px wide, "
                    f"got {alloc_w}px — {describe(label)}"
                )
            if alloc_h < want_h - CLIP_TOLERANCE_PX:
                problems.append(
                    f"label text cut off vertically on tab {page_name!r}: needs {want_h}px tall, "
                    f"got {alloc_h}px — {describe(label)}"
                )
    return problems


# --------------------------------------------------------------- scenarios ---

def scenario_overlap():
    problems = []
    dlg = make_dialog()
    for page_name, page in pages(dlg):
        problems += grid_overlap_problems(page, page_name, "in default config")
    return problems


def scenario_labels():
    problems = []
    dlg = make_dialog()
    for page_name, page in pages(dlg):
        problems += clipping_problems(page, page_name)
    return problems


def scenario_variants():
    problems = []
    dlg = make_dialog()
    dlg._combo_interval.set_active(1)   # weekly -> Check day row
    dlg._combo_bsched.set_active(1)     # interval -> interval row
    spin()
    for page_name, page in pages(dlg):
        if page_name == "Options":
            if not (dlg._lbl_day.get_visible() and dlg._combo_day.get_mapped()):
                problems.append("weekly variant did not show the Check day widgets")
        problems += grid_overlap_problems(page, page_name, "in weekly+interval config")
        problems += clipping_problems(page, page_name)
    dlg._combo_bsched.set_active(2)     # daily -> daily-hour row
    spin()
    for page_name, page in pages(dlg):
        if page_name == "Options" and not dlg._spin_bdailyhour.get_mapped():
            problems.append("daily variant did not show the backup daily-hour spin")
        problems += clipping_problems(page, page_name)
    return problems


def scenario_cache_cell():
    problems = []
    dlg = make_dialog()
    grid = dlg._chk_subset.get_parent()
    if not isinstance(grid, Gtk.Grid):
        return ["subset checkbox is not inside a Gtk.Grid anymore"]
    s_l, s_t, s_w, _s_h = attach_cell(grid, dlg._chk_subset)
    c_l, c_t, c_w, _c_h = attach_cell(grid, dlg._chk_check_cache)
    subset_cells = {(s_l + i, s_t) for i in range(s_w)}
    cache_cells = {(c_l + i, c_t) for i in range(c_w)}
    if subset_cells & cache_cells:
        problems.append(
            f"'Reuse cache for check' checkbox shares grid cell(s) "
            f"{sorted(subset_cells & cache_cells)} with the subset checkbox"
        )
    return problems


SCENARIOS = {
    "overlap": scenario_overlap,
    "labels": scenario_labels,
    "variants": scenario_variants,
    "cache-cell": scenario_cache_cell,
}


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in SCENARIOS:
        print(f"usage: {sys.argv[0]} <{'|'.join(SCENARIOS)}>", file=sys.stderr)
        return 2
    problems = SCENARIOS[sys.argv[1]]()
    if problems:
        for p in problems:
            print("FAIL:", p)
        return 1
    print(f"OK {sys.argv[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
