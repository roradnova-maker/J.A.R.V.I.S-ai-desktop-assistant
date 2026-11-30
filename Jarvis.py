
import ollama
import pyttsx3
import re
import time
import threading
import queue
import json
import atexit
import sys
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from tools import list_files, read_file, write_file
import tools as system_tools
from security import is_configured
from command_router import process_command
from web_search import web_search

console = Console()
MODEL = "qwen2.5-coder:1.5b"


# =========================
# VOICE
# =========================

# Windows-native SAPI voice.
# This avoids the common pyttsx3 issue where the first/last sentence works
# but later responses are not spoken reliably.
_voice_lock = threading.Lock()
_voice_ready = False
engine = None


def _init_voice():
    """Check that Windows PowerShell/Speech is available."""
    global _voice_ready, engine

    if _voice_ready:
        return True

    try:
        import shutil
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if not powershell:
            raise RuntimeError("PowerShell was not found")

        _voice_ready = True
        engine = True
        return True

    except Exception as exc:
        _voice_ready = False
        engine = None
        console.print(f"[red]Voice unavailable:[/red] {exc}")
        return False


_speech_process = None
_speech_process_lock = threading.Lock()
_speech_paused = False
_speech_job_handle = None


def _attach_process_to_kill_on_close_job(proc):
    """Ensure Windows terminates speech subprocesses if JARVIS exits abruptly."""
    global _speech_job_handle
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        # One job per speech process avoids affecting unrelated applications.
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok or not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(proc._handle)):
            kernel32.CloseHandle(job)
            return
        # Keep the handle alive until speech ends; closing it kills the child.
        _speech_job_handle = job
    except Exception:
        return


def _close_speech_job():
    global _speech_job_handle
    handle = _speech_job_handle
    _speech_job_handle = None
    if handle and sys.platform == "win32":
        try:
            import ctypes
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        except Exception:
            pass


def stop_speaking():
    """Immediately stop the current Windows speech process, if any."""
    global _speech_process, _speech_paused
    with _speech_process_lock:
        proc = _speech_process
        _speech_process = None
        _speech_paused = False
    stopped = False
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            stopped = True
        except Exception:
            pass
    _close_speech_job()
    return stopped


def pause_speaking():
    """Pause current speech by suspending its PowerShell process on Windows."""
    global _speech_paused
    with _speech_process_lock:
        proc = _speech_process
        if proc is None or proc.poll() is not None or _speech_paused:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_SUSPEND_RESUME = 0x0800
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
            ntdll.NtSuspendProcess.restype = wintypes.LONG
            handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, proc.pid)
            if not handle:
                return False
            try:
                if ntdll.NtSuspendProcess(handle) == 0:
                    _speech_paused = True
                    return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    return False


def resume_speaking():
    """Resume speech previously paused with pause_speaking()."""
    global _speech_paused
    with _speech_process_lock:
        proc = _speech_process
        if proc is None or proc.poll() is not None or not _speech_paused:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_SUSPEND_RESUME = 0x0800
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
            ntdll.NtResumeProcess.restype = wintypes.LONG
            handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, proc.pid)
            if not handle:
                return False
            try:
                if ntdll.NtResumeProcess(handle) == 0:
                    _speech_paused = False
                    return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    return False


def speak(text):
    """Start Windows-native speech in the background so commands can interrupt it."""
    global _speech_process, _speech_paused
    if not text or not str(text).strip():
        return False
    if not _init_voice():
        return False

    import base64
    import shutil
    import subprocess
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if not powershell:
        return False

    message = str(text).strip()
    ps_script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$s.Rate = 0; $s.Volume = 100; "
        "$s.Speak([Console]::In.ReadToEnd()); $s.Dispose()"
    )
    encoded_command = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    command = [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded_command]

    # Stop any older response before starting a new one.
    stop_speaking()
    try:
        proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with _speech_process_lock:
            _speech_process = proc
            _speech_paused = False
        _attach_process_to_kill_on_close_job(proc)

        def _feed_and_watch():
            global _speech_process, _speech_paused
            try:
                if proc.stdin:
                    proc.stdin.write(message)
                    proc.stdin.close()
                proc.wait()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            finally:
                with _speech_process_lock:
                    if _speech_process is proc:
                        _speech_process = None
                        _speech_paused = False

        threading.Thread(target=_feed_and_watch, daemon=True).start()
        return True
    except Exception as exc:
        console.print(f"[red]Voice error:[/red] {exc}")
        return False

def prepare_speech(answer):
    speech = str(answer)

    # Remove code blocks completely.
    speech = re.sub(r"```[\s\S]*?```", " ", speech)

    # Remove inline code.
    speech = re.sub(r"`[^`]*`", " ", speech)

    # Remove URLs.
    speech = re.sub(r"https?://\S+", " ", speech)

    # Remove markdown formatting.
    speech = speech.replace("**", "")
    speech = speech.replace("__", "")
    speech = speech.replace("*", "")
    speech = re.sub(r"#{1,6}\s*", "", speech)

    # Make common symbols sound natural.
    speech = speech.replace("→", ". ")
    speech = speech.replace("•", ". ")
    speech = speech.replace("|", ", ")

    # Clean spaces.
    speech = re.sub(r"\s+", " ", speech).strip()

    return speech


def speak_answer(answer):
    speech = prepare_speech(answer)
    if speech:
        return speak(speech)
    return False


def is_programming_request(user: str) -> bool:
    """Explicit code/program requests are displayed but not spoken."""
    text = str(user).lower().strip()

    programming_phrases = [
        "write code", "give me code", "show me code", "provide code",
        "generate code", "create code", "write a program", "make a program",
        "create a program", "build a program", "write a script",
        "make a script", "create a script", "source code", "code example",
        "programming code", "python code", "java code", "javascript code",
        "typescript code", "c++ code", "c code", "c# code", "sql code",
        "html code", "css code", "write a function", "write a class",
        "fix my code", "debug my code", "debug this code", "complete my code",
        "modify my code", "change my code", "explain this code", "explain my code",
    ]

    return any(phrase in text for phrase in programming_phrases)


def speak_status(message):
    if message:
        return speak(message)
    return False


# Initialize voice before the UI starts.
_init_voice()

# =========================
# WEB SEARCH DETECTION
# =========================

