import re

import tools
import app_manager
from security import authorize


PROTECTED_ACTIONS = {
    "lock": tools.lock_pc,
    "sleep": tools.sleep_pc,
    "restart": tools.restart_pc,
    "shutdown": tools.shutdown_pc,
}


def clean_text(text: str) -> str:
    text = str(text).lower().strip()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text)


def _has_any(text: str, phrases) -> bool:
    return any(phrase in text for phrase in phrases)


def detect_intent(command: str):
    text = clean_text(command)

    # Protected PC controls. Keep these before app/status routing.
    if _has_any(text, [
        "shut down", "shutdown", "shut down pc", "shut down computer",
        "shutdown pc", "shutdown computer", "power off", "turn off my pc",
        "turn off the pc", "turn off my computer", "turn off the computer",
        "switch off my pc", "switch off the pc", "switch off my computer",
        "switch off the computer", "power down my pc", "power down the pc",
        "power down my computer", "power down the computer",
    ]):
        return "shutdown"

    if _has_any(text, [
        "restart", "reboot", "restart pc", "restart computer", "reboot pc",
        "reboot computer", "restart my pc", "restart the pc",
        "restart my computer", "restart the computer", "reboot my pc",
        "reboot the pc", "reboot my computer", "reboot the computer",
    ]):
        return "restart"

    if _has_any(text, [
        "go to sleep", "sleep", "sleep my pc", "sleep the pc", "put pc to sleep",
        "put computer to sleep", "sleep my computer",
        "sleep the computer", "put my pc to sleep", "put the pc to sleep",
        "put my computer to sleep", "put the computer to sleep",
        "make my pc sleep", "make the pc sleep",
    ]) or text in {"sleep", "sleep pc", "sleep computer"}:
        return "sleep"

    if _has_any(text, [
        "lock my pc", "lock the pc", "lock my computer", "lock the computer",
        "lock pc", "lock computer", "lock this pc", "lock this computer",
        "lock workstation", "lock the workstation", "lock screen",
        "lock my screen", "secure my pc", "secure the pc",
        "secure my computer", "secure the computer", "secure this pc",
        "secure this computer", "lock windows", "lock my windows",
        "please lock my pc", "please lock my computer",
        "can you lock my pc", "can you lock my computer",
    ]) or text in {"lock", "lock pc", "lock computer", "lock windows", "lock screen"}:
        return "lock"

    # Safe application controls.
    if _has_any(text, ["open calculator", "open calc", "launch calculator", "start calculator"]):
        return "open_calculator"
    if _has_any(text, ["open notepad", "launch notepad", "start notepad"]):
        return "open_notepad"
    if _has_any(text, ["open command prompt", "open cmd", "launch cmd", "start cmd"]):
        return "open_cmd"
    if _has_any(text, ["open explorer", "open file explorer", "launch explorer"]):
        return "open_explorer"
    if _has_any(text, ["open task manager", "launch task manager", "start task manager"]):
        return "open_task_manager"
    if _has_any(text, ["open control panel", "launch control panel", "start control panel"]):
        return "open_control_panel"

    # Generic app/folder commands. Keep the original text so paths aren't mangled.
    raw = str(command).strip().strip(" .!?\t\r\n")
    match = re.match(r"^(?:please\s+)?(?:open|launch|start|run)\s+(?:the\s+)?(.+)$", raw, re.IGNORECASE)
    if match:
        target = match.group(1).strip().strip('"')
        if target:
            return "open_item::" + target

    match = re.match(r"^(?:please\s+)?(?:close|quit|exit)\s+(?:the\s+)?(.+)$", raw, re.IGNORECASE)
    if match:
        target = match.group(1).strip().strip('"')
        if target:
            return "close_item::" + target

    return None


def authorize_action(action: str) -> bool:
    # Keep the protected-action check in one place. The keyword itself is
    # never logged or displayed.
    if not authorize():
        return False
    return True


def process_command(command: str, authorized: bool = False):
    intent = detect_intent(command)
    if not intent:
        return None

    if intent.startswith("open_item::"):
        return app_manager.open_item(intent.split("::", 1)[1])
    if intent.startswith("close_item::"):
        return app_manager.close_application(intent.split("::", 1)[1])

    if intent in PROTECTED_ACTIONS:
        if not authorized:
            if not authorize_action(intent):
                return {
                    "Success": False,
                    "Authorized": False,
                    "Action": intent,
                    "Message": "Authorization failed. The protected action was not executed.",
                }

        if intent in {"sleep", "restart", "shutdown"}:
            action_label = intent.upper()
            try:
                confirmation = input(
                    f"Confirm {action_label} by typing YES (anything else cancels): "
                ).strip()
            except (EOFError, KeyboardInterrupt):
                confirmation = ""

            if confirmation.casefold() != "yes":
                return {
                    "Success": False,
                    "Authorized": True,
                    "Action": intent,
                    "Message": f"{action_label.title()} cancelled. No action was taken.",
                }

        result = PROTECTED_ACTIONS[intent]()
        if not isinstance(result, dict):
            result = {"Success": bool(result), "Message": str(result)}
        result["Authorized"] = True
        result["Action"] = intent
        return result

    app_map = {
        "open_calculator": "calculator",
        "open_notepad": "notepad",
        "open_cmd": "cmd",
        "open_explorer": "explorer",
        "open_task_manager": "task manager",
        "open_control_panel": "control panel",
    }

    if intent in app_map:
        return tools.open_application(app_map[intent])

    return None
