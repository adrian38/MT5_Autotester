import configparser
import os
import queue
import subprocess
import sys
import threading
import traceback
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from compile_mq5 import find_metaeditor_path, load_compile_root
from mt5_env import ENV_FILE, env_value, metaeditor_path_from_env, terminal_path_from_env
import telegram_notify
from run_tests import (
    EXPERTS_ROOT_FILE,
    LOG_DIR,
    REPORT_DIR,
    TEMPLATE_FILE,
    find_matching_running_terminals,
    find_mt5_path,
    load_experts_from_dir,
    load_experts_root,
)


BASE_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
COMPILE_ROOT_FILE = BASE_DIR / "compile_root.txt"
UI_SETTINGS_FILE = BASE_DIR / "ui_settings.ini"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


COLORS = {
    "bg": "#f6f4ef",
    "panel": "#ffffff",
    "panel_alt": "#ece8dd",
    "text": "#1d2524",
    "muted": "#65706d",
    "border": "#d8d1c2",
    "accent": "#116149",
    "accent_hover": "#0d4f3d",
    "accent_soft": "#d7eee5",
    "danger": "#9f2f2f",
    "log_bg": "#101918",
    "log_text": "#d9efe8",
}


class MT5AutotesterUI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("MT5 Autotester")
        self.geometry("1120x760")
        self.minsize(980, 680)
        self.configure(bg=COLORS["bg"])

        self.process: subprocess.Popen[str] | None = None
        self.reader_thread: threading.Thread | None = None
        self.output_queue: queue.Queue[str | tuple[str, int]] = queue.Queue()
        self.stop_requested = False

        ui_settings = self._read_ui_settings()
        saved_paths = ui_settings["Paths"] if ui_settings.has_section("Paths") else {}
        saved_general = ui_settings["General"] if ui_settings.has_section("General") else {}

        self.mt5_path = tk.StringVar(value=saved_paths.get("mt5_path", str(terminal_path_from_env() or find_mt5_path(None))))
        self.metaeditor_path = tk.StringVar(
            value=saved_paths.get("metaeditor_path", str(metaeditor_path_from_env() or find_metaeditor_path(None, None)))
        )
        self.compile_root = tk.StringVar(value=saved_paths.get("compile_root", str(load_compile_root() or "")))
        self.compile_file = tk.StringVar(value=saved_paths.get("compile_file", ""))
        self.experts_root = tk.StringVar(value=saved_paths.get("experts_root", str(load_experts_root() or "")))
        self.template_path = tk.StringVar(value=saved_paths.get("template_path", str(TEMPLATE_FILE)))
        self.recursive = tk.BooleanVar(value=saved_general.get("recursive", "0") in {"1", "true", "yes", "on"})
        self.delay = tk.IntVar(value=self._saved_int(saved_general.get("delay"), 5))
        _tg_default = "1" if (env_value("TELEGRAM_BOT_TOKEN") and env_value("TELEGRAM_CHAT_ID")) else "0"
        self.telegram_enabled = tk.BooleanVar(value=saved_general.get("telegram_enabled", _tg_default) in {"1", "true", "yes", "on"})

        self.tester_vars: dict[str, tk.StringVar] = {}
        self.status_text = tk.StringVar(value="Listo")
        self.running_text = tk.StringVar(value="Sin proceso activo")
        self.experts_count = tk.StringVar(value="0 EAs")
        self.reports_count = tk.StringVar(value="0 reportes")
        self.mode_text = tk.StringVar(value="Real")
        self.last_log_text = tk.StringVar(value="Sin log reciente")

        self._configure_style()
        self._build_ui()
        self._load_template()
        self._refresh_all()
        self.after(120, self._drain_output_queue)

    def _read_ui_settings(self) -> configparser.ConfigParser:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if UI_SETTINGS_FILE.exists():
            parser.read(UI_SETTINGS_FILE, encoding="utf-8-sig")
        return parser

    def _saved_int(self, value: str | None, default: int) -> int:
        if value is None:
            return default
        try:
            return int(value)
        except ValueError:
            return default

    def report_callback_exception(self, exc_type, exc_value, exc_traceback) -> None:
        if exc_type is ValueError:
            self._show_error("Configuracion incompleta", str(exc_value))
            return
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        self._show_error("Error", str(exc_value), details)

    def _configure_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background=COLORS["bg"], foreground=COLORS["text"])
        style.configure("TFrame", background=COLORS["bg"])
        style.configure("Panel.TFrame", background=COLORS["panel"])
        style.configure("Alt.TFrame", background=COLORS["panel_alt"])
        style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"])
        style.configure("Panel.TLabel", background=COLORS["panel"], foreground=COLORS["text"])
        style.configure("Muted.TLabel", background=COLORS["panel"], foreground=COLORS["muted"])
        style.configure("Metric.TLabel", background=COLORS["panel"], foreground=COLORS["text"], font=("Segoe UI", 18, "bold"))
        style.configure("MetricName.TLabel", background=COLORS["panel"], foreground=COLORS["muted"], font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=("Segoe UI", 22, "bold"))
        style.configure("Subtitle.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=("Segoe UI", 10))
        style.configure("TButton", padding=(12, 8), borderwidth=0)
        style.map("TButton", background=[("active", COLORS["panel_alt"])])
        style.configure("Primary.TButton", background=COLORS["accent"], foreground="#ffffff", padding=(14, 9))
        style.map("Primary.TButton", background=[("active", COLORS["accent_hover"]), ("disabled", "#8ba59c")])
        style.configure("Danger.TButton", background=COLORS["danger"], foreground="#ffffff", padding=(14, 9))
        style.configure("Tool.TButton", padding=(8, 6))
        style.configure("TNotebook", background=COLORS["bg"], borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 10), background=COLORS["panel_alt"], foreground=COLORS["muted"])
        style.map("TNotebook.Tab", background=[("selected", COLORS["panel"])], foreground=[("selected", COLORS["text"])])
        style.configure("TEntry", fieldbackground="#ffffff", bordercolor=COLORS["border"], lightcolor=COLORS["border"], padding=7)
        style.configure("TSpinbox", fieldbackground="#ffffff", bordercolor=COLORS["border"], padding=7)
        style.configure("Treeview", background="#ffffff", fieldbackground="#ffffff", foreground=COLORS["text"], rowheight=28)
        style.configure("Treeview.Heading", background=COLORS["panel_alt"], foreground=COLORS["text"], font=("Segoe UI", 9, "bold"))
        style.configure("TCheckbutton", background=COLORS["panel"], foreground=COLORS["text"])

    def _build_ui(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

        header = ttk.Frame(self, padding=(24, 18, 24, 10))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="MT5 Autotester", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(
            header,
            text="Compila estrategias, prepara INIs y lanza backtests sin salir de una sola ventana.",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(3, 0))
        ttk.Button(header, text="Actualizar", command=self._refresh_all).grid(row=0, column=1, rowspan=2, sticky="e")

        notebook = ttk.Notebook(self)
        notebook.grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, 16))

        dashboard = ttk.Frame(notebook, padding=0)
        settings = ttk.Frame(notebook, padding=0)
        files = ttk.Frame(notebook, padding=0)
        logs = ttk.Frame(notebook, padding=0)
        notebook.add(dashboard, text="Panel")
        notebook.add(settings, text="Configuracion")
        notebook.add(files, text="Archivos")
        notebook.add(logs, text="Logs")

        self._build_dashboard(dashboard)
        self._build_settings(settings)
        self._build_files(files)
        self._build_logs(logs)

        footer = ttk.Frame(self, padding=(24, 0, 24, 16))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status_text, style="Subtitle.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(footer, textvariable=self.running_text, style="Subtitle.TLabel").grid(row=0, column=1, sticky="e")

    def _build_dashboard(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        metrics = ttk.Frame(parent)
        metrics.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        for column in range(4):
            metrics.columnconfigure(column, weight=1)
        self._metric(metrics, 0, "Expert Advisors", self.experts_count)
        self._metric(metrics, 1, "Reportes", self.reports_count)
        self._metric(metrics, 2, "Modo", self.mode_text)
        self._metric(metrics, 3, "Ultimo log", self.last_log_text)

        body = ttk.Frame(parent)
        body.grid(row=1, column=0, sticky="nsew")
        body.columnconfigure(0, weight=2)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        action_panel = self._panel(body, "Acciones")
        action_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        for column in range(2):
            action_panel.columnconfigure(column, weight=1)

        ttk.Button(
            action_panel,
            text="Compilar .mq5",
            style="Primary.TButton",
            command=lambda: self._run_script("compile_mq5.py", self._compile_args()),
        ).grid(row=1, column=0, sticky="ew", padx=(0, 8), pady=(0, 10))
        ttk.Button(
            action_panel,
            text="Ejecutar backtests",
            style="Primary.TButton",
            command=lambda: self._run_script("run_tests.py", self._backtest_args()),
        ).grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(0, 10))
        ttk.Button(
            action_panel,
            text="Compilar y backtest",
            style="Primary.TButton",
            command=lambda: self._run_script("compile_and_backtest.py", self._full_flow_args()),
        ).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        ttk.Button(action_panel, text="Detener proceso", style="Danger.TButton", command=self._stop_process).grid(
            row=3, column=0, columnspan=2, sticky="ew", pady=(0, 14)
        )

        opts = ttk.Frame(action_panel, style="Panel.TFrame")
        opts.grid(row=4, column=0, columnspan=2, sticky="ew")
        opts.columnconfigure(1, weight=1)
        ttk.Checkbutton(opts, text="Recursivo", variable=self.recursive).grid(row=0, column=0, sticky="w", pady=3)
        ttk.Label(opts, text="Pausa entre tests", style="Panel.TLabel").grid(row=1, column=0, sticky="w", pady=(12, 0))
        ttk.Spinbox(opts, from_=0, to=120, textvariable=self.delay, width=8).grid(
            row=1, column=1, sticky="w", pady=(12, 0)
        )
        ttk.Checkbutton(opts, text="Notificaciones Telegram", variable=self.telegram_enabled, command=self._write_ui_settings).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(12, 0)
        )

        side_panel = self._panel(body, "Rutas activas")
        side_panel.grid(row=0, column=1, sticky="nsew")
        side_panel.columnconfigure(0, weight=1)
        self._readonly_path(side_panel, "Terminal MT5", self.mt5_path, 1)
        self._readonly_path(side_panel, "MetaEditor", self.metaeditor_path, 3)
        self._readonly_path(side_panel, "Raiz .mq5", self.compile_root, 5)
        self._readonly_path(side_panel, "Raiz .ex5", self.experts_root, 7)

    def _build_settings(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        canvas = tk.Canvas(parent, bg=COLORS["bg"], highlightthickness=0)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        content = ttk.Frame(canvas, padding=(0, 0, 10, 0))
        content_id = canvas.create_window((0, 0), window=content, anchor="nw")
        canvas.configure(yscrollcommand=scroll.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(content_id, width=event.width))
        content.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        content.columnconfigure(0, weight=1)

        paths = self._panel(content, "Rutas")
        paths.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        paths.columnconfigure(1, weight=1)
        self._path_row(paths, "Terminal MT5", self.mt5_path, 1, self._browse_file)
        self._path_row(paths, "MetaEditor", self.metaeditor_path, 2, self._browse_file)
        self._path_row(paths, "Carpeta .mq5", self.compile_root, 3, self._browse_dir)
        self._path_row(paths, "Archivo .mq5", self.compile_file, 4, self._browse_mq5_file)
        self._path_row(paths, "Carpeta .ex5", self.experts_root, 5, self._browse_dir)
        self._path_row(paths, "Template tester", self.template_path, 6, self._browse_file)
        ttk.Button(paths, text="Guardar rutas", style="Primary.TButton", command=self._save_paths_clicked).grid(
            row=7, column=1, sticky="e", pady=(12, 0)
        )

        tester = self._panel(content, "Tester")
        tester.grid(row=1, column=0, sticky="ew")
        for column in (1, 3):
            tester.columnconfigure(column, weight=1)

        fields = [
            ("Symbol", "Simbolo"),
            ("Period", "Timeframe"),
            ("Model", "Modelo"),
            ("FromDate", "Desde"),
            ("ToDate", "Hasta"),
            ("Deposit", "Deposito"),
            ("Currency", "Divisa"),
            ("Leverage", "Apalancamiento"),
            ("Optimization", "Optimizacion"),
            ("Visual", "Visual"),
            ("ReplaceReport", "Reemplazar reporte"),
            ("ShutdownTerminal", "Cerrar MT5"),
        ]
        for index, (key, label) in enumerate(fields):
            row = 1 + index // 2
            col = (index % 2) * 2
            self.tester_vars[key] = tk.StringVar()
            ttk.Label(tester, text=label, style="Panel.TLabel").grid(row=row, column=col, sticky="w", padx=(0, 10), pady=7)
            ttk.Entry(tester, textvariable=self.tester_vars[key]).grid(row=row, column=col + 1, sticky="ew", pady=7)
        ttk.Button(tester, text="Guardar tester_template.ini", style="Primary.TButton", command=self._save_template_clicked).grid(
            row=8, column=3, sticky="e", pady=(12, 0)
        )

    def _build_files(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)
        parent.rowconfigure(0, weight=1)

        experts_panel = self._panel(parent, "Expert Advisors detectados")
        experts_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        experts_panel.columnconfigure(0, weight=1)
        experts_panel.rowconfigure(1, weight=1)
        self.experts_tree = ttk.Treeview(experts_panel, columns=("name",), show="headings")
        self.experts_tree.heading("name", text="Archivo")
        self.experts_tree.grid(row=1, column=0, sticky="nsew")

        reports_panel = self._panel(parent, "Reportes")
        reports_panel.grid(row=0, column=1, sticky="nsew")
        reports_panel.columnconfigure(0, weight=1)
        reports_panel.rowconfigure(1, weight=1)
        self.reports_tree = ttk.Treeview(reports_panel, columns=("name", "size"), show="headings")
        self.reports_tree.heading("name", text="Archivo")
        self.reports_tree.heading("size", text="KB")
        self.reports_tree.column("size", width=80, anchor="e")
        self.reports_tree.grid(row=1, column=0, sticky="nsew")

    def _build_logs(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)
        toolbar = ttk.Frame(parent)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.columnconfigure(2, weight=1)
        ttk.Button(toolbar, text="Ver last_run.log", command=lambda: self._load_log_file(LOG_DIR / "last_run.log")).grid(
            row=0, column=0, padx=(0, 8)
        )
        ttk.Button(
            toolbar,
            text="Ver last_compile.log",
            command=lambda: self._load_log_file(LOG_DIR / "last_compile.log"),
        ).grid(row=0, column=1, padx=(0, 8))
        ttk.Button(toolbar, text="Limpiar salida", command=self._clear_console).grid(row=0, column=3)

        self.console = tk.Text(
            parent,
            bg=COLORS["log_bg"],
            fg=COLORS["log_text"],
            insertbackground=COLORS["log_text"],
            relief="flat",
            padx=14,
            pady=12,
            wrap="word",
            font=("Cascadia Mono", 10),
        )
        self.console.grid(row=1, column=0, sticky="nsew")

    def _panel(self, parent: ttk.Frame, title: str) -> ttk.Frame:
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=16)
        ttk.Label(frame, text=title, style="Panel.TLabel", font=("Segoe UI", 12, "bold")).grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 12)
        )
        return frame

    def _metric(self, parent: ttk.Frame, column: int, label: str, value: tk.StringVar) -> None:
        frame = ttk.Frame(parent, style="Panel.TFrame", padding=14)
        frame.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 7, 0 if column == 3 else 7))
        frame.columnconfigure(0, weight=1)
        ttk.Label(frame, textvariable=value, style="Metric.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(frame, text=label, style="MetricName.TLabel").grid(row=1, column=0, sticky="w", pady=(5, 0))

    def _path_row(self, parent: ttk.Frame, label: str, variable: tk.StringVar, row: int, browse_func) -> None:
        ttk.Label(parent, text=label, style="Panel.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=7)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=7)
        ttk.Button(parent, text="Elegir", style="Tool.TButton", command=lambda: browse_func(variable)).grid(
            row=row, column=2, sticky="e", padx=(8, 0), pady=7
        )

    def _readonly_path(self, parent: ttk.Frame, label: str, variable: tk.StringVar, row: int) -> None:
        ttk.Label(parent, text=label, style="Muted.TLabel").grid(row=row, column=0, sticky="w")
        entry = ttk.Entry(parent, textvariable=variable)
        entry.state(["readonly"])
        entry.grid(row=row + 1, column=0, sticky="ew", pady=(4, 12))

    def _browse_file(self, variable: tk.StringVar) -> None:
        path = filedialog.askopenfilename(initialdir=str(BASE_DIR))
        if path:
            variable.set(path)

    def _browse_dir(self, variable: tk.StringVar) -> None:
        path = filedialog.askdirectory(initialdir=str(BASE_DIR))
        if path:
            variable.set(path)

    def _browse_mq5_file(self, variable: tk.StringVar) -> None:
        initial_dir = self.compile_root.get().strip() or str(BASE_DIR)
        path = filedialog.askopenfilename(
            initialdir=initial_dir,
            filetypes=(("MQL5 source", "*.mq5"), ("Todos", "*.*")),
        )
        if path:
            selected = Path(path)
            root = Path(self.compile_root.get()).expanduser() if self.compile_root.get().strip() else None
            if root:
                try:
                    variable.set(str(selected.relative_to(root)))
                    return
                except ValueError:
                    pass
            variable.set(selected.name)

    def _load_template(self) -> None:
        template = Path(self.template_path.get())
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        if template.exists():
            parser.read(template, encoding="utf-8-sig")
        tester = parser["Tester"] if parser.has_section("Tester") else {}
        for key, variable in self.tester_vars.items():
            variable.set(tester.get(key, ""))

    def _save_template(self) -> None:
        template_text = self.template_path.get().strip()
        if not template_text:
            raise ValueError("Indica una ruta para el template tester antes de guardar.")

        template = Path(template_text).expanduser()
        template.parent.mkdir(parents=True, exist_ok=True)
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser["Tester"] = {"Expert": ""}
        for key, variable in self.tester_vars.items():
            parser["Tester"][key] = variable.get().strip()
        parser["Tester"]["Report"] = ""
        with template.open("w", encoding="utf-8", newline="\n") as file:
            parser.write(file, space_around_delimiters=False)
        self._write_ui_settings()
        self.status_text.set(f"Guardado {template.name}")

    def _save_template_clicked(self) -> None:
        try:
            self._save_template()
        except Exception as exc:
            self._show_error("No se pudo guardar el template", str(exc))
            return
        messagebox.showinfo("Template guardado", f"tester_template.ini guardado correctamente en:\n{self.template_path.get().strip()}")

    def _save_paths(self) -> None:
        self._write_single_path(COMPILE_ROOT_FILE, self.compile_root.get(), "Carpeta raiz donde estan los .mq5 a compilar.")
        self._write_single_path(EXPERTS_ROOT_FILE, self.experts_root.get(), "Carpeta raiz donde estan los .ex5 a testear.")
        self._update_env_vars({
            "MT5_TERMINAL_PATH": self.mt5_path.get().strip(),
            "MT5_METAEDITOR_PATH": self.metaeditor_path.get().strip(),
        })
        self._write_ui_settings()
        self.status_text.set("Rutas y opciones guardadas")
        self._refresh_all()

    def _update_env_vars(self, updates: dict[str, str]) -> None:
        existing_lines: list[str] = []
        if ENV_FILE.exists():
            existing_lines = ENV_FILE.read_text(encoding="utf-8-sig").splitlines()

        remaining = dict(updates)
        new_lines: list[str] = []
        for line in existing_lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                new_lines.append(line)
                continue
            name = stripped.split("=", 1)[0].strip()
            if name in remaining:
                new_lines.append(f"{name}={remaining.pop(name)}")
            else:
                new_lines.append(line)

        for name, value in remaining.items():
            new_lines.append(f"{name}={value}")

        ENV_FILE.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        import mt5_env
        mt5_env._PROJECT_ENV = None

    def _save_paths_clicked(self) -> None:
        try:
            self._save_paths()
        except Exception as exc:
            self._show_error("No se pudieron guardar las rutas", str(exc))
            return
        messagebox.showinfo("Rutas guardadas", "Las rutas y opciones se guardaron correctamente.")

    def _write_ui_settings(self) -> None:
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser["Paths"] = {
            "mt5_path": self.mt5_path.get().strip(),
            "metaeditor_path": self.metaeditor_path.get().strip(),
            "compile_root": self.compile_root.get().strip(),
            "compile_file": self.compile_file.get().strip(),
            "experts_root": self.experts_root.get().strip(),
            "template_path": self.template_path.get().strip(),
        }
        parser["General"] = {
            "recursive": "1" if self.recursive.get() else "0",
            "delay": str(self.delay.get()),
            "telegram_enabled": "1" if self.telegram_enabled.get() else "0",
        }
        with UI_SETTINGS_FILE.open("w", encoding="utf-8", newline="\n") as file:
            parser.write(file, space_around_delimiters=False)

    def _notify_telegram(self, message: str) -> None:
        if not self.telegram_enabled.get():
            return
        token_set = bool(env_value("TELEGRAM_BOT_TOKEN"))
        chat_set = bool(env_value("TELEGRAM_CHAT_ID"))
        if not token_set or not chat_set:
            self.output_queue.put(
                "[Telegram] No se envia: falta TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en .env\n"
            )
            return
        self.output_queue.put(f"[Telegram] Enviando: {message}\n")

        def on_result(error: str | None) -> None:
            if error:
                self.output_queue.put(f"[Telegram] ERROR: {error}\n")
            else:
                self.output_queue.put("[Telegram] Mensaje enviado correctamente.\n")

        telegram_notify.send_async(message, on_result=on_result)

    def _write_single_path(self, path: Path, value: str, comment: str) -> None:
        text = f"# {comment}\n{value.strip()}\n" if value.strip() else f"# {comment}\n"
        path.write_text(text, encoding="utf-8")

    def _refresh_all(self) -> None:
        self._refresh_experts()
        self._refresh_reports()
        self._refresh_last_log()

    def _refresh_experts(self) -> None:
        for item in self.experts_tree.get_children() if hasattr(self, "experts_tree") else []:
            self.experts_tree.delete(item)
        experts: list[str] = []
        root = Path(self.experts_root.get()).expanduser() if self.experts_root.get().strip() else None
        if root and root.exists():
            try:
                experts = load_experts_from_dir(root)
            except OSError:
                experts = []
        if hasattr(self, "experts_tree"):
            for expert in experts:
                self.experts_tree.insert("", "end", values=(expert,))
        self.experts_count.set(f"{len(experts)} EAs")

    def _refresh_reports(self) -> None:
        if hasattr(self, "reports_tree"):
            for item in self.reports_tree.get_children():
                self.reports_tree.delete(item)
        reports = sorted(REPORT_DIR.glob("*"), key=lambda path: path.stat().st_mtime if path.exists() else 0, reverse=True)
        files = [path for path in reports if path.is_file() and path.suffix.lower() == ".htm"]
        if hasattr(self, "reports_tree"):
            for path in files[:200]:
                size_kb = max(1, round(path.stat().st_size / 1024))
                self.reports_tree.insert("", "end", values=(path.name, size_kb))
        self.reports_count.set(f"{len(files)} reportes")

    def _refresh_last_log(self) -> None:
        candidates = [path for path in LOG_DIR.glob("*.log") if path.is_file()]
        if not candidates:
            self.last_log_text.set("Sin log")
            return
        latest = max(candidates, key=lambda path: path.stat().st_mtime)
        self.last_log_text.set(latest.name)

    def _compile_args(self) -> list[str]:
        args = ["--source-dir", self.compile_root.get()]
        if not self.recursive.get():
            args.extend(["--source-file", self._required_compile_file()])
        if self.metaeditor_path.get().strip():
            args.extend(["--metaeditor-path", self.metaeditor_path.get()])
        if self.mt5_path.get().strip():
            args.extend(["--mt5-path", self.mt5_path.get()])
        if self.recursive.get():
            args.append("--recursive")
        return args

    def _backtest_args(self) -> list[str]:
        args = ["--template", self.template_path.get(), "--delay", str(self.delay.get())]
        if self.experts_root.get().strip():
            args.extend(["--experts-dir", self.experts_root.get()])
        if not self.recursive.get():
            args.extend(["--expert", str(Path(self._required_compile_file()).with_suffix(".ex5"))])
        if self.mt5_path.get().strip():
            args.extend(["--mt5-path", self.mt5_path.get()])
        if self.recursive.get():
            args.append("--recursive")
        return args

    def _full_flow_args(self) -> list[str]:
        args = ["--source-dir", self.compile_root.get()]
        if not self.recursive.get():
            args.extend(["--source-file", self._required_compile_file()])
        if self.metaeditor_path.get().strip():
            args.extend(["--metaeditor-path", self.metaeditor_path.get()])
        if self.mt5_path.get().strip():
            args.extend(["--mt5-path", self.mt5_path.get()])
        if self.template_path.get().strip():
            args.extend(["--template", self.template_path.get()])
        args.extend(["--delay", str(self.delay.get())])
        if self.recursive.get():
            args.append("--recursive")
        return args

    def _required_compile_file(self) -> str:
        compile_file = self.compile_file.get().strip()
        if compile_file:
            return compile_file
        raise ValueError(
            "Archivo .mq5 es obligatorio cuando Recursivo esta apagado. "
            "Selecciona un archivo concreto o activa Recursivo."
        )

    def _run_script(self, script_name: str, args: list[str]) -> None:
        if self.process and self.process.poll() is None:
            messagebox.showwarning("Proceso activo", "Ya hay un proceso en ejecucion.")
            return
        if self._should_block_for_running_mt5(script_name):
            return
        try:
            self._save_template()
            command = self._script_command(script_name, args)
            self._append_console(f"\n> {self._format_command(command)}\n")
            self.status_text.set(f"Ejecutando {script_name}")
            self.running_text.set("Proceso activo")
            self.stop_requested = False
            self.process = subprocess.Popen(
                command,
                cwd=BASE_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                creationflags=NO_WINDOW,
            )
        except Exception as exc:
            self.running_text.set("Sin proceso activo")
            self.status_text.set("No se pudo iniciar el proceso")
            self._show_error("No se pudo iniciar", str(exc), traceback.format_exc())
            return

        self.reader_thread = threading.Thread(target=self._read_process_output, daemon=True)
        self.reader_thread.start()

    def _should_block_for_running_mt5(self, script_name: str) -> bool:
        if script_name not in {"run_tests.py", "compile_and_backtest.py"}:
            return False

        mt5_path = Path(self.mt5_path.get()).expanduser()
        running = find_matching_running_terminals(mt5_path)
        if not running:
            return False

        process_lines = "\n".join(f"PID {process['pid']}: {process['path']}" for process in running)
        messagebox.showerror(
            "MT5 ya esta abierto",
            "RoboForex MT5 ya esta abierto.\n\n"
            f"{process_lines}\n\n"
            "Cierra MT5 completamente y vuelve a ejecutar el backtest.",
        )
        self.status_text.set("Backtest cancelado: MT5 ya esta abierto")
        return True

    def _read_process_output(self) -> None:
        assert self.process is not None
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.output_queue.put(line)
        code = self.process.wait()
        self.output_queue.put(("DONE", code))

    def _drain_output_queue(self) -> None:
        try:
            while True:
                item = self.output_queue.get_nowait()
                if isinstance(item, tuple) and item[0] == "DONE":
                    code = item[1]
                    self.running_text.set("Sin proceso activo")
                    if self.stop_requested:
                        self.status_text.set("Proceso detenido")
                        self._append_console(f"\nProceso detenido por el usuario. Codigo: {code}\n")
                        self.stop_requested = False
                        self._refresh_all()
                        continue

                    self.status_text.set(f"Proceso terminado con codigo {code}")
                    self._append_console(f"\nProceso terminado con codigo {code}\n")
                    self._refresh_all()
                    if code == 0:
                        self._notify_telegram("MT5 Autotester: proceso finalizado correctamente.")
                        messagebox.showinfo("Proceso terminado", "El proceso termino correctamente.")
                    else:
                        self._notify_telegram(f"MT5 Autotester: proceso terminado con error (codigo {code}).")
                        self._show_error(
                            "Proceso terminado con error",
                            f"El proceso termino con codigo {code}.",
                            self._console_tail(),
                        )
                else:
                    self._append_console(str(item))
        except queue.Empty:
            pass
        self.after(120, self._drain_output_queue)

    def _stop_process(self) -> None:
        if not self.process or self.process.poll() is not None:
            self.status_text.set("No hay proceso activo")
            return
        self.stop_requested = True
        self.status_text.set("Deteniendo proceso")
        self._append_console("\nDeteniendo proceso y subprocesos...\n")
        try:
            subprocess.run(
                ["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                creationflags=NO_WINDOW,
            )
        except Exception:
            self.process.terminate()

    def _load_log_file(self, path: Path) -> None:
        if not path.exists():
            messagebox.showinfo("Log", f"No existe {path.name}")
            return
        self._clear_console()
        self._append_console(path.read_text(encoding="utf-8", errors="replace"))

    def _clear_console(self) -> None:
        self.console.delete("1.0", "end")

    def _append_console(self, text: str) -> None:
        self.console.insert("end", text)
        self.console.see("end")

    def _format_command(self, command: list[str]) -> str:
        return " ".join(f'"{part}"' if " " in part else part for part in command)

    def _script_command(self, script_name: str, args: list[str]) -> list[str]:
        if getattr(sys, "frozen", False):
            exe_path = BASE_DIR / Path(script_name).with_suffix(".exe")
            return [str(exe_path), *args]
        return [sys.executable, str(BASE_DIR / script_name), *args]

    def _console_tail(self, max_chars: int = 4000) -> str:
        text = self.console.get("1.0", "end").strip()
        if len(text) <= max_chars:
            return text
        return text[-max_chars:]

    def _show_error(self, title: str, message: str, details: str = "") -> None:
        full_message = message.strip()
        if details.strip():
            full_message = f"{full_message}\n\nDetalles:\n{details.strip()}"
        messagebox.showerror(title, full_message)


def main() -> int:
    app = MT5AutotesterUI()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