def needs_web(user):
    text = user.lower().strip()

    # Never use web for normal coding/programming questions
    coding_keywords = [
        "code",
        "coding",
        "program",
        "programming",
        "java",
        "python",
        "sql",
        "javascript",
        "c++",
        "c language",
        "html",
        "css",
        "algorithm",
        "debug",
        "debugging",
        "syntax",
        "variable",
        "loop",
        "array",
        "string",
        "function",
        "method",
        "class",
        "object",
        "constructor",
        "inheritance",
        "polymorphism",
        "encapsulation",
        "exception",
        "scanner",
        "switch case",
        "if else",
        "for loop",
        "while loop",
        "do while",
        "query",
        "database",
        "mysql",
        "oracle",
        "github",
        "compiler",
        "eclipse",
        "error in code",
        "fix my code",
        "write code",
        "give me code",
        "write a program",
        "create a program",
        "explain code"
    ]

    # If it is clearly a coding question, stay completely local
    if any(keyword in text for keyword in coding_keywords):
        return False

    # Web/current-information keywords
    web_keywords = [
        # Current information
        "today",
        "latest",
        "current",
        "recent",
        "news",
        "2026",
        "2025",
        "price",
        "released",
        "release",
        "what happened",
        "what's happening",
        "whats happening",

        # People / public figures
        "who is",
        "who are",
        "who was",
        "who won",
        "who lost",

        # Countries
        "india",
        "usa",
        "united states",
        "united kingdom",
        "uk",
        "canada",
        "japan",
        "china",
        "germany",
        "france",
        "australia",
        "russia",

        # Currency
        "dollar",
        "dollars",
        "rupee",
        "rupees",
        "pound",
        "pounds",
        "euro",
        "euros",
        "yen",
        "yuan",
        "won",
        "ruble",
        "dinar",
        "dirham",
        "rial",
        "riyal",
        "peso",
        "franc",
        "real",
        "rand",
        "baht",
        "ringgit",
        "rupiah",
        "taka",
        "naira",
        "shilling",

        # Movies
        "movie",
        "movies",
        "film",
        "films",
        "cinema",
        "actor",
        "actress",
        "director",
        "trailer",
        "box office",
        "boxoffice",
        "collection",
        "collections",
        "opening day",
        "opening weekend",
        "worldwide gross",

        # Sports
        "cricket",
        "football",
        "soccer",
        "tennis",
        "formula 1",
        "f1",
        "nba",
        "ipl",
        "match",
        "score",
        "scores",
        "standings",
        "ranking",
        "rankings",

        # Technology / products
        "iphone",
        "samsung",
        "amd",
        "nvidia",
        "intel",
        "playstation",
        "xbox",
        "steam",
        "windows update",
        "new version",
        "new release",

        # Natural web requests
        "tell me about",
        "tell about",
        "tell me the latest",
        "give me the latest",
        "give me information",
        "give me details",
        "find out",
        "look up",
        "search for",
        "search online",
        "check online",
        "check the latest",
        "check the current",
        "show me the latest",
        "what is the latest",
        "what's the latest",
        "whats the latest",
        "what is currently",
        "what's currently",
        "whats currently"
    ]

    return any(keyword in text for keyword in web_keywords)

    web_keywords = [





    # ========================================================
    # GENERAL CURRENT INFORMATION
    # ========================================================

    "today",
    "todays",
    "today's",
    "latest",
    "current",
    "currently",
    "recent",
    "recently",
    "newest",
    "updated",
    "update",
    "updates",
    "now",
    "right now",
    "this week",
    "this month",
    "this year",
    "this weekend",
    "yesterday",
    "tomorrow",
    "just now",
    "breaking",
    "breaking news",
    "what happened",
    "what is happening",
    "what's happening",
    "who is",
    "who's",
    "where is",
    "where's",
    "when is",
    "when will",
    "when did",
    "how much",
    "how many",
    "is it true",
    "confirmed",
    "confirmation",
    "official",
    "officially",
    "announcement",
    "announced",
    "announces",
    "report",
    "reported",
    "reports",
    "according to",
    "source",
    "sources",
    "news",

    # ========================================================
    # NATURAL QUESTIONING PHRASES
    # ========================================================

    "tell me about",
    "tell about",
    "tell me more about",
    "tell me everything about",
    "tell me something about",
    "tell me all about",
    "tell me the latest about",
    "tell me what happened",
    "tell me what is",
    "tell me who is",
    "tell me when",
    "tell me where",
    "tell me how",

    "give me information about",
    "give information about",
    "give me details about",
    "give details about",
    "give me some information",
    "give me more information",
    "give me the latest information",
    "give me an update",
    "give me the latest update",
    "give me details",
    "give me the details",
    "give me an overview",
    "give me a summary",
    "give me the current status",

    "what is",
    "what are",
    "what was",
    "what were",
    "what happened to",
    "what's happening",
    "whats happening",
    "what is happening",
    "what is the latest",
    "what are the latest",
    "what is the current",
    "what is currently",
    "what's the current",
    "whats the current",
    "what's the latest",
    "whats the latest",
    "what's new",
    "whats new",
    "what is new",
    "what is new with",
    "what's new with",
    "whats new with",
    "what is going on",
    "what's going on",
    "whats going on",

    "who is",
    "who are",
    "who was",
    "who were",
    "who is the",
    "who are the",
    "who won",
    "who lost",
    "who owns",
    "who created",
    "who made",
    "who directed",
    "who developed",

    "when is",
    "when was",
    "when were",
    "when will",
    "when did",
    "when does",
    "when can",
    "when are",
    "when is it",
    "when will it",
    "when was it released",
    "when did it release",

    "where is",
    "where are",
    "where was",
    "where were",
    "where can i",
    "where can we",
    "where is it",
    "where to find",
    "where can i find",

    "why is",
    "why are",
    "why was",
    "why were",
    "why did",
    "why does",
    "why has",
    "why have",

    "how much",
    "how many",
    "how long",
    "how old",
    "how big",
    "how far",
    "how fast",
    "how expensive",
    "how cheap",
    "how much does",
    "how much is",
    "how much was",
    "how much did",
    "how much has",

    "can you tell me",
    "can u tell me",
    "could you tell me",
    "would you tell me",
    "will you tell me",
    "can you explain",
    "could you explain",
    "would you explain",
    "can you give me",
    "could you give me",
    "can you find",
    "could you find",
    "can you check",
    "could you check",
    "can you look up",
    "could you look up",
    "can you search",
    "could you search",

    "i want to know",
    "i wanna know",
    "i want information about",
    "i need information about",
    "i need details about",
    "i want details about",
    "i want to know about",
    "i wanna know about",
    "i would like to know",
    "i'd like to know",
    "i would like information about",

    "find out",
    "find out about",
    "find information about",
    "find details about",
    "find the latest",
    "find the current",
    "look up",
    "look up information about",
    "look up details about",
    "search for",
    "search about",
    "search online for",
    "check online",
    "check the internet",
    "check the latest",
    "check the current",
    "check what happened",
    "check whether",
    "check if",

    "show me",
    "show me information",
    "show me details",
    "show me the latest",
    "show me the current",
    "show me what happened",
    "show me the results",
    "show me the statistics",
    "show me the price",
    "show me the collection",

    "is there any",
    "is there a",
    "is there an",
    "are there any",
    "do you know",
    "do you know about",
    "do you know what",
    "do you know who",
    "do you know when",
    "do you know where",
    "have you heard",
    "have you heard about",

    "explain the latest",
    "explain what happened",
    "explain what is happening",
    "explain the current situation",
    "explain the situation",
    "explain the news",
    "explain the update",

    "latest news about",
    "latest information about",
    "latest update about",
    "latest details about",
    "current information about",
    "current update about",
    "recent information about",
    "recent update about",
    "recent news about",

    "anything new about",
    "anything new on",
    "any updates on",
    "any update about",
    "any news about",
    "any news on",

    # ========================================================
    # POLITICS / GOVERNMENT
    # ========================================================

    "president",
    "presidential",
    "prime minister",
    "minister",
    "chief minister",
    "government",
    "governor",
    "politician",
    "politicians",
    "political",
    "politics",
    "party",
    "parties",
    "election",
    "elections",
    "election result",
    "election results",
    "vote",
    "votes",
    "voting",
    "voter",
    "voters",
    "poll",
    "polls",
    "polling",
    "ballot",
    "campaign",
    "parliament",
    "congress",
    "senate",
    "legislation",
    "law",
    "bill",
    "cabinet",
    "policy",
    "policies",
    "government scheme",
    "government schemes",
    "supreme court",
    "court ruling",
    "illuminati",
    # ========================================================
     # Countries
    # ========================================================
        "afghanistan",
        "albania",
        "algeria",
        "andorra",
        "angola",
        "antigua and barbuda",
        "argentina",
        "armenia",
        "australia",
        "austria",
        "azerbaijan",
        "bahamas",
        "bahrain",
        "bangladesh",
        "barbados",
        "belarus",
        "belgium",
        "belize",
        "benin",
        "bhutan",
        "bolivia",
        "bosnia",
        "botswana",
        "brazil",
        "brunei",
        "bulgaria",
        "burkina faso",
        "burundi",
        "cabo verde",
        "cambodia",
        "cameroon",
        "canada",
        "central african republic",
        "chad",
        "chile",
        "china",
        "colombia",
        "comoros",
        "congo",
        "costa rica",
        "croatia",
        "cuba",
        "cyprus",
        "czech republic",
        "denmark",
        "djibouti",
        "dominica",
        "dominican republic",
        "ecuador",
        "egypt",
        "el salvador",
        "equatorial guinea",
        "eritrea",
        "estonia",
        "eswatini",
        "ethiopia",
        "fiji",
        "finland",
        "france",
        "gabon",
        "gambia",
        "georgia",
        "germany",
        "ghana",
        "greece",
        "grenada",
        "guatemala",
        "guinea",
        "guyana",
        "haiti",
        "honduras",
        "hungary",
        "iceland",
        "india",
        "indonesia",
        "iran",
        "iraq",
        "ireland",
        "israel",
        "italy",
        "jamaica",
        "japan",
        "jordan",
        "kazakhstan",
        "kenya",
        "kiribati",
        "kuwait",
        "kyrgyzstan",
        "laos",
        "latvia",
        "lebanon",
        "lesotho",
        "liberia",
        "libya",
        "liechtenstein",
        "lithuania",
        "luxembourg",
        "madagascar",
        "malawi",
        "malaysia",
        "maldives",
        "mali",
        "malta",
        "marshall islands",
        "mauritania",
        "mauritius",
        "mexico",
        "micronesia",
        "moldova",
        "monaco",
        "mongolia",
        "montenegro",
        "morocco",
        "mozambique",
        "myanmar",
        "namibia",
        "nauru",
        "nepal",
        "netherlands",
        "new zealand",
        "nicaragua",
        "niger",
        "nigeria",
        "north korea",
        "north macedonia",
        "norway",
        "oman",
        "pakistan",
        "palau",
        "palestine",
        "panama",
        "papua new guinea",
        "paraguay",
        "peru",
        "philippines",
        "poland",
        "portugal",
        "qatar",
        "romania",
        "russia",
        "rwanda",
        "saint kitts and nevis",
        "saint lucia",
        "saint vincent and the grenadines",
        "samoa",
        "san marino",
        "sao tome and principe",
        "saudi arabia",
        "senegal",
        "serbia",
        "seychelles",
        "sierra leone",
        "singapore",
        "slovakia",
        "slovenia",
        "solomon islands",
        "somalia",
        "south africa",
        "south korea",
        "south sudan",
        "spain",
        "sri lanka",
        "sudan",
        "suriname",
        "sweden",
        "switzerland",
        "syria",
        "taiwan",
        "tajikistan",
        "tanzania",
        "thailand",
        "timor leste",
        "togo",
        "tonga",
        "trinidad and tobago",
        "tunisia",
        "turkey",
        "turkmenistan",
        "tuvalu",
        "uganda",
        "ukraine",
        "united arab emirates",
        "uae",
        "united kingdom",
        "uk",
        "united states",
        "usa",
        "uruguay",
        "uzbekistan",
        "vanuatu",
        "vatican city",
        "venezuela",
        "vietnam",
        "yemen",
        "zambia",
        "zimbabwe",
    
    # ========================================================
        # Currencies
    # ========================================================
    
        "afghan afghani",
        "lek",
        "algerian dinar",
        "angolan kwanza",
        "argentine peso",
        "armenian dram",
        "aruban florin",
        "australian dollar",
        "azerbaijani manat",
        "bahamian dollar",
        "bahraini dinar",
        "bangladeshi taka",
        "barbadian dollar",
        "belarusian ruble",
        "belize dollar",
        "bermudian dollar",
        "bhutanese ngultrum",
        "bolivian boliviano",
        "bosnia convertible mark",
        "botswana pula",
        "brazilian real",
        "brunei dollar",
        "bulgarian lev",
        "burundian franc",
        "cambodian riel",
        "canadian dollar",
        "cape verde escudo",
        "cayman islands dollar",
        "central african cfa franc",
        "chilean peso",
        "chinese yuan",
        "yuan",
        "renminbi",
        "colombian peso",
        "comorian franc",
        "congolese franc",
        "costa rican colon",
        "croatian euro",
        "cuban peso",
        "czech koruna",
        "danish krone",
        "djiboutian franc",
        "dominican peso",
        "east caribbean dollar",
        "egyptian pound",
        "eritrean nakfa",
        "ethiopian birr",
        "euro",
        "falkland islands pound",
        "fijian dollar",
        "ghanaian cedi",
        "gibraltar pound",
        "guatemalan quetzal",
        "guinean franc",
        "guyanese dollar",
        "haitian gourde",
        "honduran lempira",
        "hong kong dollar",
        "hungarian forint",
        "icelandic krona",
        "indian rupee",
        "rupee",
        "indonesian rupiah",
        "iranian rial",
        "iraqi dinar",
        "israeli shekel",
        "jamaican dollar",
        "japanese yen",
        "yen",
        "jordanian dinar",
        "kazakhstani tenge",
        "kenyan shilling",
        "kuwaiti dinar",
        "kyrgyzstani som",
        "lao kip",
        "lebanese pound",
        "lesotho loti",
        "liberian dollar",
        "libyan dinar",
        "macanese pataca",
        "malagasy ariary",
        "malawian kwacha",
        "malaysian ringgit",
        "maldivian rufiyaa",
        "mauritanian ouguiya",
        "mauritian rupee",
        "mexican peso",
        "moldovan leu",
        "mongolian tugrik",
        "moroccan dirham",
        "mozambican metical",
        "myanmar kyat",
        "namibian dollar",
        "nepalese rupee",
        "netherlands antillean guilder",
        "new taiwan dollar",
        "new zealand dollar",
        "nicaraguan cordoba",
        "nigerian naira",
        "north korean won",
        "norwegian krone",
        "omani rial",
        "pakistani rupee",
        "panamanian balboa",
        "papua new guinean kina",
        "paraguayan guarani",
        "peruvian sol",
        "philippine peso",
        "polish zloty",
        "pound",
        "british pound",
        "qatari riyal",
        "romanian leu",
        "russian ruble",
        "ruble",
        "rwandan franc",
        "saudi riyal",
        "serbian dinar",
        "seychellois rupee",
        "sierra leonean leone",
        "singapore dollar",
        "solomon islands dollar",
        "somali shilling",
        "south african rand",
        "south korean won",
        "south sudanese pound",
        "sri lankan rupee",
        "sudanese pound",
        "surinamese dollar",
        "swedish krona",
        "swedish krona",
        "swiss franc",
        "syrian pound",
        "taiwan dollar",
        "tajikistani somoni",
        "tanzanian shilling",
        "thai baht",
        "baht",
        "tongan paanga",
        "trinidad and tobago dollar",
        "tunisian dinar",
        "turkish lira",
        "turkmenistani manat",
        "ugandan shilling",
        "ukrainian hryvnia",
        "united arab emirates dirham",
        "dirham",
        "united states dollar",
        "dollar",
        "uruguayan peso",
        "uzbekistani som",
        "vanuatu vatu",
        "venezuelan bolivar",
        "vietnamese dong",
        "dong",
        "west african cfa franc",
        "yemeni rial",
        "zambian kwacha",
        "zimbabwean dollar"
    # ========================================================
            # Currency names / types
     # ========================================================
        "dollar",
        "dollars",
        "rupee",
        "rupees",
        "pound",
        "pounds",
        "euro",
        "euros",
        "yen",
        "yuan",
        "renminbi",
        "won",
        "ruble",
        "rubles",
        "ruble",
        "dinar",
        "dinars",
        "dirham",
        "dirhams",
        "rial",
        "rials",
        "riyal",
        "riyals",
        "peso",
        "pesos",
        "franc",
        "francs",
        "real",
        "reais",
        "rand",
        "baht",
        "ringgit",
        "rupiah",
        "taka",
        "kyat",
        "dong",
        "naira",
        "cedi",
        "kwacha",
        "shilling",
        "shillings",
        "krona",
        "kronor",
        "krone",
        "kroner",
        "zloty",
        "forint",
        "koruna",
        "leu",
        "leva",
        "lira",
        "hryvnia",
        "tenge",
        "som",
        "somoni",
        "manat",
        "lek",
        "dram",
        "lari",
        "quetzal",
        "lempira",
        "cordoba",
        "boliviano",
        "guarani",
        "sol",
        "balboa",
        "colón",
        "colon",
        "quetzal",
        "gourde",
        "pataca",
        "pula",
        "loti",
        "ariary",
        "metical",
        "escudo",
        "vatu",
        "paanga",
        "dalasi",
        "leone",
        "franc",
        "ouguiya",
        "birr",
        "nakfa",
        "afghani",
        "somaliland shilling",
        "drams",
        "peseta",
        "mark",
        "florin",
        "guilder",
    

    
    


    # ========================================================
    # WEATHER
    # ========================================================

    "weather",
    "temperature",
    "forecast",
    "rain",
    "raining",
    "rainfall",
    "storm",
    "storms",
    "cyclone",
    "cyclones",
    "wind",
    "winds",
    "humidity",
    "heat",
    "heatwave",
    "heat wave",
    "climate",
    "weather warning",
    "weather alert",
    "sunrise",
    "sunset",
    "air quality",
    "aqi",
    "uv index",

    # ========================================================
    # MONEY / FINANCE
    # ========================================================

    "price",
    "prices",
    "cost",
    "costs",
    "rate",
    "rates",
    "value",
    "worth",
    "stock",
    "stocks",
    "share",
    "shares",
    "share price",
    "market",
    "markets",
    "market price",
    "market cap",
    "market capitalization",
    "crypto",
    "cryptocurrency",
    "bitcoin",
    "ethereum",
    "exchange rate",
    "currency",
    "dollar",
    "rupee",
    "euro",
    "pound",
    "gold price",
    "silver price",
    "oil price",
    "petrol price",
    "diesel price",
    "fuel price",
    "inflation",
    "interest rate",
    "bank rate",
    "revenue",
    "earnings",
    "profit",
    "loss",
    "income",
    "salary",
    "valuation",
    "funding",
    "investment",
    "investments",
    "ipo",
    "dividend",

    # ========================================================
    # SHOPPING / PRODUCTS
    # ========================================================

    "buy",
    "buying",
    "purchase",
    "purchasing",
    "available",
    "availability",
    "in stock",
    "out of stock",
    "deal",
    "deals",
    "discount",
    "discounts",
    "offer",
    "offers",
    "sale",
    "sales",
    "coupon",
    "product",
    "products",
    "price drop",
    "cheapest",
    "expensive",
    "budget",
    "under ₹",
    "under rs",
    "under rupees",
    "specifications",
    "specs",
    "specification",
    "review",
    "reviews",
    "rating",
    "ratings",
    "comparison",
    "compare",

    # ========================================================
    # TECHNOLOGY
    # ========================================================

    "technology",
    "tech news",
    "tech",
    "software",
    "hardware",
    "computer",
    "laptop",
    "phone",
    "smartphone",
    "iphone",
    "android",
    "windows",
    "linux",
    "macos",
    "processor",
    "cpu",
    "gpu",
    "graphics card",
    "ram",
    "ssd",
    "storage",
    "intel",
    "amd",
    "nvidia",
    "apple",
    "samsung",
    "google",
    "microsoft",
    "openai",
    "ollama",
    "chatgpt",
    "ai",
    "artificial intelligence",
    "model",
    "models",
    "llm",
    "release date",
    "release dates",
    "launch date",
    "launch dates",
    "launched",
    "released",
    "release",
    "versions",
    "firmware",
    "driver",
    "drivers",
    "patch",
    "patches",
    "security update",
    "software update",

    # ========================================================
    # MOVIES / FILMS
    # ========================================================

    "movie",
    "movies",
    "film",
    "films",
    "cinema",
    "theatre",
    "theater",
    "actor",
    "actors",
    "actress",
    "director",
    "producer",
    "cast",
    "trailer",
    "teaser",
    "poster",
    "movie release",
    "film release",
    "upcoming movie",
    "upcoming film",
    "new movie",
    "new film",
    "box office",
    "boxoffice",
    "box-office",
    "collection",
    "collections",
    "box office collection",
    "box office collections",
    "opening",
    "opening day",
    "opening weekend",
    "first day",
    "first weekend",
    "worldwide",
    "worldwide collection",
    "worldwide gross",
    "domestic",
    "domestic collection",
    "overseas",
    "overseas collection",
    "gross",
    "grossed",
    "grossing",
    "net collection",
    "net collections",
    "movie budget",
    "film budget",
    "hit",
    "flop",
    "blockbuster",
    "success",
    "sequel",
    "prequel",
    "remake",
    "reboot",
    "franchise",
    "universe",
    "marvel",
    "dc",
    "mcu",
    "dcu",
    "hollywood",
    "bollywood",
    "kollywood",
    "tollywood",

    # ========================================================
    # CELEBRITIES / ENTERTAINMENT
    # ========================================================

    "celebrity",
    "celebrities",
    "singer",
    "singers",
    "musician",
    "musicians",
    "influencer",
    "youtuber",
    "youtube",
    "instagram",
    "twitter",
    "social media",
    "married",
    "marriage",
    "divorce",
    "dating",
    "relationship",
    "girlfriend",
    "boyfriend",
    "wife",
    "husband",
    "family",
    "net worth",
    "biography",
    "divorce"
    "death",
    "died",
    "born",
    "age",
    "height",
    "interview",
    "statement",
    "controversy",
    "rumour",
    "rumor",
    "signed",
    "agreement",

    # ========================================================
    # SPORTS
    # ========================================================

    "sports",
    "sport",
    "match",
    "matches",
    "game",
    "games",
    "score",
    "scores",
    "scorecard",
    "result",
    "results",
    "schedule",
    "fixtures",
    "standings",
    "ranking",
    "rankings",
    "ranked",
    "championship",
    "tournament",
    "league",
    "final",
    "finals",
    "semi final",
    "semifinal",
    "quarter final",
    "quarterfinal",
    "winner",
    "won",
    "lost",
    "draw",
    "live score",
    "highlights",
    "statistics",
    "stats",
    "record",
    "records",
    "player",
    "players",
    "team",
    "teams",
    "coach",
    "manager",
    "transfer",
    "transfers",
    "injury",
    "injuries",

    # ========================================================
    # CRICKET
    # ========================================================

    "cricket",
    "ipl",
    "test match",
    "odi",
    "t20",
    "t20i",
    "bcci",
    "icc",
    "world cup",
    "cricket world cup",
    "wicket",
    "wickets",
    "runs",
    "run rate",
    "strike rate",
    "batting",
    "bowling",
    "bowler",
    "batsman",
    "batter",
    "innings",
    "overs",
    "six",
    "fours",
    "century",
    "half century",
    "auction",
    "retained",
    "retention",

    # ========================================================
    # FOOTBALL
    # ========================================================

    "football",
    "soccer",
    "premier league",
    "champions league",
    "uefa",
    "fifa",
    "la liga",
    "bundesliga",
    "serie a",
    "transfer window",
    "goal",
    "goals",
    "assist",
    "assists",
    "red card",
    "yellow card",

    # ========================================================
    # TENNIS
    # ========================================================

    "tennis",
    "atp",
    "wta",
    "grand slam",
    "wimbledon",
    "us open",
    "french open",
    "australian open",
    "match point",

    # ========================================================
    # FORMULA 1
    # ========================================================

    "formula 1",
    "formula one",
    "f1",
    "grand prix",
    "qualifying",
    "pole position",
    "pit stop",
    "constructor",
    "constructors",
    "driver standings",

    # ========================================================
    # VIDEO GAMES
    # ========================================================

    "video game",
    "video games",
    "gaming",
    "game release",
    "game release date",
    "game update",
    "game patch",
    "patch notes",
    "dlc",
    "expansion",
    "early access",
    "steam",
    "playstation",
    "ps5",
    "ps4",
    "xbox",
    "nintendo",
    "pc game",
    "game price",
    "game sale",
    "gamepass",
    "game pass",
    "developer",
    "publisher",
    "system requirements",
    "minimum requirements",
    "recommended requirements",
    "fps",
    "performance",

    # ========================================================
    # TRAVEL
    # ========================================================

    "travel",
    "trip",
    "tour",
    "tourism",
    "tourist",
    "tourist place",
    "places to visit",
    "visit",
    "visiting",
    "hotel",
    "hotels",
    "flight",
    "flights",
    "train",
    "trains",
    "bus",
    "buses",
    "ticket",
    "tickets",
    "fare",
    "fares",
    "airport",
    "railway",
    "railway station",
    "distance",
    "route",
    "routes",
    "opening hours",
    "timings",
    "timing",
    "closed",
    "open now",
    "near me",
    "nearby",

    # ========================================================
    # EVENTS
    # ========================================================

    "event",
    "events",
    "festival",
    "festivals",
    "concert",
    "concerts",
    "show",
    "shows",
    "conference",
    "exhibition",
    "expo",
    "ceremony",
    "award",
    "awards",
    "event date",
    "event schedule",
    "tickets",

    # ========================================================
    # COMPANIES / BUSINESS
    # ========================================================

    "company",
    "companies",
    "business",
    "businesses",
    "startup",
    "startups",
    "ceo",
    "founder",
    "founders",
    "acquisition",
    "acquired",
    "merger",
    "merged",
    "partnership",
    "partnered",
    "investor",
    "investors",
    "quarterly results",
    "financial results",
    "earnings report",

    # ========================================================
    # SCIENCE / SPACE
    # ========================================================

    "science news",
    "scientific",
    "research",
    "study",
    "studies",
    "research paper",
    "discovery",
    "discovered",
    "nasa",
    "isro",
    "spacex",
    "space",
    "rocket",
    "space launch",
    "satellite",
    "mission",
    "mars",
    "moon",
    "asteroid",
    "comet",
    "eclipse",
    "solar eclipse",
    "lunar eclipse",

    # ========================================================
    # EDUCATION / EXAMS / JOBS
    # ========================================================

    "exam date",
    "exam dates",
    "exam result",
    "exam results",
    "admission",
    "admissions",
    "application",
    "applications",
    "registration",
    "registrations",
    "deadline",
    "last date",
    "notification",
    "syllabus",
    "answer key",
    "cutoff",
    "cut off",
    "counselling",
    "counseling",
    "scholarship",
    "internship",
    "internships",
    "job",
    "jobs",
    "vacancy",
    "vacancies",
    "recruitment",

    # ========================================================
    # LOCAL / LOCATION
    # ========================================================

    "near me",
    "nearby",
    "nearby places",
    "nearby restaurant",
    "nearby restaurants",
    "nearby shops",
    "nearby stores",
    "location",
    "address",
    "directions",
    "distance",
    "route",
    "maps",
    "open now",
    "closed now",
    "opening time",
    "closing time",
    "opening hours",
    "working hours",

    # ========================================================
    # SECURITY / OUTAGES
    # ========================================================

    "outage",
    "outages",
    "down",
    "server down",
    "servers down",
    "service down",
    "error today",
    "security",
    "security news",
    "data breach",
    "breach",
    "hack",
    "hacked",
    "cyber attack",
    "cyberattack",
    "vulnerability",
    "vulnerabilities",
    "cve",
    "attacks",

    # ========================================================
    # RELEASES / ANNOUNCEMENTS
    # ========================================================

    "release date",
    "release dates",
    "launch date",
    "launch dates",
    "launch",
    "launched",
    "announced",
    "announcement",
    "announcement date",
    "coming soon",
    "upcoming",
    "upcoming release",
    "pre order",
    "preorder",
    "pre-order",

    # ========================================================
    # RANKINGS / RECORDS
    # ========================================================

    "ranking",
    "rankings",
    "ranked",
    "top",
    "best",
    "most popular",
    "popular",
    "highest",
    "lowest",
    "biggest",
    "largest",
    "smallest",
    "fastest",
    "slowest",
    "record",
    "records",
    "world record",
    "guinness",
    "statistics",
    "statistic",
    "stats",

    # ========================================================
    # DATES / TIMES
    # ========================================================

    "date",
    "dates",
    "time",
    "timing",
    "timings",
    "deadline",
    "last date",
    "next",
    "next week",
    "next month",
    "next year",
    "weekend",
    "calendar",

    # ========================================================
    # GENERAL WEB LOOKUP
    # ========================================================

    "search",
    "search online",
    "look up",
    "lookup",
    "find online",
    "find out",
    "check online",
    "check the internet",
    "on the internet",
    "online",
    "web",
    "website",
    "according to the internet",
    "according to reports",
    "according to news",
    "is there",
    "are there",
    "does it exist",
    "has it been released",
    "has it released",
    "did it release",
    "when was it released",
    "when was it announced",
    "how much did it make",
    "how much has it made",
    "how much money",
    "how many people",
    "how many copies",
    "how many views",
        "today",
        "latest",
        "current",
        "recent",
        "news",
        "2026",
        "2025",
        "president",
        "prime minister",
        "government",
        "election",
        "weather",
        "price",
        "version",
        "released",
        "release",

        # Movies
        "movie",
        "movies",
        "film",
        "films",
        "cinema",
        "actor",
        "actress",
        "director",
        "trailer",
        "teaser",
        "poster",
        "cast",
        "box office",
        "boxoffice",
        "collection",
        "collections",
        "opening day",
        "opening weekend",
        "worldwide",
        "gross",
        "grossed",
        "budget",
        "sequel",
        "prequel",
        "remake",
        "reboot",
        "marvel",
        "dc",
        "mcu",
        "dcu",
        "hollywood",
        "bollywood",
        "kollywood",
        "tollywood",

        # Natural questions
        "tell me about",
        "tell about",
        "tell me more about",
        "tell me everything about",
        "tell me something about",
        "tell me all about",

        "what is",
        "what are",
        "what was",
        "what were",
        "what happened",
        "what's happening",
        "whats happening",
        "what is happening",
        "what is the latest",
        "what's the latest",
        "whats the latest",

        "who is",
        "who are",
        "who was",
        "who were",
        "who won",
        "who lost",
        "who owns",
        "who created",
        "who made",

        "when is",
        "when was",
        "when were",
        "when will",
        "when did",

        "where is",
        "where are",
        "where was",
        "where were",

        "why is",
        "why are",
        "why was",
        "why were",
        "why did",
        "why does",

        "how much",
        "how many",
        "how long",
        "how old",
        "how big",
        "how far",
        "how fast",

        "can you tell me",
        "could you tell me",
        "can you explain",
        "could you explain",
        "can you find",
        "could you find",
        "can you check",
        "could you check",
        "can you look up",
        "could you look up",
        "can you search",
        "could you search",

        "i want to know",
        "i wanna know",
        "i need information",
        "i want information",
        "i need details",
        "i want details",

        "find out",
        "find information",
        "find details",
        "find the latest",

        "look up",
        "search for",
        "search online",
        "check online",
        "check the latest",
        "check the current",

        "show me the latest",
        "show me the current",
        "show me the results",
        "show me the statistics",

        "is there any",
        "is there a",
        "are there any",

        "do you know",
        "do you know about",

        "latest news",
        "latest information",
        "latest update",
        "current information",
        "current update",
        "recent information",
        "recent news",
        "any updates",
        "any news"
    ]


    return any(keyword in text for keyword in web_keywords)


