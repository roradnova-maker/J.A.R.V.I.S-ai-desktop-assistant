import os
import platform
import socket
import subprocess
import psutil
import tkinter as tk


# ==============================
# SYSTEM INFORMATION
# ==============================

def get_system_info():
    return {
        "OS": platform.system(),
        "OS Version": platform.version(),
        "Machine": platform.machine(),
        "Processor": platform.processor(),
        "Computer": platform.node()
    }


# ==============================
# CPU
# ==============================

def get_cpu_usage():
    return {
        "CPU Usage": f"{psutil.cpu_percent(interval=1)}%"
    }


# ==============================
# RAM
# ==============================

def get_ram_usage():
    ram = psutil.virtual_memory()

    return {
        "Total RAM": f"{round(ram.total / (1024 ** 3), 2)} GB",
        "Used RAM": f"{round(ram.used / (1024 ** 3), 2)} GB",
        "Available RAM": f"{round(ram.available / (1024 ** 3), 2)} GB",
        "RAM Usage": f"{ram.percent}%"
    }


# ==============================
# BATTERY
# ==============================

def get_battery():
    battery = psutil.sensors_battery()

    if battery is None:
        return {
            "Battery": "Not available"
        }

    if battery.power_plugged:
        charging = "Charging"
    else:
        charging = "Not charging"

    return {
        "Battery": f"{battery.percent}%",
        "Status": charging
    }


# ==============================
# DISK
# ==============================

def get_disk_usage():
    disk = psutil.disk_usage("C:\\")

    return {
        "Total": f"{round(disk.total / (1024 ** 3), 2)} GB",
        "Used": f"{round(disk.used / (1024 ** 3), 2)} GB",
        "Free": f"{round(disk.free / (1024 ** 3), 2)} GB",
        "Usage": f"{disk.percent}%"
    }


# ==============================
# NETWORK
# ==============================

def get_network_status():

    try:
        socket.create_connection(("8.8.8.8", 53), timeout=2)

        connected = True

    except OSError:
        connected = False

    hostname = socket.gethostname()

    try:
        ip_address = socket.gethostbyname(hostname)
    except:
        ip_address = "Unknown"

    return {
        "Internet": "Connected" if connected else "Disconnected",
        "IP Address": ip_address
    }


# ==============================
# SCREEN
# ==============================

def get_screen_info():

    root = tk.Tk()

    root.withdraw()

    width = root.winfo_screenwidth()
    height = root.winfo_screenheight()

    root.destroy()

    return {
        "Resolution": f"{width} x {height}"
    }


# ==============================
# OPEN APPLICATION
# ==============================

def open_application(application):

    applications = {
        "notepad": "notepad.exe",
        "calculator": "calc.exe",
        "cmd": "cmd.exe",
        "explorer": "explorer.exe",
        "task manager": "taskmgr.exe",
        "control panel": "control.exe"
    }

    app = application.lower().strip()

    if app not in applications:
        return {
            "Success": False,
            "Message": "Application is not in the allowed list."
        }

    try:
        subprocess.Popen(applications[app])

        return {
            "Success": True,
            "Message": "" if app.strip().lower() == "task manager"
             else f"Opening {application}"
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# OPEN FOLDER
# ==============================

def open_folder(path):

    if not os.path.exists(path):

        return {
            "Success": False,
            "Message": "Folder does not exist."
        }

    try:

        os.startfile(path)

        return {
            "Success": True,
            "Message": f"Opening {path}"
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# LOCK COMPUTER
# ==============================

def _announce_system_locked():
    """Run the supplied lock.vbs announcement before locking Windows."""
    vbs_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lock.vbs")

    if not os.path.isfile(vbs_file):
        return False

    try:
        # Wait for the VBS speech to finish before locking, so audio is not cut off.
        subprocess.run(
            ["wscript.exe", vbs_file],
            check=False,
            timeout=15,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except (OSError, subprocess.SubprocessError):
        # Announcement failure must not prevent the protected lock action.
        return False


def lock_pc():

    try:
        # Speak before locking, because Windows may mute or suspend session audio
        # once the workstation is locked.
        _announce_system_locked()

        subprocess.run(
            ["rundll32.exe", "user32.dll,LockWorkStation"],
            check=True,
        )

        return {
            "Success": True,
            # lock.vbs already announces the lock; keep JARVIS from speaking
            # a second confirmation for this action.
            "Message": ""
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# SLEEP
# ==============================

def sleep_pc():

    try:

        subprocess.run(
            [
                "powershell",
                "-Command",
                "Start-Sleep -Milliseconds 1000; "
                "Add-Type -AssemblyName System.Windows.Forms; "
                "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"
            ]
        )

        return {
            "Success": True,
            "Message": "Computer going to sleep."
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# RESTART
# ==============================

def restart_pc():

    try:

        subprocess.Popen(
            ["shutdown", "/r", "/t", "5"]
        )

        return {
            "Success": True,
            "Message": "Computer will restart in 5 seconds."
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# SHUTDOWN
# ==============================

def shutdown_pc():

    try:

        subprocess.Popen(
            ["shutdown", "/s", "/t", "5"]
        )

        return {
            "Success": True,
            "Message": "Computer will shut down in 5 seconds."
        }

    except Exception as e:

        return {
            "Success": False,
            "Message": str(e)
        }


# ==============================
# FULL SYSTEM STATUS
# ==============================

def get_full_status():

    return {
        "System": get_system_info(),
        "CPU": get_cpu_usage(),
        "RAM": get_ram_usage(),
        "Battery": get_battery(),
        "Disk": get_disk_usage(),
        "Network": get_network_status(),
        "Screen": get_screen_info()
    }


# ==============================
# WORKSPACE FILE OPERATIONS
# ==============================

# Keep file commands inside a dedicated workspace beside this module.
WORKSPACE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "workspace")

def _workspace_file(filename):
    """Resolve a user filename safely without allowing workspace escape."""
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("A filename is required.")
    os.makedirs(WORKSPACE_DIR, exist_ok=True)
    base = os.path.abspath(WORKSPACE_DIR)
    path = os.path.abspath(os.path.join(base, filename.strip()))
    if os.path.commonpath([base, path]) != base:
        raise ValueError("Access outside the JARVIS workspace is not allowed.")
    return path

def list_files():
    """List files in the JARVIS workspace (not the whole computer)."""
    os.makedirs(WORKSPACE_DIR, exist_ok=True)
    return sorted(
        name for name in os.listdir(WORKSPACE_DIR)
        if os.path.isfile(os.path.join(WORKSPACE_DIR, name))
    )

def read_file(filename):
    """Read a UTF-8 text file from the JARVIS workspace."""
    path = _workspace_file(filename)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"File not found in workspace: {filename}")
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()

def write_file(filename, content=""):
    """Create a UTF-8 text file in the workspace without overwriting files."""
    path = _workspace_file(filename)
    if os.path.exists(path):
        return f"File already exists: {os.path.basename(path)}"
    with open(path, "x", encoding="utf-8") as handle:
        handle.write(str(content))
    return f"Created file: {os.path.basename(path)}"
