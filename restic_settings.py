"""Settings dialog UI for restic-box."""

from __future__ import annotations

import dataclasses
import os
import shlex
import shutil
import subprocess
import tempfile
from typing import Callable
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # type: ignore[attr-defined]

import restic_config as cfg_mod
import restic_runner as runner


# ---------------------------------------------------------------------------
# Settings dialog
# ---------------------------------------------------------------------------
class SettingsDialog(Gtk.Dialog):
    def __init__(
        self,
        parent: Gtk.Window | None,
        cfg: cfg_mod.Config,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(title="restic-box Settings", transient_for=parent)
        self.set_default_size(520, 460)
        self.add_button("_Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("_Save", Gtk.ResponseType.OK)

        self._cfg = cfg
        self._on_log: Callable[[str], None] = on_log or (lambda msg: print(msg, flush=True))
        self._rclone_remotes_loaded = False
        self._rclone_remotes_loading = False
        notebook = Gtk.Notebook()
        self.get_content_area().pack_start(notebook, True, True, 0)

        notebook.append_page(self._connection_tab(), Gtk.Label(label="Connection"))
        notebook.append_page(self._security_tab(), Gtk.Label(label="Security"))
        notebook.append_page(self._directories_tab(), Gtk.Label(label="Directories"))
        notebook.append_page(self._options_tab(), Gtk.Label(label="Options"))
        notebook.append_page(self._retention_tab(), Gtk.Label(label="Retention"))

        self.show_all()

    # --- helpers ---

    @staticmethod
    def _labeled_entry(
        label: str, value: str, grid: Gtk.Grid, row: int, toggleable: bool = False
    ) -> tuple[Gtk.Label, Gtk.Entry]:
        lbl = Gtk.Label(label=label, xalign=1.0)
        if toggleable:
            lbl.set_no_show_all(True)
        grid.attach(lbl, 0, row, 1, 1)
        entry = Gtk.Entry()
        entry.set_text(value)
        entry.set_hexpand(True)
        if toggleable:
            entry.set_no_show_all(True)
        grid.attach(entry, 1, row, 1, 1)
        return lbl, entry

    @staticmethod
    def _grid() -> Gtk.Grid:
        g = Gtk.Grid()
        g.set_row_spacing(8)
        g.set_column_spacing(12)
        g.set_border_width(16)
        return g

    # --- connection tab ---

    def _connection_tab(self) -> Gtk.Widget:
        g = self._grid()
        cfg = self._cfg

        g.attach(Gtk.Label(label="Backend:", xalign=1.0), 0, 0, 1, 1)
        self._combo_backend = Gtk.ComboBoxText()
        backend_options = ("sftp", "local", "rclone")
        for opt in backend_options:
            self._combo_backend.append_text(opt)
        active_backend = backend_options.index(cfg.backend) if cfg.backend in backend_options else 0
        self._combo_backend.set_active(active_backend)
        self._combo_backend.set_hexpand(True)
        g.attach(self._combo_backend, 1, 0, 1, 1)

        self._lbl_host, self._e_host = self._labeled_entry("SSH Host:", cfg.ssh_host, g, 1, toggleable=True)
        self._lbl_port, self._e_port = self._labeled_entry("SSH Port:", str(cfg.ssh_port), g, 2, toggleable=True)
        self._lbl_user, self._e_user = self._labeled_entry("SSH User:", cfg.ssh_user, g, 3, toggleable=True)
        self._lbl_key, self._e_key = self._labeled_entry("SSH Key:", cfg.ssh_key, g, 4, toggleable=True)
        self._btn_key = Gtk.Button(label="Browse…")
        self._btn_key.connect("clicked", self._browse_key)
        self._btn_key.set_no_show_all(True)
        g.attach(self._btn_key, 2, 4, 1, 1)

        self._lbl_rclone_remote = Gtk.Label(label="Rclone Remote:", xalign=1.0)
        self._lbl_rclone_remote.set_no_show_all(True)
        g.attach(self._lbl_rclone_remote, 0, 5, 1, 1)
        self._combo_rclone_remote = Gtk.ComboBoxText()
        self._combo_rclone_remote.set_hexpand(True)
        self._combo_rclone_remote.set_no_show_all(True)
        g.attach(self._combo_rclone_remote, 1, 5, 1, 1)
        self._btn_rclone_config = Gtk.Button(label="Configure rclone remotes…")
        self._btn_rclone_config.connect("clicked", self._configure_rclone)
        self._btn_rclone_config.set_no_show_all(True)
        g.attach(self._btn_rclone_config, 2, 5, 1, 1)

        self._lbl_repo = Gtk.Label(label="Repo Path:", xalign=1.0)
        g.attach(self._lbl_repo, 0, 6, 1, 1)
        self._e_repo = Gtk.Entry()
        self._e_repo.set_text(cfg.repo_path)
        self._e_repo.set_hexpand(True)
        g.attach(self._e_repo, 1, 6, 1, 1)
        self._btn_repo_browse = Gtk.Button(label="Browse…")
        self._btn_repo_browse.connect("clicked", self._browse_repo_folder)
        self._btn_repo_browse.set_no_show_all(True)
        g.attach(self._btn_repo_browse, 2, 6, 1, 1)

        self._btn_test = Gtk.Button(label="Test Connection")
        self._btn_test.connect("clicked", self._test_connection)
        self._btn_test.set_no_show_all(True)
        g.attach(self._btn_test, 1, 7, 1, 1)

        self._lbl_test = Gtk.Label(label="")
        self._lbl_test.set_no_show_all(True)
        g.attach(self._lbl_test, 1, 8, 2, 1)

        self._combo_backend.connect("changed", self._on_backend_changed)
        self._on_backend_changed(self._combo_backend)

        return g

    def _on_backend_changed(self, _combo: Gtk.ComboBoxText) -> None:
        backend = self._combo_backend.get_active_text()
        is_sftp = backend == "sftp"
        is_local = backend == "local"
        is_rclone = backend == "rclone"
        for w in (self._lbl_host, self._e_host, self._lbl_port, self._e_port,
                  self._lbl_user, self._e_user, self._lbl_key, self._e_key,
                  self._btn_key):
            w.set_visible(is_sftp)
        for w in (self._btn_test, self._lbl_test):
            w.set_visible(is_sftp or is_rclone)
        for w in (self._lbl_rclone_remote, self._combo_rclone_remote, self._btn_rclone_config):
            w.set_visible(is_rclone)
        if is_rclone and not self._rclone_remotes_loaded:
            self._start_rclone_remotes_load()
        self._lbl_repo.set_label("Path:" if is_rclone else "Repo Path:")
        self._btn_repo_browse.set_visible(is_local)

    def _start_rclone_remotes_load(self, current: str | None = None) -> None:
        if self._rclone_remotes_loading:
            return
        self._rclone_remotes_loading = True
        if current is None:
            current = self._cfg.rclone_remote
        threading.Thread(target=self._load_rclone_remotes_worker, args=(current,), daemon=True).start()

    def _load_rclone_remotes_worker(self, current: str) -> None:
        remotes = runner.list_rclone_remotes()
        if remotes is None:
            try:
                subprocess.Popen(
                    ["notify-send", "-a", "restic-box", "restic-box",
                     "rclone is not installed — install it to use rclone backends"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass
            remotes = []
        GLib.idle_add(self._set_rclone_remotes, remotes, current)

    def _set_rclone_remotes(self, remotes: list[str], current: str) -> bool:
        self._combo_rclone_remote.remove_all()
        self._rclone_remotes_loaded = True
        self._rclone_remotes_loading = False
        current = current.strip().rstrip(":")
        if current and current not in remotes:
            remotes.insert(0, current)
        for remote in remotes:
            self._combo_rclone_remote.append_text(remote)
        if current:
            self._combo_rclone_remote.set_active(remotes.index(current))
        elif remotes:
            self._combo_rclone_remote.set_active(0)
        return False

    def _configure_rclone(self, _btn: Gtk.Button) -> None:
        marker_fd, marker_name = tempfile.mkstemp(prefix="restic-box-rclone-config-")
        os.close(marker_fd)
        marker = Path(marker_name)
        marker.unlink(missing_ok=True)
        shell_cmd = f"rclone config; touch {shlex.quote(str(marker))}"
        terminals = [
            ["x-terminal-emulator", "-e", "sh", "-c", shell_cmd],
            ["gnome-terminal", "--", "sh", "-c", shell_cmd],
            ["kgx", "--", "sh", "-c", shell_cmd],
            ["konsole", "-e", "sh", "-c", shell_cmd],
            ["xfce4-terminal", "-e", f"sh -c {shlex.quote(shell_cmd)}"],
            ["mate-terminal", "-e", f"sh -c {shlex.quote(shell_cmd)}"],
            ["xterm", "-e", "sh", "-c", shell_cmd],
        ]
        for cmd in terminals:
            if shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd)
                except OSError:
                    continue
                current = self._combo_rclone_remote.get_active_text() or ""
                threading.Thread(
                    target=self._refresh_rclone_remotes_after,
                    args=(marker, current),
                    daemon=True,
                ).start()
                return
        marker.unlink(missing_ok=True)
        self._show_error("No terminal emulator found for rclone config.")

    def _refresh_rclone_remotes_after(self, marker: Path, current: str) -> None:
        while not marker.exists():
            time.sleep(0.5)
        marker.unlink(missing_ok=True)
        GLib.idle_add(self._start_rclone_remotes_load, current)

    def _show_error(self, message: str) -> None:
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=message,
        )
        dlg.run()
        dlg.destroy()

    def _pick_path(
        self,
        entry: Gtk.Entry,
        title: str,
        action: Gtk.FileChooserAction,
        initial_folder: str | None = None,
    ) -> None:
        dlg = Gtk.FileChooserDialog(title=title, parent=self, action=action)
        ok_stock = Gtk.STOCK_SAVE if action == Gtk.FileChooserAction.SAVE else Gtk.STOCK_OPEN
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, ok_stock, Gtk.ResponseType.OK)
        start = entry.get_text().strip()
        if action == Gtk.FileChooserAction.SELECT_FOLDER and start:
            dlg.set_filename(start)
        elif initial_folder:
            dlg.set_current_folder(initial_folder)
        if dlg.run() == Gtk.ResponseType.OK:
            entry.set_text(dlg.get_filename())
        dlg.destroy()

    def _browse_repo_folder(self, _btn: Gtk.Button) -> None:
        self._pick_path(self._e_repo, "Select local repository folder", Gtk.FileChooserAction.SELECT_FOLDER)

    def _browse_key(self, _btn: Gtk.Button) -> None:
        self._pick_path(self._e_key, "Select SSH private key", Gtk.FileChooserAction.OPEN, str(Path.home() / ".ssh"))

    def _test_connection(self, _btn: Gtk.Button) -> None:
        self._on_log("[test-connection] button clicked")
        try:
            cfg = self.collect()
        except Exception as e:
            self._on_log(f"[test-connection] collect() failed: {e}")
            return
        self._on_log(f"[test-connection] backend={cfg.backend}")
        self._lbl_test.set_text("Testing…")
        self._btn_test.set_sensitive(False)
        self._on_log("[test-connection] starting thread")
        threading.Thread(target=self._do_test_connection, args=(cfg,), daemon=True).start()

    def _do_test_connection(self, cfg: cfg_mod.Config) -> None:
        self._on_log("[test-connection] thread running")
        try:
            if cfg.backend == "rclone":
                self._do_rclone_test_connection(cfg)
            else:
                self._do_sftp_test_connection(cfg)
        except Exception as e:
            self._on_log(f"[test-connection] unhandled exception: {e}")
            GLib.idle_add(self._finish_test_connection, False)

    def _do_sftp_test_connection(self, cfg: cfg_mod.Config) -> None:
        ok = False
        try:
            # The exact transport the backups use — restic's sftp.command, which
            # opens the server's SFTP subsystem — and the exact same pass/fail
            # rule as the reachability pre-flight the worker runs before every
            # operation: runner.classify_ssh_probe (issue #5, review fixes #4 and
            # #7). A passed test and a real backup mean the same connection: both
            # ask for the subsystem, neither asks for a shell.
            cmd = runner.ssh_probe_command(cfg)
            self._on_log(f"[test-connection] cmd: {' '.join(cmd)}")
            result = subprocess.run(cmd, capture_output=True, text=True,
                                    stdin=subprocess.DEVNULL,
                                    timeout=runner.SSH_PROBE_TIMEOUT)
            self._on_log(f"[test-connection] rc={result.returncode}")
            if result.stdout:
                self._on_log(f"[test-connection] stdout: {result.stdout.strip()}")
            if result.stderr:
                self._on_log(f"[test-connection] stderr: {result.stderr.strip()}")
            ok, reason = runner.classify_ssh_probe(result.returncode, result.stderr)
            if not ok:
                self._on_log(f"[test-connection] {reason}")
        except subprocess.TimeoutExpired:
            self._on_log(f"[test-connection] timed out after {runner.SSH_PROBE_TIMEOUT}s")
        except Exception as e:
            self._on_log(f"[test-connection] exception: {e}")
        self._on_log(f"[test-connection] result: {'OK' if ok else 'FAILED'}")
        GLib.idle_add(self._finish_test_connection, ok)

    def _do_rclone_test_connection(self, cfg: cfg_mod.Config) -> None:
        ok = False
        remote = cfg.rclone_remote.strip().rstrip(":")
        if not remote:
            self._on_log("[test-connection] rclone remote is empty")
            GLib.idle_add(self._finish_test_connection, False)
            return
        cmd = ["rclone", "lsd", f"{remote}:"]
        self._on_log(f"[test-connection] cmd: {' '.join(cmd)}")
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            self._on_log(f"[test-connection] rc={result.returncode}")
            if result.stdout:
                self._on_log(f"[test-connection] stdout: {result.stdout.strip()}")
            if result.stderr:
                self._on_log(f"[test-connection] stderr: {result.stderr.strip()}")
            ok = result.returncode == 0
        except subprocess.TimeoutExpired:
            self._on_log("[test-connection] timed out after 15s")
        except Exception as e:
            self._on_log(f"[test-connection] exception: {e}")
        self._on_log(f"[test-connection] result: {'OK' if ok else 'FAILED'}")
        GLib.idle_add(self._finish_test_connection, ok)

    def _finish_test_connection(self, ok: bool) -> bool:
        self._lbl_test.set_text("Connection OK" if ok else "Connection FAILED")
        self._btn_test.set_sensitive(True)
        return False

    # --- security tab ---

    def _security_tab(self) -> Gtk.Widget:
        g = self._grid()
        cfg = self._cfg

        _, self._e_pwfile = self._labeled_entry("Password File:", cfg.password_file, g, 0)

        btn_browse_pw = Gtk.Button(label="Browse…")
        btn_browse_pw.connect("clicked", self._browse_pwfile)
        g.attach(btn_browse_pw, 2, 0, 1, 1)

        btn_gen = Gtk.Button(label="Generate random password")
        btn_gen.connect("clicked", self._generate_password)
        g.attach(btn_gen, 1, 1, 1, 1)

        self._lbl_pw_status = Gtk.Label(label=self._pw_status_text())
        g.attach(self._lbl_pw_status, 1, 2, 2, 1)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        g.attach(sep, 0, 3, 3, 1)

        note = Gtk.Label()
        note.set_markup(
            "<i>Never use your SSH public key as the restic password.\n"
            "The public key is not secret. Use a randomly generated\n"
            "password stored only in the password file (mode 0600).</i>"
        )
        note.set_xalign(0)
        g.attach(note, 0, 4, 3, 1)

        btn_init = Gtk.Button(label="Initialize Repository (first time only)")
        btn_init.connect("clicked", self._init_repo)
        self._btn_init = btn_init
        g.attach(btn_init, 1, 5, 1, 1)

        self._lbl_init = Gtk.Label(label="")
        g.attach(self._lbl_init, 1, 6, 2, 1)

        return g

    def _pw_status_text(self) -> str:
        exists = cfg_mod.password_file_exists(self._cfg)
        return "Password file: EXISTS" if exists else "Password file: NOT FOUND"

    def _browse_pwfile(self, _btn: Gtk.Button) -> None:
        self._pick_path(self._e_pwfile, "Select password file", Gtk.FileChooserAction.SAVE)

    def _generate_password(self, _btn: Gtk.Button) -> None:
        # Work on a dialog-local copy; never mutate the live application config
        # before the user actually clicks Save.
        local = dataclasses.replace(self._cfg,
                                    password_file=self._e_pwfile.get_text().strip())
        if not local.password_file:
            self._lbl_pw_status.set_text("Choose a password file first")
            return
        p = cfg_mod.password_file_path(local)
        if cfg_mod.password_file_exists(local):
            dlg = Gtk.MessageDialog(
                transient_for=self, flags=0,
                message_type=Gtk.MessageType.WARNING, buttons=Gtk.ButtonsType.OK,
                text="Password file already exists — generation refused.",
            )
            dlg.format_secondary_text(
                f"{p}\n\nThis button creates a brand-new password. Overwriting it "
                "would not change an existing repository's password (that is a "
                "separate key-management step) and would make the current "
                "backups unreadable. Your existing password file was left "
                "untouched."
            )
            dlg.run()
            dlg.destroy()
            self._lbl_pw_status.set_text("Password file: EXISTS (unchanged)")
            return
        try:
            pw = cfg_mod.generate_password(local)
        except FileExistsError:
            self._lbl_pw_status.set_text("Password file appeared — not overwritten")
        except OSError as exc:
            self._show_error(f"Could not create password file: {exc}")
        else:
            self._lbl_pw_status.set_text(f"Generated & saved ({len(pw)} chars)")

    def _init_repo(self, _btn: Gtk.Button) -> None:
        # Issue #11: collect() reads GTK widgets and must run on the main
        # thread. Collect here, then hand the worker a plain Config; the
        # worker only reports back through GLib.idle_add.
        cfg = self.collect()
        self._btn_init.set_sensitive(False)  # no repeated init clicks mid-flight
        self._lbl_init.set_text("Initializing…")
        threading.Thread(target=self._do_init_repo, args=(cfg,), daemon=True).start()

    def _do_init_repo(self, cfg: cfg_mod.Config) -> None:
        # Review fix #2: EVERYTHING that can raise — the diagnostic prints and
        # URL building included — lives inside the try, and the completion
        # handoff runs exactly once on both success and failure. An early
        # exception used to kill the worker thread before _init_repo_done(),
        # leaving the Initialize button disabled and the label stuck on
        # "Initializing…" with no way to retry.
        msg = "Init failed"
        try:
            print(f"[init-repo] repo: {runner.repo_url(cfg)}", flush=True)
            print(f"[init-repo] password-file: {cfg_mod.password_file_path(cfg)} exists={cfg_mod.password_file_exists(cfg)}", flush=True)
            def on_line(line: str) -> None:
                print(f"[init-repo] {line}", flush=True)
            rc, _out = runner.init_repo(cfg, on_output=on_line)
            msg = "Init OK" if rc == 0 else f"Init failed (rc={rc})"
        except Exception as exc:  # e.g. invalid connection settings: report, don't die silently
            msg = f"Init failed: {exc}"
        GLib.idle_add(self._init_repo_done, msg)

    def _init_repo_done(self, msg: str) -> bool:
        """Main-thread completion: report and allow a retry."""
        self._lbl_init.set_text(msg)
        self._btn_init.set_sensitive(True)
        return False  # GLib source removed

    # --- directories tab ---

    def _directories_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(12)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(200)

        self._dir_store = Gtk.ListStore(bool, str, str)  # enabled, path, excludes
        for d in self._cfg.directories:
            self._dir_store.append([d.enabled, d.path, ",".join(d.excludes)])

        tv = Gtk.TreeView(model=self._dir_store)

        toggle_r = Gtk.CellRendererToggle()
        toggle_r.connect("toggled", self._on_dir_toggled)
        col_en = Gtk.TreeViewColumn("On", toggle_r, active=0)
        tv.append_column(col_en)

        text_r = Gtk.CellRendererText()
        text_r.set_property("editable", True)
        text_r.connect("edited", lambda r, path, text: self._dir_store.set_value(
            self._dir_store.get_iter_from_string(path), 1, text))
        tv.append_column(Gtk.TreeViewColumn("Directory", text_r, text=1))

        excl_r = Gtk.CellRendererText()
        excl_r.set_property("editable", True)
        excl_r.set_property("placeholder-text", "comma-separated globs")
        excl_r.connect("edited", lambda r, path, text: self._dir_store.set_value(
            self._dir_store.get_iter_from_string(path), 2, text))
        tv.append_column(Gtk.TreeViewColumn("Excludes", excl_r, text=2))

        scroll.add(tv)
        self._dir_tv = tv
        box.pack_start(scroll, True, True, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_add = Gtk.Button(label="Add Directory…")
        btn_add.connect("clicked", self._add_directory)
        btn_add_file = Gtk.Button(label="Add File…")
        btn_add_file.connect("clicked", self._add_file)
        btn_remove = Gtk.Button(label="Remove Selected")
        btn_remove.connect("clicked", self._remove_directory)
        self._btn_excl_file = Gtk.Button(label="Add Exclude File(s)…")
        self._btn_excl_file.set_sensitive(False)
        self._btn_excl_file.connect("clicked", self._add_exclude_files)
        self._btn_excl_folder = Gtk.Button(label="Add Exclude Folder…")
        self._btn_excl_folder.set_sensitive(False)
        self._btn_excl_folder.connect("clicked", self._add_exclude_folder)
        btn_row.pack_start(btn_add, False, False, 0)
        btn_row.pack_start(btn_add_file, False, False, 0)
        btn_row.pack_start(btn_remove, False, False, 0)
        btn_row.pack_start(self._btn_excl_file, False, False, 0)
        btn_row.pack_start(self._btn_excl_folder, False, False, 0)
        box.pack_start(btn_row, False, False, 0)

        tv.get_selection().connect("changed", self._on_dir_selection_changed)

        return box

    def _on_dir_toggled(self, _renderer: Gtk.CellRendererToggle, path: str) -> None:
        it = self._dir_store.get_iter_from_string(path)
        val = self._dir_store.get_value(it, 0)
        self._dir_store.set_value(it, 0, not val)

    def _add_directory(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Select directory to back up",
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        if dlg.run() == Gtk.ResponseType.OK:
            self._dir_store.append([True, dlg.get_filename(), ""])
        dlg.destroy()

    def _add_file(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Select file to back up",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        if dlg.run() == Gtk.ResponseType.OK:
            self._dir_store.append([True, dlg.get_filename(), ""])
        dlg.destroy()

    def _remove_directory(self, _btn: Gtk.Button) -> None:
        sel = self._dir_tv.get_selection()
        model, it = sel.get_selected()
        if it:
            model.remove(it)

    def _on_dir_selection_changed(self, sel: Gtk.TreeSelection) -> None:
        _model, it = sel.get_selected()
        sensitive = it is not None
        self._btn_excl_file.set_sensitive(sensitive)
        self._btn_excl_folder.set_sensitive(sensitive)

    def _append_excludes(self, it: Gtk.TreeIter, paths: list[str]) -> None:
        existing = self._dir_store.get_value(it, 2)
        parts = [e.strip() for e in existing.split(",") if e.strip()]
        for p in paths:
            if p not in parts:
                parts.append(p)
        self._dir_store.set_value(it, 2, ",".join(parts))

    def _add_exclude_files(self, _btn: Gtk.Button) -> None:
        _model, it = self._dir_tv.get_selection().get_selected()
        if not it:
            return
        dlg = Gtk.FileChooserDialog(
            title="Select file(s) to exclude",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.set_select_multiple(True)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                        Gtk.STOCK_OK, Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            self._append_excludes(it, dlg.get_filenames())
        dlg.destroy()

    def _add_exclude_folder(self, _btn: Gtk.Button) -> None:
        _model, it = self._dir_tv.get_selection().get_selected()
        if not it:
            return
        dlg = Gtk.FileChooserDialog(
            title="Select folder to exclude",
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                        Gtk.STOCK_OK, Gtk.ResponseType.OK)
        if dlg.run() == Gtk.ResponseType.OK:
            self._append_excludes(it, [dlg.get_filename()])
        dlg.destroy()

    # --- options tab ---

    def _options_tab(self) -> Gtk.Widget:
        g = self._grid()
        cfg = self._cfg

        g.attach(Gtk.Label(label="Compression:", xalign=1.0), 0, 0, 1, 1)
        self._combo_comp = Gtk.ComboBoxText()
        for opt in ("off", "auto", "max"):
            self._combo_comp.append_text(opt)
        self._combo_comp.set_active(["off", "auto", "max"].index(cfg.compression))
        self._combo_comp.set_hexpand(True)
        g.attach(self._combo_comp, 1, 0, 1, 1)

        self._chk_startup = Gtk.CheckButton(label="Backup on startup")
        self._chk_startup.set_active(cfg.backup_on_startup)
        g.attach(self._chk_startup, 1, 1, 1, 1)

        self._chk_inhibit = Gtk.CheckButton(label="Inhibit sleep during backup/check")
        self._chk_inhibit.set_active(cfg.inhibit_sleep)
        g.attach(self._chk_inhibit, 1, 2, 1, 1)

        g.attach(Gtk.Label(label="Auto-backup:", xalign=1.0), 0, 3, 1, 1)
        self._combo_bsched = Gtk.ComboBoxText()
        for opt in ("disabled", "interval", "daily"):
            self._combo_bsched.append_text(opt)
        self._combo_bsched.set_active(["disabled", "interval", "daily"].index(cfg.backup_schedule))
        g.attach(self._combo_bsched, 1, 3, 1, 1)

        self._lbl_binterval = Gtk.Label(label="Interval (h):", xalign=1.0)
        self._lbl_binterval.set_no_show_all(True)
        g.attach(self._lbl_binterval, 0, 4, 1, 1)
        self._spin_binterval = Gtk.SpinButton.new_with_range(1, 168, 1)
        self._spin_binterval.set_value(cfg.backup_interval_hours)
        self._spin_binterval.set_no_show_all(True)
        g.attach(self._spin_binterval, 1, 4, 1, 1)

        self._lbl_bdailyhour = Gtk.Label(label="Run at hour:", xalign=1.0)
        self._lbl_bdailyhour.set_no_show_all(True)
        g.attach(self._lbl_bdailyhour, 0, 5, 1, 1)
        self._spin_bdailyhour = Gtk.SpinButton.new_with_range(0, 23, 1)
        self._spin_bdailyhour.set_value(cfg.backup_daily_hour)
        self._spin_bdailyhour.set_no_show_all(True)
        g.attach(self._spin_bdailyhour, 1, 5, 1, 1)

        def _on_bsched_changed(_combo: Gtk.ComboBoxText) -> None:
            sel = self._combo_bsched.get_active_text()
            self._lbl_binterval.set_visible(sel == "interval")
            self._spin_binterval.set_visible(sel == "interval")
            self._lbl_bdailyhour.set_visible(sel == "daily")
            self._spin_bdailyhour.set_visible(sel == "daily")
        self._combo_bsched.connect("changed", _on_bsched_changed)
        _on_bsched_changed(self._combo_bsched)

        g.attach(Gtk.Label(label="Check interval:", xalign=1.0), 0, 6, 1, 1)
        self._combo_interval = Gtk.ComboBoxText()
        for opt in ("daily", "weekly"):
            self._combo_interval.append_text(opt)
        self._combo_interval.set_active(0 if cfg.check_interval == "daily" else 1)
        g.attach(self._combo_interval, 1, 6, 1, 1)

        _days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        self._lbl_day = Gtk.Label(label="Check day:", xalign=1.0)
        self._lbl_day.set_no_show_all(True)
        g.attach(self._lbl_day, 0, 7, 1, 1)
        self._combo_day = Gtk.ComboBoxText()
        for d in _days:
            self._combo_day.append_text(d)
        self._combo_day.set_active(cfg.check_day)
        self._combo_day.set_no_show_all(True)
        g.attach(self._combo_day, 1, 7, 1, 1)

        g.attach(Gtk.Label(label="Auto-split (GiB):", xalign=1.0), 0, 12, 1, 1)
        self._spin_split = Gtk.SpinButton.new_with_range(0, 100000, 10)
        self._spin_split.set_value(cfg.split_threshold_gib)
        self._spin_split.set_tooltip_text(
            "0 = off. Plans are saved and reused on later runs (stable unit path "
            "sets, so restic keeps finding parent snapshots). Only units that "
            "grow a lot are reshuffled.")
        g.attach(self._spin_split, 1, 12, 1, 1)

        self._lbl_split_drift = Gtk.Label(label="Re-split when a unit grows past x:", xalign=1.0)
        self._lbl_split_drift.set_tooltip_text(
            "Hysteresis factor: a saved unit is only repacked or re-split when its "
            "current size reaches this multiple of the auto-split threshold. "
            "Lower = more eager reshuffling, higher = more stable plans.")
        g.attach(self._lbl_split_drift, 0, 13, 1, 1)
        self._spin_split_drift = Gtk.SpinButton.new_with_range(1.5, 10, 0.5)
        self._spin_split_drift.set_digits(1)
        self._spin_split_drift.set_value(getattr(cfg, "split_drift_factor", 2.0))
        g.attach(self._spin_split_drift, 1, 13, 1, 1)

        self._btn_split_reset = Gtk.Button(label="Reset split plan")
        self._btn_split_reset.set_tooltip_text(
            "Delete saved split plans. The next backup computes fresh ones — useful "
            "as a manual 'defrag' after plans have fragmented.")
        g.attach(self._btn_split_reset, 2, 13, 1, 1)
        self._btn_split_reset.connect("clicked", self._reset_split_plans)

        self._lbl_split_note = Gtk.Label(
            "<i>Large sources are split into independent snapshots — finished units "
            "are restorable, and an interrupted unit only re-uploads the missing "
            "data. Existing backups are used as parents for deduplication.</i>",
            use_markup=True, wrap=True, xalign=0.0)
        self._lbl_split_note.set_no_show_all(False)
        g.attach(self._lbl_split_note, 1, 14, 2, 1)

        g.attach(Gtk.Label(label="Check hour:", xalign=1.0), 0, 8, 1, 1)
        self._spin_hour = Gtk.SpinButton.new_with_range(0, 23, 1)
        self._spin_hour.set_value(cfg.check_hour)
        g.attach(self._spin_hour, 1, 8, 1, 1)

        def _on_interval_changed(_combo: Gtk.ComboBoxText) -> None:
            weekly = self._combo_interval.get_active_text() == "weekly"
            self._lbl_day.set_visible(weekly)
            self._combo_day.set_visible(weekly)
        self._combo_interval.connect("changed", _on_interval_changed)
        _on_interval_changed(self._combo_interval)

        self._chk_subset = Gtk.CheckButton(label="Read data subset during check")
        self._chk_subset.set_active(cfg.check_read_data_subset)
        g.attach(self._chk_subset, 1, 9, 1, 1)

        self._chk_check_cache = Gtk.CheckButton(label="Reuse cache for check")
        self._chk_check_cache.set_active(getattr(cfg, "check_with_cache", True))
        self._chk_check_cache.set_tooltip_text(
            "On (default): restic check reuses the metadata cache (snapshots, index "
            "files, tree packs) that backups already download, instead of fetching "
            "it all again over the network and throwing it away — much faster over "
            "SFTP. Data sampled by the read-data subset is always read fresh from "
            "the repository, and cached data is always re-verified against its hash.")
        g.attach(self._chk_check_cache, 2, 9, 1, 1)

        self._lbl_subset = Gtk.Label(label="Subsets total:", xalign=1.0)
        g.attach(self._lbl_subset, 0, 10, 1, 1)
        self._spin_subset = Gtk.SpinButton.new_with_range(10, 1000, 10)
        self._spin_subset.set_value(cfg.check_subset_total)
        g.attach(self._spin_subset, 1, 10, 1, 1)

        self._lbl_subset_note = Gtk.Label(xalign=0.0)
        self._lbl_subset_note.set_markup(
            f"<i>Verifies 1/N of stored data per check — cycles through everything over N checks.\n"
            f"Next check: subset {cfg.check_subset_current}/{cfg.check_subset_total}.</i>"
        )
        g.attach(self._lbl_subset_note, 0, 11, 3, 1)

        def _on_subset_toggled(_chk: Gtk.CheckButton) -> None:
            on = self._chk_subset.get_active()
            self._lbl_subset.set_sensitive(on)
            self._spin_subset.set_sensitive(on)
            self._lbl_subset_note.set_sensitive(on)
        self._chk_subset.connect("toggled", _on_subset_toggled)
        _on_subset_toggled(self._chk_subset)

        g.attach(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL), 0, 15, 3, 1)

        self._chk_ignore_inode = Gtk.CheckButton(label="Ignore inode changes (CIFS / network shares)")
        self._chk_ignore_inode.set_active(cfg.ignore_inode)
        self._chk_ignore_inode.set_tooltip_text(
            "Network shares (CIFS/SMB, NFS) can renumber inodes and bump ctime on "
            "remount or even mid-run, making restic treat unchanged files as new. On "
            "subsequent backups this shows up as full-read churn: every file is "
            "re-read from the local mount and unchanged data is re-uploaded. Adds "
            "--ignore-inode so change detection ignores inode number and ctime, "
            "relying on size + mtime instead."
        )
        g.attach(self._chk_ignore_inode, 1, 16, 2, 1)

        self._chk_ignore_ctime = Gtk.CheckButton(label="Ignore ctime changes only")
        self._chk_ignore_ctime.set_active(cfg.ignore_ctime)
        self._chk_ignore_ctime.set_tooltip_text(
            "Adds --ignore-ctime: ignore only ctime changes when detecting modified "
            "files. Use it when ctime churns but inode numbers stay stable. "
            "--ignore-inode above already ignores ctime too, so enabling both is "
            "redundant but harmless."
        )
        g.attach(self._chk_ignore_ctime, 1, 17, 2, 1)

        return g

    def _reset_split_plans(self, _btn: Gtk.Button) -> None:
        """Manual 'defrag': drop saved split plans so the next run rebuilds them."""
        plan_dir = cfg_mod.CONFIG_DIR / "split-plans"
        n = 0
        for f in plan_dir.glob("*.json"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        dlg = Gtk.MessageDialog(
            transient_for=self, flags=0,
            message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.OK,
            text=(f"Deleted {n} saved split plan(s)." if n
                  else "No saved split plans found."),
        )
        dlg.format_secondary_text(
            "The next backup will compute fresh plans; unit path sets and restic "
            "parent snapshots may change once for the affected units.")
        dlg.run()
        dlg.destroy()

    # --- retention tab ---

    def _retention_tab(self) -> Gtk.Widget:
        g = self._grid()
        cfg = self._cfg

        self._chk_retention = Gtk.CheckButton(label="Enable automatic retention (forget + prune after each backup)")
        self._chk_retention.set_active(cfg.retention_enabled)
        g.attach(self._chk_retention, 0, 0, 3, 1)

        note = Gtk.Label()
        note.set_markup(
            "<i>Keeps snapshots within the specified age of the newest snapshot in each\n"
            "snapshot group. All older snapshots are forgotten and their data pruned.\n"
            "Set only the components you need — zero values are omitted. Units restic\n"
            "accepts are years, months, days, hours.</i>"
        )
        note.set_xalign(0)
        g.attach(note, 0, 1, 3, 1)

        # Review fix #3: the ownership policy and restic's real default
        # grouping + window semantics (verified against real restic in
        # tests/test_retention_scope.py) are stated explicitly so enabling
        # retention is an informed decision.
        policy = Gtk.Label()
        policy.set_markup(
            "<b>Ownership:</b> restic-box manages the whole repository it is configured "
            "with.\n"
            "Retention sends no host/path/tag filters, so every snapshot in that "
            "repository\n"
            "is subject to the age window — including ones stored by other tools or "
            "machines if\n"
            "you share the repository.\n"
            "<b>Grouping:</b> snapshots are grouped by (host, paths); tags only count if "
            "--group-by\n"
            "tag is asked for, which restic-box never does. The window is measured "
            "per group,\n"
            "from that group's own newest snapshot; older ones in the group are "
            "forgotten and pruned.\n"
            "<b>Note:</b> a path you later remove from the source list keeps its newest "
            "snapshot\n"
            "forever — remove it with Forget + Prune in the snapshot browser."
        )
        policy.set_xalign(0)
        policy.set_line_wrap(True)
        g.attach(policy, 0, 7, 3, 1)

        fields = [("Years:", "retention_years"), ("Months:", "retention_months"),
                  ("Days:", "retention_days"),  ("Hours:", "retention_hours")]
        self._retention_spins: dict[str, Gtk.SpinButton] = {}
        for row, (label, attr) in enumerate(fields, start=2):
            lbl = Gtk.Label(label=label, xalign=1.0)
            g.attach(lbl, 0, row, 1, 1)
            spin = Gtk.SpinButton.new_with_range(0, 999, 1)
            spin.set_value(getattr(cfg, attr))
            g.attach(spin, 1, row, 1, 1)
            self._retention_spins[attr] = spin

        self._lbl_retention_preview = Gtk.Label(xalign=0.0)
        g.attach(self._lbl_retention_preview, 0, 6, 3, 1)

        def _update_preview(*_) -> None:
            parts = [(int(self._retention_spins[a].get_value()), u)
                     for a, u in [("retention_years","y"),("retention_months","m"),
                                   ("retention_days","d"),("retention_hours","h")]]
            dur = "".join(f"{v}{u}" for v, u in parts if v > 0)
            if dur:
                self._lbl_retention_preview.set_markup(f"<i>--keep-within {dur}</i>")
            else:
                self._lbl_retention_preview.set_markup("<i>No duration set — retention will do nothing.</i>")

        for spin in self._retention_spins.values():
            spin.connect("value-changed", _update_preview)
        _update_preview()

        def _on_retention_toggled(_chk: Gtk.CheckButton) -> None:
            on = self._chk_retention.get_active()
            for spin in self._retention_spins.values():
                spin.set_sensitive(on)
            self._lbl_retention_preview.set_sensitive(on)
        self._chk_retention.connect("toggled", _on_retention_toggled)
        _on_retention_toggled(self._chk_retention)

        return g

    # --- collect ---

    def collect(self) -> cfg_mod.Config:
        try:
            port = int(self._e_port.get_text().strip())
        except ValueError:
            port = self._cfg.ssh_port
        rclone_remote = self._combo_rclone_remote.get_active_text()
        if rclone_remote is None:
            rclone_remote = self._cfg.rclone_remote

        dirs = [
            cfg_mod.Directory(
                path=row[1],
                excludes=[e.strip() for e in row[2].split(",") if e.strip()],
                enabled=row[0],
            )
            for row in self._dir_store
        ]

        return dataclasses.replace(
            self._cfg,
            backend=self._combo_backend.get_active_text() or "sftp",
            ssh_host=self._e_host.get_text().strip(),
            ssh_port=port,
            ssh_user=self._e_user.get_text().strip(),
            ssh_key=self._e_key.get_text().strip(),
            rclone_remote=rclone_remote.strip().rstrip(":"),
            repo_path=self._e_repo.get_text().strip(),
            password_file=self._e_pwfile.get_text().strip(),
            compression=self._combo_comp.get_active_text() or "max",
            backup_on_startup=self._chk_startup.get_active(),
            inhibit_sleep=self._chk_inhibit.get_active(),
            ignore_inode=self._chk_ignore_inode.get_active(),
            ignore_ctime=self._chk_ignore_ctime.get_active(),
            split_threshold_gib=int(self._spin_split.get_value()),
            split_drift_factor=float(self._spin_split_drift.get_value()),
            backup_schedule=self._combo_bsched.get_active_text() or "disabled",
            backup_interval_hours=int(self._spin_binterval.get_value()),
            backup_daily_hour=int(self._spin_bdailyhour.get_value()),
            check_interval=self._combo_interval.get_active_text() or "daily",
            check_day=self._combo_day.get_active(),
            check_hour=int(self._spin_hour.get_value()),
            check_read_data_subset=self._chk_subset.get_active(),
            check_subset_total=int(self._spin_subset.get_value()),
            check_with_cache=self._chk_check_cache.get_active(),
            retention_enabled=self._chk_retention.get_active(),
            retention_years=int(self._retention_spins["retention_years"].get_value()),
            retention_months=int(self._retention_spins["retention_months"].get_value()),
            retention_days=int(self._retention_spins["retention_days"].get_value()),
            retention_hours=int(self._retention_spins["retention_hours"].get_value()),
            directories=dirs,
        )