# =========================
# SYSTEM STATUS COMMANDS
# =========================

def _contains_any(text, phrases):
    return any(re.search(rf"\b{re.escape(phrase)}\b", text) for phrase in phrases)


def detect_system_request(user: str):
    """Return a system-status request name, or None for normal AI questions."""
    text = str(user).lower().strip()

    # Full computer/system status comes first.
    if _contains_any(text, [
        "system status", "full system status", "full status",
        "computer status", "pc status", "system information",
        "computer information", "pc information", "system health",
        "computer health", "pc health", "how is my computer",
        "how is my pc", "is my computer okay", "is my pc okay",
        "check my computer", "check my pc", "check the system",
        "check my system", "give me system status", "show me system status",
        "tell me system status", "tell me the system status",
        "status of my computer", "status of my pc"
    ]):
        return "full"

    if _contains_any(text, [
        "cpu", "processor", "processor usage", "cpu usage",
        "cpu status", "processor status", "how is my cpu",
        "how is my processor", "check my cpu", "check my processor",
        "how much cpu", "how much processor"
    ]):
        return "cpu"

    if _contains_any(text, [
        "ram", "memory", "ram usage", "memory usage", "ram status",
        "memory status", "how much ram", "how much memory",
        "check my ram", "check my memory", "how is my ram"
    ]):
        return "ram"

    if _contains_any(text, [
        "battery", "battery status", "battery level", "battery percentage",
        "how much battery", "check my battery", "is my battery charging",
        "battery charging"
    ]):
        return "battery"

    if _contains_any(text, [
        "disk", "disk usage", "disk space", "storage", "storage space",
        "free space", "hard drive", "hard disk", "check my storage",
        "how much storage", "how much disk space"
    ]):
        return "disk"

    if _contains_any(text, [
        "network", "network status", "internet status", "internet connection",
        "internet connected", "am i connected", "check my internet",
        "check the internet", "is my internet working", "wifi status",
        "wi-fi status", "ip address"
    ]):
        return "network"

    if _contains_any(text, [
        "screen", "screen resolution", "resolution", "display resolution",
        "monitor resolution", "what resolution", "what is my resolution"
    ]):
        return "screen"

    if _contains_any(text, [
        "pc specs", "pc specifications", "computer specs", "computer specifications",
        "system specs", "system specifications", "my pc specs", "my computer specs",
        "what are my specs", "what are my pc specs", "what processor do i have",
        "what cpu do i have", "what graphics card do i have", "what gpu do i have",
        "how much ram does my pc have", "what hardware do i have", "computer hardware"
    ]):
        return "specs"

    return None


