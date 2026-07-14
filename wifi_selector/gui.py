"""A small, dependency-free desktop GUI for wifi_selector (Tkinter).

This is the "double-click to run" front end. It reuses the *exact* same pipeline
components as the CLI — :class:`~wifi_selector.scanner.WlanSession`,
:class:`~wifi_selector.scanner.Scanner`, :class:`~wifi_selector.scoring.Scorer`,
:class:`~wifi_selector.connector.Connector`,
:class:`~wifi_selector.verifier.Verifier` — so there is no second
implementation to keep in sync.

Design notes
------------
* **Zero extra dependencies.** Tkinter ships with CPython on Windows.
* **Responsive UI.** All WLAN work runs on a background ``threading.Thread``;
  results and log lines are handed back to the Tk main thread through a
  :class:`queue.Queue` polled with ``root.after`` (Tk widgets may only be
  touched from the main thread).
* **Live log.** A :class:`logging.Handler` funnels the pipeline's existing log
  messages into the on-screen log pane, so the GUI shows the same narrative the
  CLI prints.

Run it with::

    python -m wifi_selector.gui          # or double-click "Run WiFi Selector.bat"
"""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from .config import AppConfig
from .connector import Connector
from .exceptions import WifiSelectorError
from .logger import LOGGER_NAME
from .models import RankedCandidate
from .scanner import Scanner, WlanSession
from .scoring import CandidateFilter, Scorer
from .utils import normalize_bssid
from .verifier import Verifier

_PLACEHOLDER_SSID = "\x00scan-only"  # satisfies AppConfig for broadcast scans


class _QueueLogHandler(logging.Handler):
    """A logging handler that pushes formatted records onto a Queue."""

    def __init__(self, sink: "queue.Queue[tuple[str, Any]]") -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._sink.put(("log", self.format(record)))
        except Exception:  # noqa: BLE001 - logging must never raise
            pass


