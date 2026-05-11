import os
import shutil
import subprocess
import sys
import tempfile
import winreg
import zipfile
from pathlib import Path
from tkinter import Tk, messagebox


APP_NAME = "MT5 Autotester"
REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\MT5 Autotester"


def resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / name


def ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def run_powershell(script: str) -> None:
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        check=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def create_shortcut(path: Path, target: Path, working_dir: Path, description: str) -> None:
    script = f"""
    $Shell = New-Object -ComObject WScript.Shell
    $Shortcut = $Shell.CreateShortcut({ps_quote(str(path))})
    $Shortcut.TargetPath = {ps_quote(str(target))}
    $Shortcut.WorkingDirectory = {ps_quote(str(working_dir))}
    $Shortcut.Description = {ps_quote(description)}
    $Shortcut.Save()
    """
    run_powershell(script)


def register_uninstaller(install_dir: Path, version: str) -> None:
    uninstall_script = install_dir / "uninstall.ps1"
    uninstall_command = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{uninstall_script}"'
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninstall_command)


def install() -> Path:
    payload = resource_path("MT5AutotesterPayload.zip")
    if not payload.exists():
        raise FileNotFoundError(f"No encuentro el payload del instalador: {payload}")

    install_dir = Path(os.environ["LOCALAPPDATA"]) / APP_NAME
    temp_dir = Path(tempfile.mkdtemp(prefix="MT5AutotesterInstall_"))

    try:
        with zipfile.ZipFile(payload) as archive:
            archive.extractall(temp_dir)

        install_dir.mkdir(parents=True, exist_ok=True)
        for item in temp_dir.iterdir():
            destination = install_dir / item.name
            if item.is_dir():
                shutil.copytree(item, destination, dirs_exist_ok=True)
            else:
                shutil.copy2(item, destination)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    exe_path = install_dir / "MT5Autotester.exe"
    version_file = install_dir / "VERSION.txt"
    version = version_file.read_text(encoding="utf-8").strip() if version_file.exists() else "1.0.0"

    desktop = Path(os.path.join(os.environ["USERPROFILE"], "Desktop"))
    start_menu = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / APP_NAME
    start_menu.mkdir(parents=True, exist_ok=True)

    create_shortcut(desktop / f"{APP_NAME}.lnk", exe_path, install_dir, f"Abrir {APP_NAME}")
    create_shortcut(start_menu / f"{APP_NAME}.lnk", exe_path, install_dir, f"Abrir {APP_NAME}")
    create_shortcut(
        start_menu / f"Desinstalar {APP_NAME}.lnk",
        Path("powershell.exe"),
        install_dir,
        f"Desinstalar {APP_NAME}",
    )

    # Ajusta el acceso directo de desinstalacion con argumentos.
    uninstall_shortcut = start_menu / f"Desinstalar {APP_NAME}.lnk"
    uninstall_script = install_dir / "uninstall.ps1"
    uninstall_args = f'-NoProfile -ExecutionPolicy Bypass -File "{uninstall_script}"'
    script = f"""
    $Shell = New-Object -ComObject WScript.Shell
    $Shortcut = $Shell.CreateShortcut({ps_quote(str(uninstall_shortcut))})
    $Shortcut.TargetPath = "powershell.exe"
    $Shortcut.Arguments = {ps_quote(uninstall_args)}
    $Shortcut.WorkingDirectory = {ps_quote(str(install_dir))}
    $Shortcut.Description = {ps_quote(f"Desinstalar {APP_NAME}")}
    $Shortcut.Save()
    """
    run_powershell(script)

    register_uninstaller(install_dir, version)
    return exe_path


def main() -> int:
    root = Tk()
    root.withdraw()
    try:
        exe_path = install()
    except Exception as exc:
        messagebox.showerror(APP_NAME, f"No se pudo instalar {APP_NAME}.\n\n{exc}")
        return 1

    if messagebox.askyesno(APP_NAME, f"{APP_NAME} se instalo correctamente.\n\nQuieres abrir la aplicacion ahora?"):
        subprocess.Popen([str(exe_path)], cwd=str(exe_path.parent))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