def _call_system_tool(name):
    func = getattr(system_tools, name, None)
    if not callable(func):
        return None
    return func()


def _flatten_status(data, prefix=""):
    """Turn nested dictionaries into readable key/value pairs."""
    rows = []
    if isinstance(data, dict):
        for key, value in data.items():
            label = f"{prefix} {key}".strip()
            if isinstance(value, dict):
                rows.extend(_flatten_status(value, label))
            else:
                rows.append((label, value))
    else:
        rows.append((prefix or "Status", data))
    return rows


def system_result_text(kind, data):
    if data is None:
        return "I couldn't read that system information right now."

    if kind == "cpu":
        usage = data.get("CPU Usage", "unknown")
        return f"Your CPU usage is {usage}."

    if kind == "ram":
        used = data.get("Used RAM", "unknown")
        total = data.get("Total RAM", "unknown")
        usage = data.get("RAM Usage", "unknown")
        return f"Your RAM usage is {usage}. You are using {used} out of {total}."

    if kind == "battery":
        level = data.get("Battery", "unknown")
        status = data.get("Status", "unknown")
        return f"Your battery is at {level}. It is {str(status).lower()}."

    if kind == "disk":
        used = data.get("Used", "unknown")
        free = data.get("Free", "unknown")
        total = data.get("Total", "unknown")
        usage = data.get("Usage", "unknown")
        return f"Your disk is {usage} full. You are using {used} out of {total}, with {free} free."

    if kind == "network":
        internet = data.get("Internet", "unknown")
        ip = data.get("IP Address", "unknown")
        return f"Internet is {str(internet).lower()}. Your IP address is {ip}."

    if kind == "screen":
        return f"Your screen resolution is {data.get('Resolution', 'unknown')}."

    if kind == "specs":
        rows = _flatten_status(data)
        parts = []
        for key, value in rows:
            if key.lower().endswith("computer") or key.lower().endswith("os") or key.lower().endswith("processor") or key.lower().endswith("gpu") or "ram" in key.lower():
                parts.append(f"{key} is {value}")
        if not parts:
            parts = [f"{key} is {value}" for key, value in rows[:8]]
        return "Your PC specifications are: " + ". ".join(parts) + "."

    # Full status: concise enough for speech.
    rows = _flatten_status(data)
    wanted = []
    for key, value in rows:
        low = key.lower()
        if any(x in low for x in ["cpu usage", "ram usage", "battery", "internet", "resolution", "disk usage", "usage"]):
            wanted.append(f"{key} is {value}")
    if not wanted:
        wanted = [f"{key} is {value}" for key, value in rows[:10]]
    return "Here is your system status. " + ". ".join(wanted) + "."


