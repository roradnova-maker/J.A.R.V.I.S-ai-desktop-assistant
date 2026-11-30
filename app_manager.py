"""Open Windows apps/files/folders and request apps to close gracefully."""
import os
import re
import shutil
import subprocess
from pathlib import Path

APP_ALIASES = {
    "notepad": "notepad.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "task manager": "taskmgr.exe",
    "command prompt": "cmd.exe",
    "cmd": "cmd.exe",
    "powershell": "powershell.exe",
    "paint": "mspaint.exe",
    "file explorer": "explorer.exe",
    "explorer": "explorer.exe",
    "control panel": "control.exe",
}

FOLDER_ALIASES = {
    "desktop": "Desktop",
    "downloads": "Downloads",
    "documents": "Documents",
    "pictures": "Pictures",
    "music": "Music",
    "videos": "Videos",
}


def _start_menu_shortcuts():
    """Yield .lnk shortcuts from the current user's and common Start Menus."""
    roots = [
        Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft/Windows/Start Menu/Programs",
    ]
    for root in roots:
        if root.is_dir():
            try:
                yield from root.rglob("*.lnk")
            except OSError:
                continue


def _search_roots():
    """Return likely user folders, including redirected/OneDrive folders."""
    home = Path.home()
    roots = [
        home,
        home / "Desktop",
        home / "Downloads",
        home / "Documents",
        home / "Pictures",
        home / "OneDrive",
        home / "OneDrive" / "Desktop",
        home / "OneDrive" / "Documents",
    ]
    for env_name in ("USERPROFILE", "OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        value = os.environ.get(env_name)
        if value:
            roots.append(Path(os.path.expandvars(value)))
    # Keep only existing directories and avoid scanning the same root twice.
    unique = []
    seen = set()
    for root in roots:
        try:
            key = str(root.resolve()).casefold()
            if root.is_dir() and key not in seen:
                seen.add(key)
                unique.append(root)
        except (OSError, RuntimeError):
            continue
    return unique


def _normalize_item_name(name):
    """Normalize punctuation/spacing so spoken names like 'folder 2' match 'folder (2)'."""
    return re.sub(r"[^a-z0-9]+", "", str(name).casefold())


def _find_named_item(name):
    """Find an exact or speech-normalized file/folder name in common user locations."""
    wanted = str(name).casefold().strip()
    normalized_wanted = _normalize_item_name(name)
    if not wanted or not normalized_wanted:
        return None

    roots = _search_roots()

    # Prefer exact matches in direct children before any fuzzy punctuation match.
    for root in roots:
        try:
            for item in root.iterdir():
                if item.name.casefold() == wanted:
                    return item
        except (OSError, PermissionError):
            continue

    # Then accept equivalent spoken formatting, e.g. "New Folder 2" for
    # "New Folder (2)". Only return a normalized match when it is unique.
    for root in roots:
        try:
            direct_matches = [item for item in root.iterdir()
                              if _normalize_item_name(item.name) == normalized_wanted]
            if len(direct_matches) == 1:
                return direct_matches[0]
            if len(direct_matches) > 1:
                return None
        except (OSError, PermissionError):
            continue

    matches = []
    seen = set()
    for root in roots:
        try:
            for current, dirs, files in os.walk(root, onerror=lambda _error: None):
                # Avoid common large/system-like trees that can make name search
                # extremely slow; exact full paths still open these locations.
                dirs[:] = [d for d in dirs if d.casefold() not in {
                    "appdata", ".git", "node_modules", "__pycache__",
                }]
                for entry in dirs + files:
                    if _normalize_item_name(entry) == normalized_wanted:
                        candidate = Path(current) / entry
                        try:
                            key = str(candidate.resolve()).casefold()
                        except (OSError, RuntimeError):
                            key = str(candidate).casefold()
                        if key not in seen:
                            seen.add(key)
                            matches.append(candidate)
                            if len(matches) > 1:
                                return None
        except (OSError, PermissionError):
            continue
    return matches[0] if len(matches) == 1 else None



def _application_directory_roots():
    """Likely installation roots for app folders, including per-user installs."""
    candidates = [
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
        os.environ.get("LOCALAPPDATA"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
        os.environ.get("APPDATA"),
        os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(os.environ.get("PROGRAMDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    roots = []
    seen = set()
    for value in candidates:
        if not value:
            continue
        root = Path(value)
        try:
            key = str(root.resolve()).casefold()
            if root.is_dir() and key not in seen:
                roots.append(root)
                seen.add(key)
        except (OSError, RuntimeError):
            continue
    return roots


def _find_application_directory(app_name):
    """Find a uniquely named app directory in common install locations."""
    wanted = _normalize_item_name(app_name)
    if not wanted:
        return None
    roots = _application_directory_roots()

    # Prefer exact direct-child matches.
    for root in roots:
        try:
            found = [p for p in root.iterdir()
                     if p.is_dir() and _normalize_item_name(p.name) == wanted]
        except (OSError, PermissionError):
            continue
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            return None

    # Search one level below installation roots first, then deeper if needed.
    matches = []
    seen = set()
    for root in roots:
        try:
            for current, dirs, _files in os.walk(root, onerror=lambda _error: None):
                dirs[:] = [d for d in dirs if d.casefold() not in {
                    "windows", "system32", "winsxs", "node_modules", "__pycache__",
                }]
                for dirname in dirs:
                    if _normalize_item_name(dirname) == wanted:
                        candidate = Path(current) / dirname
                        try:
                            key = str(candidate.resolve()).casefold()
                        except (OSError, RuntimeError):
                            key = str(candidate).casefold()
                        if key not in seen:
                            seen.add(key)
                            matches.append(candidate)
                            if len(matches) > 1:
                                return None
        except (OSError, PermissionError):
            continue
    return matches[0] if len(matches) == 1 else None


def _launch_application(target):
    """Launch an app by alias, executable on PATH, or Start Menu shortcut."""
    app_key = target.lower().removesuffix(".exe").strip()
    executable = APP_ALIASES.get(app_key, target)
    located = shutil.which(executable)
    if located:
        subprocess.Popen([located])
        return {"Success": True, "Message": f"Opened {Path(target).name or target}."}

    wanted = Path(target).stem.casefold()
    shortcuts = list(_start_menu_shortcuts())
    exact = [p for p in shortcuts if p.stem.casefold() == wanted]
    matches = exact or [p for p in shortcuts if wanted and wanted in p.stem.casefold()]
    if len(matches) == 1:
        os.startfile(str(matches[0]))
        return {"Success": True, "Message": f"Opened {Path(target).name or target}."}
    if len(matches) > 1:
        options = ", ".join(p.stem for p in matches[:5])
        return {"Success": False, "Message": f"More than one app matches {target}: {options}. Please say the full app name."}
    return None

def open_item(target):
    """Open an app by default; add 'folder' to open its install directory.

    Explicit paths and ordinary folder names keep their normal file/folder
    behavior. For example, 'open Windhawk' launches the app, while
    'open Windhawk folder' searches for its installation directory.
    """
    target = str(target).strip().strip('"').strip()
    if not target:
        return {"Success": False, "Message": "Please specify what to open."}

    try:
        expanded = os.path.expandvars(os.path.expanduser(target))
        path = Path(expanded)
        looks_like_path = (Path(expanded).is_absolute() or "\\" in target or "/" in target)

        # An explicit full/relative path always wins; do not reinterpret it as an app.
        if looks_like_path:
            if not path.is_absolute():
                relative_candidates = [Path.home() / path, Path.home() / "Desktop" / path]
                for candidate in relative_candidates:
                    if candidate.exists():
                        path = candidate
                        break
            if path.exists():
                os.startfile(str(path))
                return {"Success": True, "Message": f"Opened {path.name or target}."}
            return {"Success": False, "Message": "I could not find that path. Please check it and try again."}

        folder_request = target.casefold().endswith(" folder")
        app_target = target[:-len(" folder")].strip() if folder_request else target

        # App name + 'folder' explicitly requests the app's installation directory.
        # Search installation roots first, then use ordinary folder lookup as fallback.
        if folder_request:
            app_dir = _find_application_directory(app_target)
            if app_dir is not None and app_dir.is_dir():
                os.startfile(str(app_dir))
                return {"Success": True, "Message": f"Opened the {app_target} folder."}

        # App names without the 'folder' suffix launch the application first.
        # This prevents a same-named desktop/downloads folder from stealing the command.
        if not folder_request:
            app_result = _launch_application(target)
            if app_result is not None:
                return app_result

        # Friendly folder names and Windows-known folders.
        folder_name = target.casefold().strip()
        alias_name = folder_name.removesuffix(" folder").strip()
        folder_alias_names = set(FOLDER_ALIASES) | {
            "program files", "programfiles", "program files x86",
            "programfiles x86", "program files 86", "windows",
            "home", "user folder", "my folder", "this pc", "my computer",
        }
        if folder_name.endswith(" folder") and alias_name in folder_alias_names:
            folder_name = alias_name
        if folder_name in FOLDER_ALIASES:
            path = Path.home() / FOLDER_ALIASES[folder_name]
        elif folder_name in {"program files", "programfiles"}:
            path = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        elif folder_name in {"program files x86", "programfiles x86", "program files 86"}:
            path = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        elif folder_name in {"windows", "windows folder"}:
            path = Path(os.environ.get("WINDIR", r"C:\Windows"))
        elif folder_name in {"home", "user folder", "my folder"}:
            path = Path.home()
        elif folder_name in {"this pc", "my computer"}:
            os.startfile("shell:MyComputerFolder")
            return {"Success": True, "Message": "Opened This PC."}
        else:
            path = Path("__jarvis_no_alias_match__")

        if path.exists():
            os.startfile(str(path))
            return {"Success": True, "Message": f"Opened {path.name or target}."}

        # Search for the literal folder/file name first. This preserves ordinary
        # names such as 'New Folder' and avoids accidentally opening another item.
        found = _find_named_item(target)
        if found is not None and found.exists():
            os.startfile(str(found))
            return {"Success": True, "Message": f"Opened {found.name}."}

        # For explicit app-folder requests, also try the app name as a literal
        # folder name if no installation directory was located.
        if folder_request:
            found = _find_named_item(app_target)
            if found is not None and found.is_dir():
                os.startfile(str(found))
                return {"Success": True, "Message": f"Opened the {app_target} folder."}
        else:
            # Keep Windows shell URI/app execution aliases available.
            if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+.-]*:[^\r\n]*", target):
                os.startfile(target)
                return {"Success": True, "Message": f"Opened {target}."}

        return {"Success": False, "Message": "I could not find that item. Try its exact name or full path."}
    except Exception as exc:
        return {"Success": False, "Message": f"I could not open that item: {exc}"}

def close_application(target):
    """Ask the matching app to close normally; do not force-kill it."""
    target = str(target).strip().strip('"').strip()
    if not target:
        return {"Success": False, "Message": "Please specify an application to close."}

    app_key = target.lower().removesuffix(".exe").strip()
    process = APP_ALIASES.get(app_key, target)
    process = Path(process).name.removesuffix(".exe")
    if not re.fullmatch(r"[A-Za-z0-9_. -]+", process):
        return {"Success": False, "Message": "Please give the application name, not a command or script."}

    # PowerShell receives the name as an argument; no user text is interpolated into code.
    script = (
        "$n=$args[0]; $p=Get-Process -Name $n -ErrorAction SilentlyContinue; "
        "if(-not $p){exit 2}; $closed=$false; "
        "foreach($x in $p){if($x.MainWindowHandle -ne 0 -and $x.CloseMainWindow()){$closed=$true}}; "
        "if($closed){exit 0}else{exit 3}"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script, process],
            capture_output=True, text=True, timeout=10
        )
        if result.returncode == 0:
            return {"Success": True, "Message": f"Asked {target} to close."}
        if result.returncode == 2:
            return {"Success": False, "Message": f"I couldn't find a running app named {target}."}
        return {"Success": False, "Message": f"{target} has no closable window or did not accept the close request. I did not force-close it."}
    except subprocess.TimeoutExpired:
        return {"Success": False, "Message": "The close request timed out."}
    except Exception as exc:
        return {"Success": False, "Message": f"Could not close {target}: {exc}"}
