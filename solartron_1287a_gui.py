"""
Solartron 1287A - GPIB Comms, DVM Read, Potentiostat/Galvanostat & Live Graph
===============================================================================

Comms + DVM reading confirmed working on real hardware. This version adds
back potentiostat/galvanostat mode + DC bias control, and a live time-series
graph of whatever two parameters are selected in the DVM section - so you
can watch voltage/current respond in real time while manually adjusting
bias, before automating a full CV sweep.

CV segment/sweep automation (SW1, VA-VD, etc.) is intentionally still left
out - that's the next increment once bias control + graphing are confirmed.

Requirements:
    pip install pyvisa
    pip install matplotlib   (optional - graph is skipped if not installed)
    A VISA backend (NI-VISA, or pyvisa-py + a GPIB driver like linux-gpib
    or a GPIB-USB adapter's own backend)

Command reference: SI1287 User Guide, Chapter 4, Section 6 (Remote Commands).
Commands used here (see manual section noted inline):
    BK4     - Initialize (returns to default state, clears history file) (6.20)
    BK2     - Self-test (6.20)
    ?TS     - Self-test result (6.22)
    ?VN     - Software version query (used as a basic "are you there" check) (6.24)
    BY0/BY1 - Standby state: Full / Half (6.2)
    PW0/PW1 - Polarization OFF / ON (6.3)
    PX.. / PY.. - Output parameter selection (what DVM reports) (6.17)
    RG0     - DVM input range: autorange (6.16)
    TR0/TR1 - Measurement trigger: single / continuous (6.16)
    AV0/AV1 - Averaging off / on (6.16)
    RU0/RU1 - DVM halt / run (6.16)
    GP0-4   - GPIB output mode (GP2 = short ASCII, no time - used here) (6.19)
    OT0     - GPIB output terminator = CR LF (6.19)
    OS0     - GPIB output separator = comma (6.19)
    PO0/PO1 - Potentiostat / Galvanostat mode (6.1)
    PVF/PCF - DC potential (V) / DC current (A) setpoint (6.1)
    ON0/ON1 - Pol V/I mode / Rest V/I mode (6.3)
    RR0-RR8 - Standard resistor / current range selection (6.5)

IMPORTANT SAFETY NOTE:
    This script defaults to PW0 (polarization OFF) and BY1 (half standby)
    on connect, so it will NOT apply any voltage/current to a connected
    cell. Polarization is a manual, deliberate action - review the
    command sequence yourself before ever enabling it with a real cell
    connected. A confirmation dialog is required before PW1.

Everything sent and received over GPIB is echoed to the on-screen log so
you can compare actual instrument behavior against the manual while
debugging.

Threading note: connect() and list_resources() both run their actual VISA
calls on background threads (see _connect_worker / _list_resources_worker)
and only touch Tkinter widgets via root.after(). This matters because
open_resource() and write()/read() are blocking calls - running them
directly on the GUI thread is what causes the whole window to freeze if
a call hangs (bad address, cable issue, wrong backend, etc).
"""

import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import threading
import queue
import time
import datetime
import csv

try:
    import pyvisa
except ImportError:
    pyvisa = None

try:
    import matplotlib
    matplotlib.use("TkAgg")
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    HAVE_MPL = True
except ImportError:
    HAVE_MPL = False


# Output parameter codes, from Section 6.17 (PX/PY - Output Parameter Selection)
PARAM_CODES = {
    "CE (Counter electrode)": 0,
    "RE1 (Reference electrode 1)": 1,
    "RE2 (Reference electrode 2)": 2,
    "dRE (VRE1-VRE2)": 3,
    "dRE-Bi (dRE - VBIAS)": 4,
    "I (Cell current)": 5,
    "I-Bi (I - bias current)": 6,
    "dRE/dI (Polarization resistance)": 7,
    "dI/dRE (Polarization conductance)": 8,
    "POL (DC polarization)": 9,
    "SUM POL (POL + DC bias)": 10,
    "DVM Zero (nulling)": 11,
}

# Standard resistor / current range codes, Section 6.5
CURRENT_RANGES = {
    "Auto-range": 0,
    "0.1 ohm (2A FS)": 1,
    "1 ohm (200mA FS)": 2,
    "10 ohm (20mA FS)": 3,
    "100 ohm (2mA FS)": 4,
    "1k ohm (200uA FS)": 5,
    "10k ohm (20uA FS)": 6,
    "100k ohm (2uA FS)": 7,
    "1M ohm (200nA FS)": 8,
}


class SolartronApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Solartron 1287A - Comms & DVM (dev build)")
        self.root.geometry("860x640")

        self.rm = None
        self.inst = None
        self.connected = False

        self.poll_thread = None
        self.poll_stop = threading.Event()
        self.log_queue = queue.Queue()

        # Live graph data: list of (elapsed_s, par1, par2), reset each time DVM starts
        self.graph_data = []
        self.graph_start_time = None

        self._build_ui()
        self._poll_log_queue()

        if pyvisa is None:
            self._log("ERROR: pyvisa is not installed. Run: pip install pyvisa")

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        pad = {"padx": 6, "pady": 4}

        # --- Connection frame ---
        conn_frame = ttk.LabelFrame(self.root, text="Connection")
        conn_frame.pack(fill="x", **pad)

        ttk.Label(conn_frame, text="VISA Resource:").grid(row=0, column=0, sticky="w", **pad)
        self.resource_var = tk.StringVar(value="GPIB0::5::INSTR")
        ttk.Entry(conn_frame, textvariable=self.resource_var, width=30).grid(
            row=0, column=1, sticky="w", **pad
        )

        ttk.Button(conn_frame, text="List Resources", command=self.list_resources).grid(
            row=0, column=2, **pad
        )
        self.connect_btn = ttk.Button(conn_frame, text="Connect", command=self.toggle_connect)
        self.connect_btn.grid(row=0, column=3, **pad)

        self.status_var = tk.StringVar(value="Disconnected")
        ttk.Label(conn_frame, textvariable=self.status_var, foreground="red").grid(
            row=0, column=4, sticky="w", **pad
        )

        # --- Instrument control frame ---
        ctrl_frame = ttk.LabelFrame(self.root, text="Instrument Control")
        ctrl_frame.pack(fill="x", **pad)

        ttk.Button(ctrl_frame, text="Initialize (BK4)", command=self.cmd_initialize).grid(
            row=0, column=0, **pad
        )
        ttk.Button(ctrl_frame, text="Self-Test (BK2)", command=self.cmd_self_test).grid(
            row=0, column=1, **pad
        )
        ttk.Button(ctrl_frame, text="Software Version (?VN)", command=self.cmd_version).grid(
            row=0, column=2, **pad
        )

        self.polarization_var = tk.StringVar(value="OFF")
        ttk.Label(ctrl_frame, text="Polarization:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Label(ctrl_frame, textvariable=self.polarization_var, foreground="darkgreen").grid(
            row=1, column=1, sticky="w", **pad
        )
        ttk.Button(ctrl_frame, text="Confirm Polarization ON (PW1)",
                   command=self.cmd_polarization_on).grid(row=1, column=2, **pad)
        ttk.Button(ctrl_frame, text="Polarization OFF (PW0)",
                   command=self.cmd_polarization_off).grid(row=1, column=3, **pad)

        # --- Mode & bias frame ---
        mode_frame = ttk.LabelFrame(self.root, text="Potentiostat / Galvanostat & DC Bias")
        mode_frame.pack(fill="x", **pad)

        self.mode_var = tk.StringVar(value="potentiostat")
        ttk.Radiobutton(mode_frame, text="Potentiostat (PO0)", variable=self.mode_var,
                         value="potentiostat", command=self.cmd_set_mode).grid(row=0, column=0, **pad)
        ttk.Radiobutton(mode_frame, text="Galvanostat (PO1)", variable=self.mode_var,
                         value="galvanostat", command=self.cmd_set_mode).grid(row=0, column=1, **pad)

        ttk.Label(mode_frame, text="Current range:").grid(row=0, column=2, sticky="w", **pad)
        self.range_var = tk.StringVar(value="Auto-range")
        ttk.Combobox(mode_frame, textvariable=self.range_var, values=list(CURRENT_RANGES.keys()),
                     width=18, state="readonly").grid(row=0, column=3, **pad)
        ttk.Button(mode_frame, text="Apply Range (RR)", command=self.cmd_set_range).grid(
            row=0, column=4, **pad
        )

        ttk.Label(mode_frame, text="Bias setpoint (V or A):").grid(row=1, column=0, sticky="w", **pad)
        self.bias_var = tk.DoubleVar(value=0.0)
        ttk.Entry(mode_frame, textvariable=self.bias_var, width=10).grid(row=1, column=1, **pad)
        ttk.Button(mode_frame, text="Apply Bias (PV/PC)", command=self.cmd_apply_bias).grid(
            row=1, column=2, **pad
        )
        ttk.Button(mode_frame, text="Rest mode (ON1)", command=lambda: self.write("ON1")).grid(
            row=1, column=3, **pad
        )
        ttk.Button(mode_frame, text="Pol V/I mode (ON0)", command=lambda: self.write("ON0")).grid(
            row=1, column=4, **pad
        )

        # --- DVM frame ---
        dvm_frame = ttk.LabelFrame(self.root, text="DVM Live Read")
        dvm_frame.pack(fill="x", **pad)

        ttk.Label(dvm_frame, text="Parameter 1 (PX):").grid(row=0, column=0, sticky="w", **pad)
        self.px_var = tk.StringVar(value="RE1 (Reference electrode 1)")
        ttk.Combobox(dvm_frame, textvariable=self.px_var, values=list(PARAM_CODES.keys()),
                     width=32, state="readonly").grid(row=0, column=1, **pad)

        ttk.Label(dvm_frame, text="Parameter 2 (PY):").grid(row=0, column=2, sticky="w", **pad)
        self.py_var = tk.StringVar(value="I (Cell current)")
        ttk.Combobox(dvm_frame, textvariable=self.py_var, values=list(PARAM_CODES.keys()),
                     width=32, state="readonly").grid(row=0, column=3, **pad)

        ttk.Label(dvm_frame, text="Trigger mode:").grid(row=1, column=0, sticky="w", **pad)
        self.trigger_var = tk.StringVar(value="Single (TR0, polled)")
        ttk.Combobox(dvm_frame, textvariable=self.trigger_var,
                     values=["Single (TR0, polled)", "Continuous (TR1)"],
                     width=32, state="readonly").grid(row=1, column=1, **pad)

        ttk.Label(dvm_frame, text="Poll interval (s):").grid(row=1, column=2, sticky="w", **pad)
        self.interval_var = tk.DoubleVar(value=1.0)
        ttk.Entry(dvm_frame, textvariable=self.interval_var, width=8).grid(
            row=1, column=3, sticky="w", **pad
        )

        self.start_dvm_btn = ttk.Button(dvm_frame, text="Start DVM", command=self.start_dvm)
        self.start_dvm_btn.grid(row=2, column=0, **pad)
        self.stop_dvm_btn = ttk.Button(dvm_frame, text="Stop DVM", command=self.stop_dvm,
                                        state="disabled")
        self.stop_dvm_btn.grid(row=2, column=1, **pad)

        self.reading_var = tk.StringVar(value="Par1: --      Par2: --")
        ttk.Label(dvm_frame, textvariable=self.reading_var, font=("Consolas", 14)).grid(
            row=2, column=2, columnspan=2, sticky="w", **pad
        )

        # --- Live graph frame ---
        # Plots whatever PX/PY are selected above, over time, while DVM is running.
        # Data accumulates in self.graph_data from the same poll loop that drives
        # the numeric reading - no separate polling, so it stays consistent with
        # whatever's already confirmed working there.
        graph_frame = ttk.LabelFrame(self.root, text="Live Graph")
        graph_frame.pack(fill="both", expand=False, **pad)

        graph_ctrl = ttk.Frame(graph_frame)
        graph_ctrl.pack(fill="x")
        ttk.Button(graph_ctrl, text="Clear Graph", command=self.clear_graph).pack(
            side="left", **pad
        )
        ttk.Button(graph_ctrl, text="Export Graph Data (CSV)", command=self.export_graph_csv).pack(
            side="left", **pad
        )
        self.graph_mode_var = tk.StringVar(value="Both vs time")
        ttk.Combobox(graph_ctrl, textvariable=self.graph_mode_var,
                     values=["Both vs time", "Par2 vs Par1 (e.g. I vs V)"],
                     width=24, state="readonly").pack(side="left", **pad)

        if HAVE_MPL:
            self.fig = Figure(figsize=(7, 3), dpi=100)
            self.ax = self.fig.add_subplot(111)
            self.line1, = self.ax.plot([], [], "-", markersize=2, label="Par1")
            self.line2, = self.ax.plot([], [], "-", markersize=2, label="Par2")
            self.ax.legend(loc="upper right", fontsize=8)
            self.canvas = FigureCanvasTkAgg(self.fig, master=graph_frame)
            self.canvas.get_tk_widget().pack(fill="both", expand=True)
        else:
            ttk.Label(graph_frame,
                      text="matplotlib not installed - run 'pip install matplotlib' for live plotting.\n"
                           "Data is still being logged and can be exported to CSV.").pack(**pad)

        # --- Raw command frame (debugging) - kept front-and-center, not tabbed away ---
        raw_frame = ttk.LabelFrame(self.root, text="Raw Command (debug)")
        raw_frame.pack(fill="x", **pad)

        self.raw_cmd_var = tk.StringVar()
        raw_entry = ttk.Entry(raw_frame, textvariable=self.raw_cmd_var, width=30)
        raw_entry.grid(row=0, column=0, **pad)
        raw_entry.bind("<Return>", lambda e: self.send_raw())

        ttk.Button(raw_frame, text="Send (write)", command=self.send_raw).grid(row=0, column=1, **pad)
        ttk.Button(raw_frame, text="Send (query)", command=self.query_raw).grid(row=0, column=2, **pad)

        # --- Log frame ---
        log_frame = ttk.LabelFrame(self.root, text="GPIB Traffic Log")
        log_frame.pack(fill="both", expand=True, **pad)

        self.log_text = tk.Text(log_frame, height=16, state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True, side="left")
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.config(yscrollcommand=scrollbar.set)

        ttk.Button(self.root, text="Clear Log", command=self.clear_log).pack(anchor="e", padx=6, pady=4)

    # --------------------------------------------------------------- Logging

    def _log(self, msg):
        self.log_queue.put(msg)

    def _poll_log_queue(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
                self.log_text.config(state="normal")
                self.log_text.insert("end", f"[{ts}] {msg}\n")
                self.log_text.see("end")
                self.log_text.config(state="disabled")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_log_queue)

    def clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    # ---------------------------------------------------------- Connection
    #
    # Both of these dispatch to background-thread workers so a hung
    # open_resource()/list_resources() call can't freeze the GUI. Widgets
    # are only ever touched back on the main thread via root.after().

    def list_resources(self):
        if pyvisa is None:
            messagebox.showerror("Error", "pyvisa is not installed.")
            return
        threading.Thread(target=self._list_resources_worker, daemon=True).start()

    def _list_resources_worker(self):
        try:
            rm = pyvisa.ResourceManager()
            resources = rm.list_resources()
            self._log(f"Available resources: {resources}")
        except Exception as e:
            self._log(f"ERROR listing resources: {e}")

    def toggle_connect(self):
        if not self.connected:
            self.connect()
        else:
            self.disconnect()

    def connect(self):
        if pyvisa is None:
            messagebox.showerror("Error", "pyvisa is not installed.")
            return
        resource = self.resource_var.get().strip()

        self.connect_btn.config(state="disabled")
        self.status_var.set("Connecting...")
        self._log(f"Connecting to {resource} ...")

        threading.Thread(target=self._connect_worker, args=(resource,), daemon=True).start()

    def _connect_worker(self, resource):
        try:
            rm = pyvisa.ResourceManager()
            # open_timeout bounds open_resource() itself on most backends. If
            # it still hangs past this, the block is happening inside the
            # VISA/GPIB backend or driver layer, not in this script - see the
            # threading note at the top of the file.
            inst = rm.open_resource(resource, open_timeout=5000)
            inst.timeout = 5000
            inst.read_termination = "\r\n"
            inst.write_termination = "\r\n"

            self.rm = rm
            self.inst = inst

            self.root.after(0, self._on_connect_success, resource)

        except Exception as e:
            self.root.after(0, self._on_connect_failure, str(e))

    def _on_connect_success(self, resource):
        self._log(f"Connected to {resource}")
        self.connected = True
        self.status_var.set("Connected")
        self.connect_btn.config(text="Disconnect", state="normal")

        self.write("GP2")   # short ASCII, no time (6.19)
        self.write("OT0")   # terminator = CR LF (6.19)
        self.write("OS0")   # separator = comma (6.19)
        self.write("BY1")   # half standby (6.2)
        self.write("PW0")   # polarization off (safety default)
        self.polarization_var.set("OFF")

    def _on_connect_failure(self, error_msg):
        self._log(f"ERROR connecting: {error_msg}")
        self.status_var.set("Disconnected")
        self.connect_btn.config(state="normal")
        messagebox.showerror("Connection Error", error_msg)

    def disconnect(self):
        self.stop_dvm()
        try:
            if self.inst:
                self.inst.close()
        except Exception as e:
            self._log(f"ERROR on disconnect: {e}")
        self.connected = False
        self.status_var.set("Disconnected")
        self.connect_btn.config(text="Connect")
        self._log("Disconnected")

    # ------------------------------------------------------- Low-level I/O

    def write(self, cmd):
        """Write a command to the instrument and log it. Returns True on success."""
        if not self.connected or self.inst is None:
            self._log("ERROR: not connected")
            return False
        try:
            self.inst.write(cmd)
            self._log(f">> {cmd}")
            return True
        except Exception as e:
            self._log(f"ERROR writing '{cmd}': {e}")
            return False

    def read(self):
        """Read a line from the instrument and log it. Returns the string, or None."""
        if not self.connected or self.inst is None:
            self._log("ERROR: not connected")
            return None
        try:
            resp = self.inst.read()
            self._log(f"<< {resp}")
            return resp
        except Exception as e:
            self._log(f"ERROR reading: {e}")
            return None

    def query(self, cmd):
        """Write then read. Returns the response string, or None."""
        if self.write(cmd):
            return self.read()
        return None

    # ------------------------------------------------------------ Commands

    def cmd_initialize(self):
        self.write("BK4")  # Initialize (6.20)
        self.polarization_var.set("OFF")

    def cmd_self_test(self):
        self.write("BK2")  # Check / self-test (6.20)
        time.sleep(1.0)  # adjust based on real observed self-test duration
        resp = self.query("?TS")
        if resp is not None:
            self._log(f"Self-test result: {resp} (00 = pass, 01 = fail)")

    def cmd_version(self):
        self.query("?VN")  # Software version (6.24)

    def cmd_polarization_on(self):
        confirm = messagebox.askyesno(
            "Confirm Polarization ON",
            "This will send PW1, enabling polarization output to the cell.\n\n"
            "Make sure a cell is properly connected and you understand the "
            "consequences before proceeding.\n\nContinue?"
        )
        if confirm:
            self.write("PW1")
            self.polarization_var.set("ON")

    def cmd_polarization_off(self):
        self.write("PW0")
        self.polarization_var.set("OFF")

    # ------------------------------------------------- Mode / bias commands

    def cmd_set_mode(self):
        # PO0 = potentiostat, PO1 = galvanostat (6.1)
        code = "0" if self.mode_var.get() == "potentiostat" else "1"
        self.write(f"PO{code}")

    def cmd_set_range(self):
        code = CURRENT_RANGES[self.range_var.get()]
        self.write(f"RR{code}")  # standard resistor / range selection (6.5)

    def cmd_apply_bias(self):
        value = self.bias_var.get()
        if self.mode_var.get() == "potentiostat":
            if not (-14.5 <= value <= 14.5):
                messagebox.showwarning("Out of range", "Potentiostat voltage must be -14.5 to +14.5 V.")
                return
            self.write(f"PV{value}")  # DC potential setpoint (6.1)
        else:
            if not (-2 <= value <= 2):
                messagebox.showwarning("Out of range", "Galvanostat current must be -2 to +2 A.")
                return
            self.write(f"PC{value}")  # DC current setpoint (6.1)

    def send_raw(self):
        cmd = self.raw_cmd_var.get().strip()
        if cmd:
            self.write(cmd)

    def query_raw(self):
        cmd = self.raw_cmd_var.get().strip()
        if cmd:
            self.query(cmd)

    # ----------------------------------------------------------- DVM Poll

    def start_dvm(self):
        if not self.connected:
            messagebox.showwarning("Not connected", "Connect to the instrument first.")
            return

        px_code = PARAM_CODES[self.px_var.get()]
        py_code = PARAM_CODES[self.py_var.get()]

        self.write(f"PX{px_code}")  # output parameter selection (6.17)
        self.write(f"PY{py_code}")

        self.write("RG0")  # autorange (6.16)
        self.write("AV1")  # averaging on
        self.write("DC0")  # drift correction on

        continuous = self.trigger_var.get().startswith("Continuous")
        self.write("TR1" if continuous else "TR0")

        self.write("RU1")  # DVM run

        # Reset graph data for this run
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.ax.set_xlabel("Elapsed time (s)")
            self.ax.set_ylabel("Value")
            self.canvas.draw_idle()

        self.poll_stop.clear()
        self.poll_thread = threading.Thread(target=self._dvm_poll_loop, args=(continuous,), daemon=True)
        self.poll_thread.start()

        self.start_dvm_btn.config(state="disabled")
        self.stop_dvm_btn.config(state="normal")
        self._log(f"DVM started. PX={px_code}, PY={py_code}, continuous={continuous}")

    def stop_dvm(self):
        self.poll_stop.set()
        if self.poll_thread is not None:
            self.poll_thread.join(timeout=2.0)
            self.poll_thread = None
        if self.connected:
            self.write("RU0")  # DVM halt
        self.start_dvm_btn.config(state="normal")
        self.stop_dvm_btn.config(state="disabled")

    def _dvm_poll_loop(self, continuous):
        """
        Runs in a background thread. Polls the DVM and pushes readings to the
        GUI thread via self.root.after (Tkinter is not thread-safe otherwise).

        NOTE: exact behavior of continuous-mode readback over GPIB (does the
        instrument stream unsolicited, or does each read() need a fresh
        trigger?) is not fully confirmed yet - watch the log panel and adjust
        this loop once you see real traffic.
        """
        interval = max(0.1, self.interval_var.get())
        while not self.poll_stop.is_set():
            try:
                if not continuous:
                    self.write("RU1")
                resp = self.read()
                if resp:
                    self._update_reading(resp)
            except Exception as e:
                self._log(f"ERROR in DVM poll loop: {e}")
            time.sleep(interval)

    def _update_reading(self, raw_line):
        parts = raw_line.strip().split(",")
        if len(parts) >= 2:
            text = f"Par1 ({self.px_var.get().split(' ')[0]}): {parts[0]}      " \
                   f"Par2 ({self.py_var.get().split(' ')[0]}): {parts[1]}"
            try:
                p1, p2 = float(parts[0]), float(parts[1])
                elapsed = time.time() - self.graph_start_time
                self.graph_data.append((elapsed, p1, p2))
                self.root.after(0, self._update_graph)
            except ValueError:
                pass  # not numeric (e.g. an echoed status string) - skip plotting it
        else:
            text = f"Raw: {raw_line.strip()}"
        self.root.after(0, lambda: self.reading_var.set(text))

    # ------------------------------------------------------------ Graph

    def _update_graph(self):
        if not HAVE_MPL or not self.graph_data:
            return
        mode = self.graph_mode_var.get()
        if mode == "Both vs time":
            xs = [d[0] for d in self.graph_data]
            y1 = [d[1] for d in self.graph_data]
            y2 = [d[2] for d in self.graph_data]
            self.line1.set_data(xs, y1)
            self.line2.set_data(xs, y2)
            self.line1.set_label(self.px_var.get().split(" ")[0])
            self.line2.set_label(self.py_var.get().split(" ")[0])
            self.ax.set_xlabel("Elapsed time (s)")
            self.ax.set_ylabel("Value")
        else:
            # Par2 vs Par1 - e.g. current vs voltage
            x1 = [d[1] for d in self.graph_data]
            y2 = [d[2] for d in self.graph_data]
            self.line1.set_data(x1, y2)
            self.line2.set_data([], [])  # second line unused in this mode
            self.line1.set_label(f"{self.py_var.get().split(' ')[0]} vs {self.px_var.get().split(' ')[0]}")
            self.ax.set_xlabel(self.px_var.get().split(" ")[0])
            self.ax.set_ylabel(self.py_var.get().split(" ")[0])

        self.ax.legend(loc="upper right", fontsize=8)
        self.ax.relim()
        self.ax.autoscale_view()
        self.canvas.draw_idle()

    def clear_graph(self):
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.canvas.draw_idle()
        self._log("Graph cleared.")

    def export_graph_csv(self):
        if not self.graph_data:
            messagebox.showinfo("No data", "No graph data captured yet.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv",
                                             filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="") as fp:
            writer = csv.writer(fp)
            writer.writerow(["elapsed_s", self.px_var.get(), self.py_var.get()])
            writer.writerows(self.graph_data)
        self._log(f"Exported {len(self.graph_data)} points to {path}")

    def on_close(self):
        self.stop_dvm()
        self.disconnect()
        self.root.destroy()


def main():
    root = tk.Tk()
    app = SolartronApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()