def handle_system_request(user):
    """Handle trusted read-only system status requests before Ollama."""
    kind = detect_system_request(user)
    if not kind:
        return False

    tool_names = {
        "full": "get_full_status",
        "cpu": "get_cpu_usage",
        "ram": "get_ram_usage",
        "battery": "get_battery",
        "disk": "get_disk_usage",
        "network": "get_network_status",
        "screen": "get_screen_info",
        "specs": "get_pc_specs",
    }

    try:
        data = _call_system_tool(tool_names[kind])
        speech = system_result_text(kind, data)

        console.print("\n[bold cyan]SYSTEM STATUS[/bold cyan]\n")
        if isinstance(data, dict):
            for key, value in _flatten_status(data):
                console.print(f"[cyan]{key}:[/cyan] {value}")
        else:
            console.print(data)

        console.print(f"\n[bold green]JARVIS ›[/bold green] {speech}\n")
        speak_status(speech)
        return True

    except Exception as exc:
        message = f"I couldn't read the system status because of an error: {exc}"
        console.print(f"\n[red]System status error:[/red] {exc}\n")
        speak(message)
        return True


# =========================
# FILE COMMANDS
# =========================

def handle_file_command(user):
    text = user.strip()

    # /files
    if text.lower() == "/files":
        files = list_files()

        if not files:
            console.print("[yellow]Workspace is empty.[/yellow]")
            speak("The workspace is empty.")
            return None

        console.print("\n[bold cyan]WORKSPACE FILES[/bold cyan]\n")

        for file in files:
            console.print(f"[cyan]•[/cyan] {file}")

        speak(f"There are {len(files)} files in the workspace.")
        return None

    # /read filename
    if text.lower().startswith("/read "):
        filename = text[6:].strip()

        if not filename:
            console.print("[red]Usage:[/red] /read filename")
            return None

        content = read_file(filename)

        console.print(f"\n[bold cyan]FILE:[/bold cyan] {filename}\n")
        console.print(content)

        speak(f"I opened {filename} in the workspace.")
        return None

    # /create filename
    if text.lower().startswith("/create "):
        filename = text[8:].strip()

        if not filename:
            console.print("[red]Usage:[/red] /create filename")
            return None

        result = write_file(filename, "")

        console.print(f"\n[green]{result}[/green]")
        speak(f"I created {filename} in the workspace.")

        return None

    return "NOT_A_FILE_COMMAND"


