"""
Read the pyvisa and 1287A manuals to understand. This can do basic potentio/galvano stat measurements as well as 
basic CVs. 

ANNOTATION - high-level architecture, for orientation before reading the rest:

  - This is a Tkinter GUI that talks to a Solartron 1287A potentiostat/
    galvanostat over GPIB, using pyvisa as the transport layer. pyvisa just
    ships raw ASCII strings back and forth (self.inst.write / .read); every
    "command" in this file (PV, PC, VA, TR1, RU1, ...) is a 1287A command
    code straight out of the instrument manual - the section numbers in the
    inline comments (e.g. "(6.1)") point back to where each one is defined
    there.

  - GUI thread vs worker threads: Tkinter widgets may only be touched from
    the main/GUI thread. But GPIB reads/writes can block (a slow instrument,
    a dropped connection), so anything that talks to the instrument runs on
    a background `threading.Thread` (connect, DVM polling) so the window
    doesn't freeze. Those threads never touch widgets directly - they either
    call `self.root.after(0, ...)` to schedule a GUI update back on the main
    thread, or push a string onto `self.log_queue`, which a `root.after`-
    driven poll loop (`_poll_log_queue`) drains on the main thread every
    100ms. That queue is what makes the logging thread-safe.

  - The four tabs are just `ttk.Frame`s added to a `ttk.Notebook`; widgets
    built in `_build_ui` are parented to `self.tab1` / `tab2` / `tab3` /
    `tab4` to land on the right tab, but the underlying instrument commands
    are the same regardless of which tab you're looking at.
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


# The three dicts below back every Combobox/dropdown in the GUI: the dict
# KEY is the human-readable label shown to the user, and the VALUE is the
# integer code the 1287A actually expects on the wire (e.g. selecting
# "I (Cell current)" for Parameter 1 sends "PX5"). Keeping label -> code in
# one place means the GUI only ever needs `list(PARAM_CODES.keys())` for
# display and `PARAM_CODES[selected_label]` to get the wire value.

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


SENSITIVITY_RANGES = {
    "1e-000": 0,
    "1e-001": 1,
    "1e-002": 2,
    "1e-003": 3,
    "1e-004": 4,
    "1e-005": 5,
    "1e-006": 6,
    "1e-007": 7,
    "AutoSens": 8,
}
class SolartronApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Solartron 1287A - Comms & DVM")
        self.root.geometry("1920x1080")
        self.tabControl = ttk.Notebook(root)
        self.tabControl.pack(expand=True,fill="both", padx=10,pady=10)
        self.tab1 = ttk.Frame(self.tabControl)
        self.tab2 = ttk.Frame(self.tabControl)
        self.tab3 = ttk.Frame(self.tabControl)
        self.tab4 = ttk.Frame(self.tabControl)
        self.tabControl.add(self.tab1, text ='DVM')
        self.tabControl.add(self.tab2, text ='Cyclic Voltametry')
        self.tabControl.add(self.tab3, text ='CV graph')
        self.tabControl.add(self.tab4, text ='GPIB Logging')

        # rm = the pyvisa ResourceManager, inst = the open instrument handle.
        # Both stay None until connect() succeeds; every instrument call
        # checks self.connected first (see write()/read() below) so a stray
        # button press before connecting fails safely instead of crashing.
        self.rm = None
        self.inst = None
        self.connected = False

        # poll_thread is the background thread that repeatedly reads the DVM
        # (see _dvm_poll_loop). poll_stop is how the GUI thread asks that
        # thread to exit cleanly (Event.set() then Thread.join()) instead of
        # killing it outright. log_queue is the thread-safe hand-off point
        # described in the module docstring above.
        self.poll_thread = None
        self.poll_stop = threading.Event()
        self.log_queue = queue.Queue()

        # Accumulated (elapsed_time, param1, param2) tuples for whatever run
        # is currently in progress - this is what gets plotted and what
        # export_graph_csv() writes out. Reset at the start of every DVM/CV
        # run by clear_graph() or the run-start code itself.
        self.graph_data = []
        self.graph_start_time = None

        self._build_ui()
        self._poll_log_queue()
        # NOTE: this immediately attempts a connection using whatever the
        # default VISA Resource field says (GPIB0::6::INSTR), before the
        # user has had a chance to edit it. If that address is wrong for
        # your setup, expect a connection-error dialog on launch - just hit
        # Connect again once you've corrected the resource string.
        self.toggle_connect()
        if pyvisa is None:
            self._log("ERROR: pyvisa is not installed. Run: pip install pyvisa")

    # ------------------------------------------------------------------ UI building

    def _build_ui(self):
        #This is just the UI of the program, each frame corresponds to a section of a tab. You can relate the buttons 
        #to a command or variable that it references. This allows us to exectue commands or interact with variables
        #through the GUI
        pad = {"padx": 6, "pady": 4}

        # --- Connection frame ---
        conn_frame = ttk.LabelFrame(self.tab1, text="Connection")
        conn_frame.pack(fill="x", **pad)

        ttk.Label(conn_frame, text="VISA Resource:").grid(row=0, column=0, sticky="w", **pad)
        self.resource_var = tk.StringVar(value="GPIB0::6::INSTR")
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
        ctrl_frame = ttk.LabelFrame(self.tab1, text="Instrument Control")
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
        mode_frame = ttk.LabelFrame(self.tab1, text="Potentiostat / Galvanostat & DC Bias")
        mode_frame.pack(fill="x", **pad)

        # self.mode_var holds "potentiostat"/"galvanostat" as a plain string
        # for readability in the GUI code; cmd_set_mode() is what translates
        # that back into the PO0/PO1 wire code when the radio button fires.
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
        # DVM = the instrument's digital voltmeter functions: it can report
        # up to two parameters at once (Par1/Par2, i.e. PX/PY), chosen from
        # PARAM_CODES. This whole block just builds the widgets; the actual
        # PX/PY commands get sent when Start DVM is pressed (start_dvm()).
        dvm_frame = ttk.LabelFrame(self.tab1, text="DVM Live Read")
        dvm_frame.pack(fill="x", **pad)

        ttk.Label(dvm_frame, text="Parameter 1 (PX):").grid(row=0, column=0, sticky="w", **pad)
        self.px_var = tk.StringVar(value="dRE (VRE1-VRE2)")
        ttk.Combobox(dvm_frame, textvariable=self.px_var, values=list(PARAM_CODES.keys()),
                     width=32, state="readonly").grid(row=0, column=1, **pad)

        ttk.Label(dvm_frame, text="Parameter 2 (PY):").grid(row=0, column=2, sticky="w", **pad)
        self.py_var = tk.StringVar(value="I (Cell current)")
        ttk.Combobox(dvm_frame, textvariable=self.py_var, values=list(PARAM_CODES.keys()),
                     width=32, state="readonly").grid(row=0, column=3, **pad)

        ttk.Label(dvm_frame, text="Trigger mode:").grid(row=1, column=0, sticky="w", **pad)
        self.trigger_var = tk.StringVar(value="Continuous (TR1)")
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
        graph_frame = ttk.LabelFrame(self.tab1, text="Live Graph")
        graph_frame.pack(fill="both", expand=False, **pad)

        graph_ctrl = ttk.Frame(graph_frame)
        graph_ctrl.pack(fill="x")
        ttk.Button(graph_ctrl, text="Clear Graph", command=self.clear_graph).pack(
            side="left", **pad
        )
        ttk.Button(graph_ctrl, text="Export Graph Data (CSV)", command=self.export_graph_csv).pack(
            side="left", **pad
        )
        self.graph_mode_var = tk.StringVar(value="Par1 vs time")
        ttk.Combobox(graph_ctrl, textvariable=self.graph_mode_var,
                     values=["Both vs time", "Par2 vs Par1","Par1 vs time"],
                     width=24, state="readonly").pack(side="left", **pad)

        if HAVE_MPL:
            self.fig = Figure(figsize=(7, 5), dpi=100)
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
        raw_frame = ttk.LabelFrame(self.tab4, text="Raw Command (debug)")
        raw_frame.pack(fill="x", **pad)

        self.raw_cmd_var = tk.StringVar()
        raw_entry = ttk.Entry(raw_frame, textvariable=self.raw_cmd_var, width=30)
        raw_entry.grid(row=0, column=0, **pad)
        raw_entry.bind("<Return>", lambda e: self.send_raw())

        ttk.Button(raw_frame, text="Send (write)", command=self.send_raw).grid(row=0, column=1, **pad)
        ttk.Button(raw_frame, text="Send (query)", command=self.query_raw).grid(row=0, column=2, **pad)

        # --- Log frame ---
        log_frame = ttk.LabelFrame(self.tab4, text="GPIB Traffic Log")
        log_frame.pack(fill="both", expand=True, **pad)

        self.log_text = tk.Text(log_frame, height=16, state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True, side="left")
        scrollbar = ttk.Scrollbar(log_frame, command=self.log_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.log_text.config(yscrollcommand=scrollbar.set)

        ttk.Button(self.tab4, text="Clear Log", command=self.clear_log).pack(anchor="e", padx=6, pady=4)
    # ===========================================  CYCLIC VOLTAMMETRY PARAMETERS
    
        CVpar_frame = ttk.LabelFrame(self.tab2, text="Cyclic voltammetry parameters")
        CVpar_frame.pack(fill="x", **pad)
        
        ttk.Label(CVpar_frame, text="Init E:").grid(row=0, column=0, sticky="w", **pad)
        self.InitE = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.InitE, width=10).grid(row=0, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="High E:").grid(row=1, column=0, sticky="w", **pad)
        self.HighE = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.HighE, width=10).grid(row=1, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Low E:").grid(row=2, column=0, sticky="w", **pad)
        self.LowE = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.LowE, width=10).grid(row=2, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Final E:").grid(row=3, column=0, sticky="w", **pad)
        self.FinalE = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.FinalE, width=10).grid(row=3, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Scan Polarity Direction").grid(row=4, column=0, sticky="w", **pad)
        self.scan_pol_var = tk.StringVar(value="Positive")
        ttk.Radiobutton(CVpar_frame, text="Positive", variable=self.scan_pol_var,
                         value="Positive").grid(row=4, column=1, **pad)
        ttk.Radiobutton(CVpar_frame, text="Negative", variable=self.scan_pol_var,
                         value="Negative").grid(row=4, column=2, **pad)

        ttk.Label(CVpar_frame, text="Scan rate (V/s):").grid(row=5, column=0, sticky="w", **pad)
        self.scanrate = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.scanrate, width=10).grid(row=5, column=1, **pad)   
        
        ttk.Label(CVpar_frame, text="Sweep Segments:").grid(row=6, column=0, sticky="w", **pad)
        self.segments = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.segments, width=10).grid(row=6, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Sample Interval (V):").grid(row=7, column=0, sticky="w", **pad)
        self.sampleinterval = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.sampleinterval, width=10).grid(row=7, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Quiet Time: ").grid(row=8, column=0, sticky="w", **pad)
        self.quiettime = tk.DoubleVar(value=0.0)
        ttk.Entry(CVpar_frame, textvariable=self.quiettime, width=10).grid(row=8, column=1, **pad)
        
        ttk.Label(CVpar_frame, text="Sensitivity: ").grid(row=9, column=0, sticky="w", **pad)
        self.sens_var = tk.StringVar(value="AutoSens")
        ttk.Combobox(CVpar_frame, textvariable=self.sens_var, values=list(SENSITIVITY_RANGES.keys()),
                     width=32, state="readonly").grid(row=9, column=1, **pad)

        ttk.Label(CVpar_frame, text="Post Scan Behavior").grid(row=10, column=0, sticky="w", **pad)
        self.post_behavior = tk.StringVar(value="standby")
        ttk.Radiobutton(CVpar_frame, text="Freeze", variable=self.post_behavior,
                         value="freeze").grid(row=10, column=1, **pad)
        ttk.Radiobutton(CVpar_frame, text="Standby", variable=self.post_behavior,
                         value="standby").grid(row=10, column=2, **pad)


        ttk.Button(CVpar_frame, text="Start CV", command=self.start_CV).grid(row=11, column=0, **pad)
        ttk.Button(CVpar_frame,text="Stop CV", command=self.stop_CV).grid(row=11,column=1,**pad)
        #======================================================== CV graphing

        graph_frame = ttk.LabelFrame(self.tab3, text="Live Graph")
        graph_frame.pack(fill="both", expand=False, **pad)
        cv_graph_mode = "CV diagram"

        graph_ctrl = ttk.Frame(graph_frame)
        graph_ctrl.pack(fill="x")
        ttk.Button(graph_ctrl, text="Clear Graph", command=self.clear_graph).pack(
            side="left", **pad
        )
        ttk.Button(graph_ctrl, text="Export Graph Data (CSV)", command=self.export_graph_csv).pack(
            side="left", **pad
        )
        ttk.Button(graph_ctrl,text="Export Graph (.png)",command=self.export_graph_png).pack(
            side="left",**pad
        )

        self.graph_mode_var_cv = cv_graph_mode
        if HAVE_MPL:
            self.fig_cv = Figure(figsize=(7, 5), dpi=100)
            self.ax_cv = self.fig_cv.add_subplot(111)
            self.line1_cv, = self.ax_cv.plot([], [], "-", markersize=2, label="CV diagram")
            self.canvas_cv = FigureCanvasTkAgg(self.fig_cv, master=graph_frame)
            self.canvas_cv.get_tk_widget().pack(fill="both", expand=True)
        else:
            ttk.Label(graph_frame,
                      text="matplotlib not installed - run 'pip install matplotlib' for live plotting.\n"
                           "Data is still being logged and can be exported to CSV.").pack(**pad)

    # --------------------------------------------------------------- Logging
    
    def _log(self, msg):
        # Safe to call from ANY thread (main or background) - it only ever
        # touches the queue, never a widget directly. This is the one
        # function background threads should use to report status/errors.
        self.log_queue.put(msg)

    def _poll_log_queue(self):
        # Runs only on the GUI thread, re-scheduling itself every 100ms via
        # root.after (this is the standard Tkinter pattern for "check a
        # queue periodically" since there's no blocking wait that keeps the
        # event loop alive). Drains everything currently queued each tick,
        # so log lines appear in short bursts rather than one at a time.
        # The Text widget is kept "disabled" between updates so the user
        # can't accidentally edit the log; briefly flipped to "normal" here
        # to insert text, then back to "disabled".
        try:
            while True:
                msg = self.log_queue.get_nowait()
                ts = datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]
                self.log_text.config(state="normal")
                self.log_text.insert("end", f"[{ts}] {msg}\n")
                self.log_text.see("end")  # auto-scroll to the newest line
                self.log_text.config(state="disabled")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_log_queue)

    def clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")


    # ---------------------------------------------------------- Connection

    def list_resources(self):
        # Asks pyvisa to enumerate every VISA-addressable instrument it can
        # see (GPIB, USB, serial, ...) and logs the list - useful for
        # figuring out the right resource string (e.g. "GPIB0::6::INSTR")
        # without guessing. Runs in a background thread because enumerating
        # can be slow on some VISA backends.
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
        # Background thread: does the actual (potentially slow/blocking)
        # pyvisa open_resource() call, then hands control back to the GUI
        # thread via root.after(0, ...) rather than updating self.status_var
        # or messagebox directly from here (both are widget-adjacent and
        # not thread-safe).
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

        # Runs once, right after a successful connection, to put the
        # instrument into a known, predictable state before anything else
        # touches it: fixed reply format (GP2/OT0/OS0) so parsing responses
        # elsewhere in this file can rely on a consistent layout, standby
        # (BY1) and polarization off (PW0) as a safety default so the cell
        # doesn't get biased until the user explicitly asks for it.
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

    # write/read/query are the only three functions in the whole file that
    # actually touch self.inst (the pyvisa handle). Every other method -
    # cmd_initialize, start_dvm, start_CV, send_raw, etc. - goes through
    # these rather than calling self.inst directly, so the "not connected"
    # guard and the GPIB traffic logging only need to exist in one place.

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
        # cmd_self_test runs on the GUI thread (it's a direct button
        # command, not started in a worker thread), so this sleep(1.0)
        # will freeze the whole window for a second - fine for a quick
        # manual self-test, but worth knowing if you ever wire this into
        # something automated.
        self.write("BK2")  # Check / self-test (6.20)
        time.sleep(1.0)  # adjust based on real observed self-test duration
        resp = self.query("?TS")
        if resp is not None:
            self._log(f"Self-test result: {resp} (00 = pass, 01 = fail)")

    def cmd_version(self):
        self.query("?VN")  # Software version (6.24)

    def cmd_polarization_on(self):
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
        # The +-14.5V / +-2A limits below are hardware limits on the 1287A
        # itself (potentiostat vs galvanostat output range) - they're
        # checked here so a typo gets a warning dialog instead of being
        # silently sent to the instrument and rejected/clipped there.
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

    #DVM Poll

    def start_dvm(self):
        if not self.connected:
            messagebox.showwarning("Not connected", "Connect to the instrument first.")
            return

        # Look up the selected dropdown labels back to their wire codes
        # (see PARAM_CODES at the top of the file), then configure the
        # instrument's measurement settings before starting the run. All
        # of this happens synchronously on the GUI thread - it's just a
        # handful of quick writes, not reads, so it doesn't block noticeably.
        px_code = PARAM_CODES[self.px_var.get()]
        py_code = PARAM_CODES[self.py_var.get()]

        self.write(f"PX{px_code}")  # output parameter selection (6.17)
        self.write(f"PY{py_code}")

        self.write("RG0")  # autorange (6.16)
        self.write("AV0")  # averaging off
        self.write("DC0")  # drift correction on

        continuous = self.trigger_var.get().startswith("Continuous")
        self.write("TR1" if continuous else "TR0")

        self.write("RU1")  # DVM run

        # Reset graph data for this run - clears both tabs' figures since
        # they share self.graph_data.
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.ax.set_xlabel("Elapsed time (s)")
            self.ax.set_ylabel("Value")
            self.canvas.draw_idle()
            self.line1_cv.set_data([], [])
            self.canvas_cv.draw_idle()

        self.poll_stop.clear()
        self.poll_thread = threading.Thread(target=self._dvm_poll_loop, args=(continuous,), daemon=True)
        self.poll_thread.start()

        self.start_dvm_btn.config(state="disabled")
        self.stop_dvm_btn.config(state="normal")
        self._log(f"DVM started. PX={px_code}, PY={py_code}, continuous={continuous}")

    def stop_dvm(self):
        # Signal the poll loop to exit (poll_stop.set()), then block up to
        # 2s waiting for it to actually finish (join) before sending RU0.
        # This ordering matters: without the join, RU0 could race with a
        # write()/read() still in flight on the poll thread, on the same
        # GPIB connection.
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
        interval = max(0.1, self.interval_var.get())  # floor of 0.1s regardless of the entered value
        while not self.poll_stop.is_set():
            try:
                # In "Single" trigger mode the instrument only reports one
                # reading per RU1, so it has to be re-armed every loop
                # iteration; in "Continuous" mode RU1 was already sent once
                # in start_dvm() and the instrument is expected to keep
                # streaming, so this loop just keeps reading.
                if not continuous:
                    self.write("RU1")
                resp = self.read()
                if resp:
                    self._update_reading(resp)
            except Exception as e:
                self._log(f"ERROR in DVM poll loop: {e}")
            time.sleep(interval)  # paces the loop; also yields the GIL between GPIB calls

    def _update_reading(self, raw_line):
        # Called from the poll-loop background thread. Splits on "," because
        # OS0 (set in _on_connect_success) configures comma as the field
        # separator between Par1 and Par2 in each reply line.
        parts = raw_line.strip().split(",")
        if len(parts) >= 2:
            text = f"Par1 ({self.px_var.get().split(' ')[0]}): {parts[0]}      " \
                   f"Par2 ({self.py_var.get().split(' ')[0]}): {parts[1]}"
            try:
                p1, p2 = float(parts[0]), float(parts[1])
                elapsed = time.time() - self.graph_start_time
                # graph_data itself is a plain list append from a background
                # thread - safe in CPython because list.append is atomic
                # under the GIL, but the actual matplotlib redraw is
                # deferred to the GUI thread via root.after, since Tkinter/
                # matplotlib widget updates are not thread-safe.
                self.graph_data.append((elapsed, p1, p2))
                self.root.after(0, self._update_graph)
            except ValueError:
                pass  # not numeric (e.g. an echoed status string) - skip plotting it
        else:
            text = f"Raw: {raw_line.strip()}"
        # Same deferral pattern for the plain-text reading label.
        self.root.after(0, lambda: self.reading_var.set(text))
        
    def start_CV(self):
        """
        Init/High/Low/Final E CV panel, translated into the instrument's
        ramp-sweep commands (Section 6.13/6.14: VA-VD/JA-JD, TA-TD, SW1).
        """
        InitE = self.InitE.get()
        FinalE = self.FinalE.get()
        HighE = self.HighE.get()
        LowE = self.LowE.get()
        scan_pol_var = self.scan_pol_var.get()
        segments = self.segments.get()
        quiettime = self.quiettime.get()
        scan_rate = self.scanrate.get()

        if not self.connected:
            messagebox.showwarning("Not connected", "Connect to the instrument first.")
            return
        if scan_rate <= 0:
            messagebox.showwarning("Invalid scan rate", "Scan rate must be greater than 0.")
            return
        if segments < 1:
            messagebox.showwarning("Invalid segments", "Sweep Segments must be at least 1.")
            return

        # Vertex order: Init E is the starting bias (applied separately
        # below - it is not itself a ramp target). Positive direction goes
        # to High E first, then Low E; Negative goes to Low E first, then
        # High E. Final E is the third target, so the sweep actually
        # returns there instead of stopping at segment B.
        if scan_pol_var == "Positive":
            target1, target2 = HighE, LowE
        else:
            target1, target2 = LowE, HighE
        vertices = [target1, target2, FinalE]  # -> segments A, B, C

        # Segment times (TA/TB/TC), derived from scan rate since the manual
        # ramp-sweep segments need both a level AND a time.
        start_levels = [InitE, target1, target2]
        times = [abs(v - s) / scan_rate for v, s in zip(vertices, start_levels)]

        if segments != 3:
            self._log(f"NOTE: Sweep Segments = {segments}, but only 3 vertices "
                       f"(A/B/C) are computed from High/Low/Final E - verify "
                       f"this is what you intend.")

        self.write("PX3")  # output parameter selection (6.17) - dRE
        self.write("PY5")  # I (cell current)

        self.write("RG0")  # autorange (6.16)
        self.write("AV0")  # averaging off
        self.write("DC0")  # drift correction on
        self.write("TR1")  # sweep-synchronised measurement trigger (6.16)

        # Sensitivity -> current range (6.5)
        range_code = SENSITIVITY_RANGES[self.sens_var.get()]
        self.write(f"RR{range_code}")

        # Mode-aware segment prefix: V = potentiostat, J = galvanostat (6.14)
        potentiostat = self.mode_var.get() == "potentiostat"
        level_prefix = "V" if potentiostat else "J"

        # Init E = starting bias, applied before the sweep steps away from it
        if potentiostat:
            self.write(f"PV{InitE}")  # (6.1)
        else:
            self.write(f"PC{InitE}")  # (6.1)
        self.write("ON0")  # Pol V/I mode (6.3)

        for seg, level, seg_time in zip(["A", "B", "C"], vertices, times):
            self.write(f"{level_prefix}{seg}{level}")
            self.write(f"T{seg}{seg_time}")

        self.write(f"SM{segments}")   # Sweep Segments (6.13)
        self.write(f"DL{quiettime}")  # Quiet Time -> sweep delay (6.13)

        # Post Scan Behavior: Freeze / Standby (6.13)
        if self.post_behavior.get() == "freeze":
            self.write("OF1")
        else:
            self.write("OF0")

        # Reset graph data for this run - clears both tabs' figures since
        # they share self.graph_data.
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1_cv.set_data([], [])
            self.ax_cv.set_xlabel("Voltage")
            self.ax_cv.set_ylabel("Current")
            self.canvas_cv.draw_idle()
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.canvas.draw_idle()

        self.write("RU1")  # DVM run
        self.write("PW1")  # polarization ON
        self.write("SW1")  # start ramp sweep (6.13) - locked settings from here on

        # Start the poll/capture thread only now, after every config write
        # above has already gone out on the main thread - see docstring note
        # about the write/read race this used to create.
        continuous = self.trigger_var.get().startswith("Continuous")
        self.poll_stop.clear()
        self.poll_thread = threading.Thread(target=self._dvm_poll_loop, args=(continuous,), daemon=True)
        self.poll_thread.start()

    def stop_CV(self):
        self.write("SW0")
        
    # ------------------------------------------------------------ Graph

    def _update_graph(self):
        # Always runs on the GUI thread (scheduled via root.after in
        # _update_reading). Redraws each figure from the full self.graph_data
        # history each call rather than appending a point to the existing
        # line - simpler, and cheap enough at typical polling rates, but
        # means redraw cost grows with run length.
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
        elif mode == "Par2 vs Par1":
            # Par2 vs Par1 - e.g. current vs voltage
            x1 = [d[1] for d in self.graph_data]
            y2 = [d[2] for d in self.graph_data]
            self.line1.set_data(x1, y2)
            self.line2.set_data([], [])  # second line unused in this mode
            self.line1.set_label(f"{self.py_var.get().split(' ')[0]} vs {self.px_var.get().split(' ')[0]}")
            self.ax.set_xlabel(self.px_var.get().split(" ")[0])
            self.ax.set_ylabel(self.py_var.get().split(" ")[0])
        elif mode == "Par1 vs time":
            # Par2 vs Par1 - e.g. current vs voltage
            x1 = [d[0] for d in self.graph_data]
            y1 = [d[1] for d in self.graph_data]
            self.line1.set_data(x1, y1)
            self.line2.set_data([], [])  # second line unused in this mode
            self.line1.set_label(f"{self.py_var.get().split(' ')[0]} vs {self.px_var.get().split(' ')[0]}")
            self.ax.set_xlabel(self.px_var.get().split(" ")[0])
            self.ax.set_ylabel(self.py_var.get().split(" ")[0])

        self.ax.legend(loc="upper right", fontsize=8)
        self.ax.relim()
        self.ax.autoscale_view()
        self.canvas.draw_idle()

        # CV tab: always "CV diagram" mode (Par2 vs Par1, no time axis) -
        # this tab has no mode dropdown of its own.
        x1 = [d[1] for d in self.graph_data]
        y2 = [d[2] for d in self.graph_data]
        self.line1_cv.set_data(x1, y2)
        self.line1_cv.set_label(f"{self.py_var.get().split(' ')[0]} vs {self.px_var.get().split(' ')[0]}")
        self.ax_cv.set_xlabel(self.px_var.get().split(" ")[0])
        self.ax_cv.set_ylabel(self.py_var.get().split(" ")[0])
        self.ax_cv.legend(loc="upper right", fontsize=8)
        self.ax_cv.relim()
        self.ax_cv.autoscale_view()
        self.canvas_cv.draw_idle()

    def clear_graph(self):
        # Clears both tabs' plots, since they share the same underlying
        # self.graph_data - "Clear Graph" on either tab resets the run for
        # both.
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.canvas.draw_idle()
            self.line1_cv.set_data([], [])
            self.canvas_cv.draw_idle()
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
    
    def export_graph_png(self):
        # This button only exists on the CV tab, so it saves the CV tab's
        # figure (self.fig_cv) specifically.
        if not self.graph_data:
            messagebox.showinfo("No data", "No graph data captured yet.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".png",
                                             filetypes=[("png files", "*.png")])
        if not path:
            return
        self.fig_cv.savefig(path)

    
    def on_close(self):
        self.stop_dvm()
        self.disconnect()
        self.root.destroy()


def main():
    # Standard Tkinter entry point. WM_DELETE_WINDOW (the window-close "X"
    # button/Alt-F4) is rebound to app.on_close so the DVM poll thread is
    # stopped and the GPIB connection is closed cleanly instead of just
    # killing the process out from under a running background thread.
    root = tk.Tk()
    app = SolartronApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()