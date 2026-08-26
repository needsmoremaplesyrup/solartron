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
<<<<<<< HEAD
        self.tab4 = ttk.Frame(self.tabControl)
        self.tabControl.add(self.tab1, text ='DVM')
        self.tabControl.add(self.tab2, text ='Cyclic Voltametry')
        self.tabControl.add(self.tab3, text ='CV graph')
        self.tabControl.add(self.tab4, text ='GPIB Logging')
=======
        self.tabControl.add(self.tab1, text ='DVM')
        self.tabControl.add(self.tab2, text ='Cyclic Voltametry')
        self.tabControl.add(self.tab3, text ='GPIB Logging')
>>>>>>> 4e3b30671978066fb0247b45ece29a66ef0e5a3c
        self.rm = None
        self.inst = None
        self.connected = False

        self.poll_thread = None
        self.poll_stop = threading.Event()
        self.log_queue = queue.Queue()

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
        self.graph_mode_var = tk.StringVar(value="Par2 vs Par1 (e.g. I vs V)")
        ttk.Combobox(graph_ctrl, textvariable=self.graph_mode_var,
                     values=["Both vs time", "Par2 vs Par1 (e.g. I vs V)"],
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
<<<<<<< HEAD
        raw_frame = ttk.LabelFrame(self.tab4, text="Raw Command (debug)")
=======
        raw_frame = ttk.LabelFrame(self.tab3, text="Raw Command (debug)")
>>>>>>> 4e3b30671978066fb0247b45ece29a66ef0e5a3c
        raw_frame.pack(fill="x", **pad)

        self.raw_cmd_var = tk.StringVar()
        raw_entry = ttk.Entry(raw_frame, textvariable=self.raw_cmd_var, width=30)
        raw_entry.grid(row=0, column=0, **pad)
        raw_entry.bind("<Return>", lambda e: self.send_raw())

        ttk.Button(raw_frame, text="Send (write)", command=self.send_raw).grid(row=0, column=1, **pad)
        ttk.Button(raw_frame, text="Send (query)", command=self.query_raw).grid(row=0, column=2, **pad)

        # --- Log frame ---
<<<<<<< HEAD
        log_frame = ttk.LabelFrame(self.tab4, text="GPIB Traffic Log")
=======
        log_frame = ttk.LabelFrame(self.tab3, text="GPIB Traffic Log")
>>>>>>> 4e3b30671978066fb0247b45ece29a66ef0e5a3c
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
        self.post_behavior = tk.StringVar(value="freeze")
        ttk.Radiobutton(CVpar_frame, text="Freeze", variable=self.post_behavior,
                         value="freeze").grid(row=10, column=1, **pad)
        ttk.Radiobutton(CVpar_frame, text="Standby", variable=self.post_behavior,
                         value="standby").grid(row=10, column=2, **pad)


        ttk.Button(CVpar_frame, text="Start CV", command=self.start_CV).grid(row=11, column=0, **pad)
        ttk.Button(CVpar_frame,text="Stop CV", command=self.stop_CV).grid(row=11,column=1,**pad)
        #======================================================== CV graphing

        graph_frame = ttk.LabelFrame(self.tab3, text="Live Graph")
        graph_frame.pack(fill="both", expand=False, **pad)
        self.graph_mode_var = tk.StringVar(value="CV diagram")

        graph_ctrl = ttk.Frame(graph_frame)
        graph_ctrl.pack(fill="x")
        ttk.Button(graph_ctrl, text="Clear Graph", command=self.clear_graph).pack(
            side="left", **pad
        )
        ttk.Button(graph_ctrl, text="Export Graph Data (CSV)", command=self.export_graph_csv).pack(
            side="left", **pad
        )

        if HAVE_MPL:
            self.fig = Figure(figsize=(7, 5), dpi=100)
            self.ax = self.fig.add_subplot(111)
            self.line1, = self.ax.plot([], [], "-", markersize=2, label="CV diagram")
            self.canvas = FigureCanvasTkAgg(self.fig, master=graph_frame)
            self.canvas.get_tk_widget().pack(fill="both", expand=True)
        else:
            ttk.Label(graph_frame,
                      text="matplotlib not installed - run 'pip install matplotlib' for live plotting.\n"
                           "Data is still being logged and can be exported to CSV.").pack(**pad)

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

    #DVM Poll

    def start_dvm(self):
        if not self.connected:
            messagebox.showwarning("Not connected", "Connect to the instrument first.")
            return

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
        
<<<<<<< HEAD
    def start_CV(self):
        """
        Init/High/Low/Final E CV panel, translated into the instrument's
        ramp-sweep commands (Section 6.13/6.14: VA-VD/JA-JD, TA-TD, SW1).

        Fixes applied here vs. the previous version:
          - .get() was missing on every tk.DoubleVar/StringVar read (InitE,
            FinalE, HighE, LowE, scan_pol_var, segments, quiettime). Without
            it, f-strings like f"VA{HighE}" stringify the Tkinter Variable
            OBJECT - which returns its internal Tcl variable name (e.g.
            "PY_VAR12"), not the number you typed in. So "VA0.5" was
            actually being sent as garbage like "VAPY_VAR12" and rejected -
            this was the direct cause of no real voltage ever being applied.
          - InitE and FinalE were collected from the UI but never used.
            InitE is now applied as the starting bias (PV/PC) before the
            sweep; FinalE is now a real third segment target (C) so the
            sweep actually returns there instead of stopping at segment B.
          - No segment TIMES (TA/TB/TC) were ever sent. They're now derived
            from Scan Rate: time = |voltage change| / scan_rate.
          - `if self.post_behavior=="freeze"` compared the StringVar object
            itself, which is never equal to a string - always fell through
            to Standby regardless of the selected radio button.
          - Sensitivity (self.sens_var) was collected but never sent - now
            sent as RR before the sweep starts.
          - The DVM poll thread was started BEFORE the segment/timing/PW1/
            SW1 writes below it - meaning that thread's write()/read() calls
            could interleave with this method's remaining writes on the same
            GPIB connection, from two threads, with no lock between them.
            The poll thread now starts only after every sweep-setup command
            has been sent, removing that race.

        UNVERIFIED against real hardware (same caveats as before):
          - Exact numeric format expected for VAF/JAF/TAF etc. (manual gives
            F = +n.nnnnE+-xx; this sends plain floats - check ?ER if a
            segment doesn't seem to take effect).
          - What TR3 (sweep-synchronised trigger) readback actually looks
            like over GPIB.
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

        # Reset graph data for this run
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.ax.set_xlabel("Voltage")
            self.ax.set_ylabel("Current")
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

=======
    def start_CV(self,InitE,FinalE,HighE,LowE,scan_pol_var,segments,quiettime):
        InitE=self.InitE
        FinalE=self.FinalE
        HighE=self.HighE
        LowE=self.LowE
        scan_pol_var=self.scan_pol_var
        segments=self.segments
        quiettime=self.quiettime
        if not self.connected:
            messagebox.showwarning("Not connected", "Connect to the instrument first.")
            return

        self.write("PX3")  # output parameter selection (6.17)
        self.write("PY5")
        self.write("PO0")
        self.write("RG0")  # autorange (6.16)
        self.write("AV0")  # averaging off
        self.write("DC0")  # drift correction on
        self.write("TR3")
        

        # Reset graph data for this run
        self.graph_data = []
        self.graph_start_time = time.time()
        if HAVE_MPL:
            self.line1.set_data([], [])
            self.line2.set_data([], [])
            self.ax.set_xlabel("Voltage")
            self.ax.set_ylabel("Current")
            self.canvas.draw_idle()
            
        continuous = self.trigger_var.get().startswith("Continuous")####Figure out

        self.poll_stop.clear()
        self.poll_thread = threading.Thread(target=self._dvm_poll_loop, args=(continuous,), daemon=True)
        self.poll_thread.start()
        
        self.write("ON0")
        self.write(f"SM{segments}")
        self.write(f"DL{quiettime}")
        
        if self.post_behavior=="freeze":
            self.write("OF1")
        else:
            self.write("OF0")
        if scan_pol_var=="Positive":
            self.write(f"VA{HighE}")
            self.write(f"VB{LowE}")
        else:   
            self.write(f"VB{HighE}")
            self.write(f"VA{LowE}")
        self.write("PW1")
        self.write("RU1")  # DVM run
        self.write("SW1")
        
    def stop_CV(self):
        self.write("SW0")
        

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
        elif mode == "Par2 vs Par1 (e.g. I vs V)":
            # Par2 vs Par1 - e.g. current vs voltage
            x1 = [d[1] for d in self.graph_data]
            y2 = [d[2] for d in self.graph_data]
            self.line1.set_data(x1, y2)
            self.line2.set_data([], [])  # second line unused in this mode
            self.line1.set_label(f"{self.py_var.get().split(' ')[0]} vs {self.px_var.get().split(' ')[0]}")
            self.ax.set_xlabel(self.px_var.get().split(" ")[0])
            self.ax.set_ylabel(self.py_var.get().split(" ")[0])
        elif mode =="CV diagram":
            x1 = [d[1] for d in self.graph_data]
            y2 = [d[2] for d in self.graph_data]
            self.line1.set_data(x1, y2)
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