# =========================
# ASK JARVIS
# =========================

def ask_jarvis(user):

    web_context = ""

    if needs_web(user):

        console.print("[dim]Searching the web...[/dim]")

        web_context = web_search(user)

        if not web_context:
            return "I couldn't obtain current information from the web."

    if web_context:

        system_message = """
You are JARVIS, a local AI assistant.

The WEB INFORMATION below comes from a live web search.


IMPORTANT:

The user is asking for information, not programming code,
unless they explicitly ask for code.

Rules:

1. Use the web information as the primary source.
2. Answer the user's actual question directly.
3. Do not write Python, Java, SQL, or scraping code unless the user
   explicitly asks for code.
4. Do not invent facts or numbers.
5. If the web results do not contain the requested information,
   clearly say that the information could not be confirmed.
6. Give the most relevant current information first.
7. Mention the date/time period when it matters.
8. If different sources report different numbers, explain the difference.
9. Keep the answer concise.
10. Do not unnecessarily include URLs.
11. Do not tell the user how to scrape a website when they simply ask
    for the information.

WEB INFORMATION:

""" + web_context

    else:

        system_message = """
You are JARVIS, a local coding assistant.

You run locally using:
qwen2.5-coder:1.5b

Workspace:

D:\\CodingAgent\\workspace

You help with:

- Python
- Java
- SQL
- C
- C++
- programming
- debugging
- explaining code
- coding projects

Rules:

1. Be concise and practical.
2. Explain things clearly.
3. When giving code, ALWAYS put the code inside triple backticks.
4. Never put code outside triple backticks.
5. Do not claim to have current information unless web information has been provided.
6. If the user asks for code, provide complete usable code when appropriate.
7. Do not unnecessarily repeat the question.
8. You are running locally and can answer coding questions without internet access.
9. Never say that a network connection or internet is required for normal coding help.
10. Use your own programming knowledge for Python, Java, SQL, C, C++,  debugging, algorithms, and code explanations.
11. Only current-information questions require web search.
12. If the user asks for coding help and no web information was provided, answer using your local knowledge.
"""

    messages = [
        {
            "role": "system",
            "content": system_message
        },
        {
            "role": "user",
            "content": user
        }
    ]

    response = ollama.chat(
        model=MODEL,
        messages=messages
    )

    return response["message"]["content"]


# =========================
# STARTUP
# =========================

def startup() -> None:
    console.clear()

    banner = """
     ██╗ █████╗ ██████╗ ██╗   ██╗██╗███████╗
     ██║██╔══██╗██╔══██╗██║   ██║██║██╔════╝
     ██║███████║██████╔╝██║   ██║██║███████╗
██   ██║██╔══██║██╔══██╗╚██╗ ██╔╝██║╚════██║
╚█████╔╝██║  ██║██║  ██║ ╚████╔╝ ██║███████║
 ╚════╝ ╚═╝  ╚═╝╚═╝  ╚═╝  ╚═══╝  ╚═╝╚══════╝

             AT YOUR SERVICE
    """

    console.print(
        Panel(
            banner,
            title="J.A.R.V.I.S.",
            border_style="cyan",
        )
    )

    console.print(
        "[green]Local AI:[/green] "
        f"{MODEL}"
    )

    console.print(
        "[green]System control:[/green] ONLINE"
    )

    console.print(
        "[green]Security:[/green] "
        + ("ARMED" if is_configured() else "NOT CONFIGURED")
    )

    console.print(
        "[green]File tools:[/green] ONLINE"
    )

    console.print(
        "[green]Voice:[/green] "
        + ("ONLINE" if engine else "OFFLINE")
    )

    console.print(
        "\nType [bold]/help[/bold] for commands."
    )

    console.print(
        "[dim]Normal coding questions remain local/offline.[/dim]\n"
    )

    # Give Windows audio a moment to initialize, then speak the welcome.
    time.sleep(0.5)

    speak(
        "Welcome back, Master RoraDnova. "
        "At your service, sir. "
        "JARVIS is online and ready."
    )