class WifiSelectorApp:
    """The Tkinter application window."""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.queue: "queue.Queue[tuple[str, Any]]" = queue.Queue()
        self.ranked: list[RankedCandidate] = []
        self.row_to_bssid: dict[str, str] = {}
        self.bssid_to_ranked: dict[str, RankedCandidate] = {}
        self._busy = False

        root.title("Wi-Fi Best BSSID Selector")
        root.minsize(820, 560)

        self._build_widgets()
        self._install_log_handler()
        self._poll_queue()

        # Kick off an initial SSID discovery so the picker is populated.
        self.root.after(300, self.on_refresh_ssids)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_widgets(self) -> None:
        pad = {"padx": 6, "pady": 4}

        # --- top: adapter / current connection -------------------------
        top = ttk.LabelFrame(self.root, text="Adapter")
        top.pack(fill="x", **pad)
        self.adapter_var = tk.StringVar(value="(scanning…)")
        self.current_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.adapter_var).pack(anchor="w", padx=8, pady=2)
        ttk.Label(top, textvariable=self.current_var).pack(anchor="w", padx=8, pady=2)

        # --- controls --------------------------------------------------
        ctrl = ttk.LabelFrame(self.root, text="Target & options")
        ctrl.pack(fill="x", **pad)

        ttk.Label(ctrl, text="SSID:").grid(row=0, column=0, sticky="w", padx=6, pady=6)
        self.ssid_var = tk.StringVar()
        self.ssid_combo = ttk.Combobox(ctrl, textvariable=self.ssid_var, width=30)
        self.ssid_combo.grid(row=0, column=1, sticky="w", padx=6, pady=6)

        self.refresh_btn = ttk.Button(ctrl, text="Refresh SSIDs", command=self.on_refresh_ssids)
        self.refresh_btn.grid(row=0, column=2, padx=6, pady=6)

        ttk.Label(ctrl, text="Min RSSI (dBm):").grid(row=0, column=3, sticky="e", padx=6)
        self.min_rssi_var = tk.IntVar(value=-85)
        ttk.Spinbox(ctrl, from_=-100, to=-30, textvariable=self.min_rssi_var, width=6).grid(
            row=0, column=4, sticky="w", padx=6
        )

        self.reconnect_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            ctrl, text="Reconnect even if already best", variable=self.reconnect_var
        ).grid(row=1, column=1, columnspan=2, sticky="w", padx=6)

        self.dryrun_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            ctrl, text="Dry run (never actually connect)", variable=self.dryrun_var
        ).grid(row=1, column=3, columnspan=2, sticky="w", padx=6)

        # --- action buttons -------------------------------------------
        actions = ttk.Frame(self.root)
        actions.pack(fill="x", **pad)
        self.scan_btn = ttk.Button(actions, text="1 · Scan & Rank", command=self.on_scan)
        self.scan_btn.pack(side="left", padx=6)
        self.connect_btn = ttk.Button(
            actions, text="2 · Connect to Best / Selected", command=self.on_connect,
            state="disabled",
        )
        self.connect_btn.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(actions, mode="indeterminate", length=180)
        self.progress.pack(side="right", padx=6)

        # --- ranking table --------------------------------------------
        table_frame = ttk.LabelFrame(self.root, text="Ranked BSSIDs (best first)")
        table_frame.pack(fill="both", expand=True, **pad)
        cols = ("rank", "bssid", "score", "rssi", "band", "chan", "phy", "clients", "util")
        headings = {
            "rank": "#", "bssid": "BSSID", "score": "Score", "rssi": "RSSI",
            "band": "Band", "chan": "Ch/Width", "phy": "PHY",
            "clients": "Clients", "util": "Util",
        }
        widths = {
            "rank": 34, "bssid": 150, "score": 60, "rssi": 60, "band": 70,
            "chan": 90, "phy": 90, "clients": 60, "util": 55,
        }
        self.tree = ttk.Treeview(table_frame, columns=cols, show="headings", height=8)
        for c in cols:
            self.tree.heading(c, text=headings[c])
            self.tree.column(c, width=widths[c], anchor="center")
        self.tree.column("bssid", anchor="w")
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        yscroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.bind("<Double-1>", lambda _e: self.on_connect())

        # --- log pane --------------------------------------------------
        log_frame = ttk.LabelFrame(self.root, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = tk.Text(log_frame, height=9, wrap="word", state="disabled")
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        log_scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=log_scroll.set)

        # --- status bar ------------------------------------------------
        self.status_var = tk.StringVar(value="Ready.")
        status = ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w")
        status.pack(fill="x", side="bottom")

        note = (
            "Note: Windows connects to an SSID/profile; the desired BSSID is a "
            "restriction, not a guarantee (WLAN AutoConfig / AX200 driver may override). "
            "Enterprise SSIDs need an existing Windows profile."
        )
        ttk.Label(self.root, text=note, wraplength=800, foreground="#666").pack(
            fill="x", side="bottom", padx=8, pady=2
        )

    # ------------------------------------------------------------------
    # Logging bridge
    # ------------------------------------------------------------------
    def _install_log_handler(self) -> None:
        logger = logging.getLogger(LOGGER_NAME)
        # Replace any stderr handler (harmless/None under pythonw) with ours.
        logger.handlers.clear()
        handler = _QueueLogHandler(self.queue)
        handler.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    # ------------------------------------------------------------------
    # Queue pump (runs on the Tk main thread)
    # ------------------------------------------------------------------
    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                self._handle_message(kind, payload)
        except queue.Empty:
            pass
        self.root.after(120, self._poll_queue)

    def _handle_message(self, kind: str, payload: Any) -> None:
        if kind == "log":
            self._append_log(payload)
        elif kind == "status":
            self.status_var.set(payload)
        elif kind == "adapter":
            self.adapter_var.set(payload)
        elif kind == "current":
            self.current_var.set(payload)
        elif kind == "ssids":
            self._populate_ssids(payload)
        elif kind == "ranked":
            self._populate_ranking(payload)
        elif kind == "error":
            messagebox.showerror("Wi-Fi Selector", payload)
        elif kind == "info":
            messagebox.showinfo("Wi-Fi Selector", payload)
        elif kind == "done":
            self._set_busy(False)

    # ------------------------------------------------------------------
    # UI state helpers
    # ------------------------------------------------------------------
    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.scan_btn.configure(state=state)
        self.refresh_btn.configure(state=state)
        if busy:
            self.connect_btn.configure(state="disabled")
            self.progress.start(12)
        else:
            self.progress.stop()
            if self.ranked:
                self.connect_btn.configure(state="normal")

    def _populate_ssids(self, ssids: list[str]) -> None:
        self.ssid_combo.configure(values=ssids)
        if ssids and not self.ssid_var.get():
            self.ssid_var.set(ssids[0])
        self.status_var.set(f"Found {len(ssids)} SSID(s).")

    def _populate_ranking(self, ranked: list[RankedCandidate]) -> None:
        self.ranked = ranked
        self.row_to_bssid.clear()
        self.bssid_to_ranked.clear()
        self.tree.delete(*self.tree.get_children())
        for i, r in enumerate(ranked, start=1):
            c = r.candidate
            load = c.ies.bss_load
            clients = load.station_count if load else "n/a"
            util = f"{load.channel_utilization_pct:.0f}%" if load else "n/a"
            chan = f"{c.channel}/{c.channel_width_mhz}MHz" if c.channel_width_mhz else str(c.channel)
            item = self.tree.insert(
                "", "end",
                values=(i, c.bssid, f"{r.score.total:.1f}", f"{c.rssi_dbm}",
                        c.band, chan, c.phy_type.label, clients, util),
            )
            self.row_to_bssid[item] = c.bssid
            self.bssid_to_ranked[c.bssid] = r
        if ranked:
            first = self.tree.get_children()[0]
            self.tree.selection_set(first)
            self.status_var.set(f"Ranked {len(ranked)} BSSID(s). Best: {ranked[0].candidate.bssid}")
        else:
            self.status_var.set("No candidates survived filtering.")

    # ------------------------------------------------------------------
    # Config assembly
    # ------------------------------------------------------------------
    def _make_config(self, target_ssid: str, *, dry_run: bool = False) -> AppConfig:
        return AppConfig(
            target_ssid=target_ssid,
            min_rssi_dbm=int(self.min_rssi_var.get()),
            reconnect_if_best=bool(self.reconnect_var.get()),
            dry_run=dry_run,
            log_level="INFO",
        )

    # ------------------------------------------------------------------
    # Button handlers (spawn workers)
    # ------------------------------------------------------------------
    def on_refresh_ssids(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.status_var.set("Scanning for nearby networks…")
        threading.Thread(target=self._worker_refresh, daemon=True).start()

    def on_scan(self) -> None:
        if self._busy:
            return
        ssid = self.ssid_var.get().strip()
        if not ssid:
            messagebox.showwarning("Wi-Fi Selector", "Enter or pick a target SSID first.")
            return
        self._set_busy(True)
        self.status_var.set(f"Scanning and ranking BSSIDs of {ssid!r}…")
        cfg = self._make_config(ssid, dry_run=bool(self.dryrun_var.get()))
        threading.Thread(target=self._worker_scan, args=(cfg,), daemon=True).start()

    def on_connect(self) -> None:
        if self._busy or not self.ranked:
            return
        selection = self.tree.selection()
        if selection:
            bssid = self.row_to_bssid.get(selection[0])
            ranked = self.bssid_to_ranked.get(bssid) if bssid else None
        else:
            ranked = self.ranked[0]
        if ranked is None:
            ranked = self.ranked[0]

        ssid = ranked.candidate.ssid
        dry = bool(self.dryrun_var.get())
        cfg = self._make_config(ssid, dry_run=dry)
        self._set_busy(True)
        self.status_var.set(f"Connecting to {ranked.candidate.bssid}…")
        threading.Thread(
            target=self._worker_connect, args=(cfg, ranked), daemon=True
        ).start()

    # ------------------------------------------------------------------
    # Workers (run OFF the Tk thread — must only touch self.queue)
    # ------------------------------------------------------------------
    def _worker_refresh(self) -> None:
        try:
            cfg = AppConfig(target_ssid=_PLACEHOLDER_SSID)
            with WlanSession(cfg) as session:
                self.queue.put(("adapter", f"Adapter: {session.adapter.description}"))
                self._emit_current(session)
                scanner = Scanner(session, cfg)
                scanner.scan(directed=False)
                ssids = scanner.list_visible_ssids()
            self.queue.put(("ssids", ssids))
        except WifiSelectorError as exc:
            self.queue.put(("error", f"Scan failed: {exc}"))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"Unexpected error: {exc}"))
        finally:
            self.queue.put(("done", None))

    def _worker_scan(self, cfg: AppConfig) -> None:
        try:
            with WlanSession(cfg) as session:
                self.queue.put(("adapter", f"Adapter: {session.adapter.description}"))
                self._emit_current(session)
                scanner = Scanner(session, cfg)
                scanner.scan(directed=True)
                candidates = scanner.collect_candidates()
                survivors = CandidateFilter(cfg).apply(candidates)
                ranked = Scorer(cfg).rank(survivors)
            self.queue.put(("ranked", ranked))
        except WifiSelectorError as exc:
            self.queue.put(("ranked", []))
            self.queue.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"Unexpected error: {exc}"))
        finally:
            self.queue.put(("done", None))

    def _worker_connect(self, cfg: AppConfig, ranked: RankedCandidate) -> None:
        try:
            with WlanSession(cfg) as session:
                connector = Connector(session, cfg)
                associated = connector.connect(ranked.candidate)
                if cfg.dry_run:
                    self.queue.put(("info", "[dry run] Would connect — no change made."))
                    return
                if not associated:
                    self.queue.put(("error", "The driver reported the association attempt failed."))
                    return
                result = Verifier(session, cfg).verify(ranked.candidate.bssid)
                self._emit_current(session)
                if result.success:
                    self.queue.put(("info", f"Connected to best BSSID {result.actual_bssid}."))
                else:
                    self.queue.put((
                        "info",
                        f"Windows associated with {result.actual_bssid} instead of the "
                        f"requested {result.desired_bssid} (WLAN AutoConfig / driver "
                        f"had the final say — a documented limitation).",
                    ))
        except WifiSelectorError as exc:
            self.queue.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001
            self.queue.put(("error", f"Unexpected error: {exc}"))
        finally:
            self.queue.put(("done", None))

    def _emit_current(self, session: WlanSession) -> None:
        conn = session.current_connection()
        if conn and conn.connected:
            self.queue.put((
                "current",
                f"Connected: SSID={conn.ssid!r}  BSSID={conn.bssid}  "
                f"quality={conn.signal_quality}%  PHY={conn.phy_type.label}",
            ))
        else:
            self.queue.put(("current", "Currently disconnected."))


def main() -> int:
    """Launch the GUI. Returns a process exit code."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - headless environment
        print(f"Unable to start GUI (no display?): {exc}")
        return 1
    try:
        WifiSelectorApp(root)
    except Exception as exc:  # noqa: BLE001
        messagebox.showerror("Wi-Fi Selector", f"Failed to start:\n{exc}")
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