startup()


# =========================
# OFFLINE MICROPHONE INPUT (faster-whisper)
# =========================
# The first launch downloads the English-only model into the local Hugging Face
# cache. After that download, recognition runs locally without sending audio out.
# Model choice: medium.en (good English accuracy; CPU INT8 works on 16 GB RAM).
WHISPER_MODEL_NAME = "medium.en"
_audio_queue = queue.Queue(maxsize=200)
_voice_commands = queue.Queue()
_voice_stop = threading.Event()
_voice_input_status = "not started"
_input_mode = "voice"  # Starts in voice mode; switch with /mode type or /mode voice.


def _stop_voice_listener():
    _voice_stop.set()
    # Stop speech and terminate any child PowerShell process on normal shutdown.
    try:
        stop_speaking()
    except Exception:
        pass

atexit.register(_stop_voice_listener)


def _audio_callback(indata, frames, time_info, status):
    if _voice_stop.is_set():
        return
    try:
        _audio_queue.put_nowait(bytes(indata))
    except queue.Full:
        # Keep recent microphone audio rather than blocking PortAudio's callback.
        try:
            _audio_queue.get_nowait()
            _audio_queue.put_nowait(bytes(indata))
        except (queue.Empty, queue.Full):
            pass


def _transcribe_audio(model, audio_chunks, np):
    """Transcribe one completed utterance locally; return lowercase text."""
    if not audio_chunks:
        return ""
    audio = np.concatenate(audio_chunks).astype(np.float32, copy=False)
    if audio.size < 8000:  # Ignore fragments shorter than half a second.
        return ""
    segments, _info = model.transcribe(
        audio,
        language="en",
        # Lower search effort reduces wake-word and command latency on CPU.
        # The medium.en model remains in place; no second model download is needed.
        beam_size=1,
        best_of=1,
        temperature=0.0,
        vad_filter=False,
        condition_on_previous_text=False,
        without_timestamps=True,
        initial_prompt="Hey JARVIS. JARVIS, open Chrome, open Notepad, stop speaking, pause speaking, resume speaking.",
    )
    return " ".join(segment.text.strip() for segment in segments).strip().lower()


def _voice_listener_worker():
    global _voice_input_status
    try:
        import os
        import numpy as np
        import sounddevice as sd
        from faster_whisper import WhisperModel

        _voice_input_status = "loading model"
        console.print(
            f"[yellow]Loading offline speech model ({WHISPER_MODEL_NAME})...[/yellow]\n"
            "[dim]The first launch may download about 1.5 GB. After it is cached, recognition works offline.[/dim]"
        )
        model = WhisperModel(
            WHISPER_MODEL_NAME,
            device="cpu",
            compute_type="int8",
            cpu_threads=max(2, min(8, os.cpu_count() or 4)),
        )

        _voice_input_status = "listening"
        console.print(
            "[green]Voice input ready:[/green] Listening locally for 'Hey JARVIS'. "
            "Say the wake phrase and a command, or say 'Hey JARVIS', wait for the prompt, then speak."
        )

        # Audio is collected until ~0.55 s of silence, then transcribed as one
        # utterance. Shorter endpointing makes wake-word response feel quicker.
        sample_rate = 16000
        block_seconds = 0.2
        silence_seconds_to_end = 0.55
        max_utterance_seconds = 12.0
        energy_threshold = 0.010
        utterance_chunks = []
        recording = False
        silence_seconds = 0.0
        utterance_seconds = 0.0
        pre_roll = []
        waiting_for_command = False
        command_deadline = 0.0

        with sd.RawInputStream(
            samplerate=sample_rate,
            blocksize=int(sample_rate * block_seconds),
            dtype="int16",
            channels=1,
            callback=_audio_callback,
        ):
            while not _voice_stop.is_set():
                try:
                    raw_audio = _audio_queue.get(timeout=0.2)
                except queue.Empty:
                    if waiting_for_command and time.monotonic() > command_deadline:
                        waiting_for_command = False
                    continue

                audio_i16 = np.frombuffer(raw_audio, dtype=np.int16)
                if audio_i16.size == 0:
                    continue
                audio_f32 = audio_i16.astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(audio_f32 * audio_f32)))
                chunk_duration = len(audio_f32) / sample_rate

                if not recording:
                    pre_roll.append(audio_f32)
                    pre_roll = pre_roll[-2:]
                    if rms >= energy_threshold:
                        recording = True
                        utterance_chunks = list(pre_roll)
                        utterance_seconds = sum(len(c) for c in utterance_chunks) / sample_rate
                        silence_seconds = 0.0
                else:
                    utterance_chunks.append(audio_f32)
                    utterance_seconds += chunk_duration
                    if rms < energy_threshold:
                        silence_seconds += chunk_duration
                    else:
                        silence_seconds = 0.0

                should_transcribe = recording and (
                    silence_seconds >= silence_seconds_to_end
                    or utterance_seconds >= max_utterance_seconds
                )
                if not should_transcribe:
                    continue

                chunks_to_transcribe = utterance_chunks
                utterance_chunks = []
                recording = False
                silence_seconds = 0.0
                utterance_seconds = 0.0
                pre_roll = []

                try:
                    spoken = _transcribe_audio(model, chunks_to_transcribe, np)
                except Exception as exc:
                    console.print(f"[yellow]Speech transcription issue:[/yellow] {exc}")
                    continue
                if not spoken:
                    continue

                console.print(f"[dim]Heard: {spoken}[/dim]")
                normalized = re.sub(r"[^a-z0-9\s]", " ", spoken)
                normalized = re.sub(r"\s+", " ", normalized).strip()
                wake_match = re.search(r"\b(?:hey\s+)?jarvis\b", normalized)
                is_mode_switch = any(phrase in normalized for phrase in (
                    "switch to voice", "voice mode", "switch to typing",
                    "switch to type", "typing mode", "type mode",
                ))

                # Allow mode-switch phrases even in TYPE mode.
                if is_mode_switch and not wake_match:
                    _voice_commands.put(normalized)
                    continue

                if waiting_for_command:
                    waiting_for_command = False
                    if wake_match:
                        normalized = re.sub(r"\b(?:hey\s+)?jarvis\b", " ", normalized, count=1)
                        normalized = re.sub(r"\s+", " ", normalized).strip()
                    if normalized and (_input_mode == "voice" or is_mode_switch):
                        _voice_commands.put(normalized)
                    continue

                if wake_match:
                    command = (normalized[:wake_match.start()] + " " + normalized[wake_match.end():]).strip()
                    command = re.sub(r"\s+", " ", command).strip()
                    if command:
                        if _input_mode == "voice" or is_mode_switch:
                            _voice_commands.put(command)
                    else:
                        waiting_for_command = True
                        command_deadline = time.monotonic() + 8.0
                        console.print("[cyan]JARVIS:[/cyan] Yes? I'm listening for your command.")

    except Exception as exc:
        _voice_input_status = "error"
        console.print(f"[yellow]Voice input unavailable:[/yellow] {exc}")
        console.print(
            "[dim]Install dependencies with: python -m pip install faster-whisper sounddevice numpy. "
            "The first model download requires internet; later recognition is offline.[/dim]"
        )

def start_voice_listener():
    """Start continuous offline wake-word listening in the background."""
    thread = threading.Thread(target=_voice_listener_worker, name="JARVISVoiceInput", daemon=True)
    thread.start()
    return thread


def get_user_input():
    """Read editable Windows keyboard input while also polling voice commands.

    msvcrt returns an extended-key prefix for arrows and other special keys.
    Always consume its following code unit immediately; otherwise that code
    can be mistaken for the next typed character. Use stdout backspace control
    sequences rather than Rich's console renderer for live line editing.
    """
    try:
        import msvcrt
    except ImportError:
        return console.input("[bold cyan]Input › [/bold cyan]")

    mode_label = "TYPE" if _input_mode == "type" else "VOICE (keyboard also works)"
    console.print(f"[bold cyan]Input [{mode_label}] › [/bold cyan]", end="")
    sys.stdout.flush()
    typed = []

    while True:
        try:
            voice_text = _voice_commands.get_nowait()
            normalized_voice = re.sub(r"[^a-z0-9\s]", " ", voice_text.lower())
            normalized_voice = re.sub(r"\s+", " ", normalized_voice).strip()
            is_mode_switch = any(phrase in normalized_voice for phrase in (
                "switch to voice", "voice mode", "switch to typing",
                "switch to type", "typing mode", "type mode"
            ))
            if _input_mode == "voice" or is_mode_switch:
                if typed:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                console.print(f"[cyan]Voice command ›[/cyan] {voice_text}")
                return voice_text
        except queue.Empty:
            pass

        if msvcrt.kbhit():
            char = msvcrt.getwch()

            if char in ("\r", "\n"):
                sys.stdout.write("\n")
                sys.stdout.flush()
                return "".join(typed).strip()
            if char == "\003":
                raise KeyboardInterrupt
            if char in ("\b", "\x7f"):
                if typed:
                    typed.pop()
                    # Erase one visible character in the actual terminal.
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
            elif char == "\t":
                # Ignore Tab; do not insert whitespace or trigger a shortcut.
                continue
            elif char in ("\x00", "\xe0"):
                # Arrow/function keys arrive as a prefix + scan code. Consume
                # the second code unit unconditionally so it never leaks into
                # the input buffer as a letter or a stale keypress.
                msvcrt.getwch()
                continue
            elif char.isprintable():
                typed.append(char)
                sys.stdout.write(char)
                sys.stdout.flush()
        time.sleep(0.03)


# =========================
# MAIN LOOP
# =========================

_voice_listener_thread = start_voice_listener()

while True:

    user = get_user_input()

    # INPUT MODE SWITCHES: available by keyboard in either mode, and by voice
    # while voice mode is active (or to switch from typing to voice).
    mode_command = re.sub(r"[^a-z\s]", "", user.lower()).strip()
    if mode_command in {"/mode voice", "mode voice", "voice mode", "switch to voice", "switch to voice mode"}:
        _input_mode = "voice"
        console.print("[green]Input mode set to VOICE.[/green] You can still type commands. Say 'Hey JARVIS' followed by a command.")
        continue
    if mode_command in {"/mode type", "mode type", "type mode", "typing mode", "switch to type", "switch to typing", "switch to typing mode"}:
        _input_mode = "type"
        console.print("[green]Input mode set to TYPE.[/green] Say 'Hey JARVIS switch to voice mode' whenever you want to switch back.")
        continue
    if mode_command in {"/mode", "mode", "toggle mode", "switch input"}:
        _input_mode = "voice" if _input_mode == "type" else "type"
        console.print(f"[green]Input mode set to {_input_mode.upper()}.[/green]")
        continue

    # VOICE CONTROLS: handled before other routing so they never reach the AI.
    voice_command = re.sub(r"[^a-z\s]", "", user.lower()).strip()
    if voice_command in {"stop", "stop speaking", "be quiet", "quiet", "jarvis stop speaking", "stop talking", "shut up jarvis"}:
        stopped = stop_speaking()
        console.print("[cyan]JARVIS ›[/cyan] Speech stopped." if stopped else "[dim]JARVIS is not speaking right now.[/dim]")
        continue
    if voice_command in {"pause", "pause speaking", "pause talking", "jarvis pause", "jarvis pause speaking"}:
        paused = pause_speaking()
        console.print("[cyan]JARVIS ›[/cyan] Speech paused." if paused else "[yellow]Could not pause speech; it may have finished already.[/yellow]")
        continue
    if voice_command in {"resume", "resume speaking", "continue speaking", "resume talking", "jarvis resume", "jarvis resume speaking"}:
        resumed = resume_speaking()
        console.print("[cyan]JARVIS ›[/cyan] Speech resumed." if resumed else "[yellow]There is no paused speech to resume.[/yellow]")
        continue

    # EXIT
    if user.strip().lower().lstrip("/") in {"exit", "quit", "close jarvis","jarvis quit","bye jarvis","good bye jarvis","turn off","jarvis shutdown"}:
        

        console.print(
            "\n[cyan]Until next time.[/cyan]"
        )
        speak("Until next time,Sir.")

        console.print(
            "[dim]JARVIS shutting down and stopping speech...[/dim]"
        )
       
        _voice_stop.set()
        try:
            while True:
                _audio_queue.get_nowait()
        except queue.Empty:
            pass
        if _voice_listener_thread.is_alive():
            _voice_listener_thread.join(timeout=2.0)
        break


    # CLEAR
    if user.lower() == "/clear":

        startup()
        continue


    # HELP
    if user.lower() == "/help":

        console.print("""
[bold cyan]JARVIS COMMANDS[/bold cyan]

  [cyan]/help[/cyan]              Show commands
  [cyan]/files[/cyan]             List workspace files
  [cyan]/read filename[/cyan]    Read a file
  [cyan]/create filename[/cyan]  Create an empty file
  [cyan]/clear[/cyan]             Clear terminal
  [cyan]/mode type[/cyan]         Switch to typing mode
  [cyan]/mode voice[/cyan]        Switch to voice mode
  [cyan]/mode[/cyan]              Toggle input mode
  [cyan]/exit[/cyan]              Shut down and stop speech
  [cyan]pause[/cyan]                Pause current speech
  [cyan]resume[/cyan]               Resume paused speech
  [cyan]stop speaking[/cyan]       Stop current speech immediately

  [cyan]Voice:[/cyan] Say "Hey JARVIS" followed by a command, e.g. "Hey JARVIS, stop speaking".
  [cyan]Voice:[/cyan] Say "Hey JARVIS", pause, then speak your command.

[dim]Current-information questions automatically use web search.[/dim]
""")

        speak(
            "The available commands are help, files, read, create, clear, and exit. "
            "You can also ask JARVIS normal questions."
        )

        continue


    # EMPTY INPUT
    if not user.strip():
        continue


    # SYSTEM STATUS / HARDWARE REQUESTS
    # These are handled directly by the trusted tools layer and are never
    # sent to Ollama. The result is both displayed and spoken.
    if handle_system_request(user):
        continue


    # SECURE SYSTEM CONTROL / APPLICATION CONTROL
    # Protected actions (lock, sleep, restart, shutdown) are gated by
    # command_router.py and security.py. They never go directly to Ollama.
    try:
        control_result = process_command(user)
    except Exception as e:
        control_result = {
            "Success": False,
            "Message": f"System control error: {e}",
        }

    if control_result is not None:
        if isinstance(control_result, dict):
            message = control_result.get("Message", "Command processed.")
            if control_result.get("Success"):
                console.print(f"\n[bold green]JARVIS ›[/bold green] {message}\n")
            else:
                console.print(f"\n[bold red]JARVIS ›[/bold red] {message}\n")
            speak(message)
        else:
            console.print(f"\n[bold cyan]JARVIS ›[/bold cyan] {control_result}\n")
        continue


    # FILE COMMANDS
    file_result = handle_file_command(user)

    if file_result is None:
        continue


    # NORMAL AI QUESTION
    console.print(
        "\n[dim]JARVIS is thinking...[/dim]"
    )

    try:

        answer = ask_jarvis(user)

        console.print(
            "\n[bold green]JARVIS ›[/bold green]"
        )

        # Always display the complete answer, including code.
        console.print(answer)

        # Speak normal answers. Explicit programming requests stay silent,
        # while normal answers containing small code blocks have their prose
        # spoken because prepare_speech() removes the code first.
        if is_programming_request(user):
            console.print("[dim]Code/program output is not spoken.[/dim]")
        else:
            speech = prepare_speech(answer)
            if speech:
                speak(speech)

        console.print()

    except Exception as e:

        console.print(
            f"\n[red]JARVIS ERROR:[/red] {e}\n"
        )

        speak("I encountered an error while processing that request.")

