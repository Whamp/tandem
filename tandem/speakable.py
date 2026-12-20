"""Pre-compiled speakable-text preprocessor for spoken agent replies.

Turns Markdown, tables, code blocks, file paths, git SHAs, URLs, CLI flags,
code identifiers, dates/times, units, and technical acronyms into clean,
sentence-per-line English ready for low-latency sentence-pipelined TTS.
"""

from __future__ import annotations

import calendar
import re

_PRESERVE_BRANDS: dict[str, str] = {
    "ElevenLabs": "Eleven Labs",
    "PowerShell": "PowerShell",
    "OpenCode": "OpenCode",
    "GitHub": "GitHub",
    "YouTube": "YouTube",
    "DeepSeek": "DeepSeek",
    "DeepSec": "DeepSec",
    "Tailscale": "Tailscale",
    "Cloudflare": "Cloudflare",
    "SQLite": "sequel lite",
    "WebSocket": "WebSocket",
    "JavaScript": "JavaScript",
    "TypeScript": "TypeScript",
    "PyTorch": "PyTorch",
    "WhatsApp": "WhatsApp",
    "ChatGPT": "Chat G P T",
    "OpenAI": "Open A I",
    "FastAPI": "Fast A P I",
    "macOS": "mac O S",
    "iOS": "i O S",
    "OAuth": "O auth",
    "SGLang": "S G lang",
    "LoRA": "Lora",
    "arXiv": "archive",
    "Node.js": "Node J S",
    "Quickshell": "Quick shell",
    "PipeWire": "Pipe Wire",
    "Hyprland": "Hyper land",
    "Omarchy": "Omarchy",
    "T3Code": "T 3 Code",
}

_PORT_NAMES: dict[str, str] = {
    "80": "eighty",
    "443": "four forty-three",
    "3000": "three thousand",
    "5000": "five thousand",
    "8000": "eight thousand",
    "8080": "eighty eighty",
    "8081": "eighty eighty-one",
    "8443": "eighty-four forty-three",
    "8880": "eighty-eight eighty",
    "8888": "eighty-eight eighty-eight",
    "9000": "nine thousand",
    "11434": "eleven four thirty-four",
}

_EXT_SPOKEN: dict[str, str] = {
    "ts": "dot T S",
    "tsx": "dot T S X",
    "js": "dot J S",
    "mjs": "dot M J S",
    "jsx": "dot J S X",
    "py": "dot P Y",
    "rs": "dot R S",
    "md": "markdown",
    "toml": "dot tommel",
    "json": "dot jason",
    "jsonl": "dot jason lines",
    "yaml": "dot yammel",
    "yml": "dot yammel",
    "ps1": "dot P S 1",
    "exe": "dot exe",
    "sh": "dot S H",
    "env": "dot env",
    "lock": "dot lock",
    "service": "service",
    "cpp": "dot C P P",
    "cu": "dot C U",
    "gguf": "dot G G U F",
    "onnx": "dot onyx",
    "wav": "dot wave",
    "sql": "dot sequel",
    "xml": "dot X M L",
    "html": "dot H T M L",
    "css": "dot C S S",
    "qml": "dot Q M L",
}

_TZ_SPOKEN: dict[str, str] = {
    "PT": "Pacific",
    "PST": "Pacific",
    "PDT": "Pacific",
    "ET": "Eastern",
    "EST": "Eastern",
    "EDT": "Eastern",
    "CT": "Central",
    "MT": "Mountain",
    "UTC": "U T C",
    "GMT": "G M T",
}

_SPACED_ACRONYMS: dict[str, str] = {
    "MCP": "M C P",
    "MCPs": "M C Ps",
    "API": "A P I",
    "APIs": "A P Is",
    "SSH": "S S H",
    "VM": "V M",
    "VMs": "V Ms",
    "CLI": "C L I",
    "CLIs": "C L Is",
    "HTTP": "H T T P",
    "HTTPS": "H T T P S",
    "PDF": "P D F",
    "PDFs": "P D Fs",
    "OCR": "O C R",
    "TTS": "T T S",
    "STT": "S T T",
    "VAD": "V A D",
    "AEC": "A E C",
    "LLM": "L L M",
    "LLMs": "L L Ms",
    "GPU": "G P U",
    "GPUs": "G P Us",
    "CPU": "C P U",
    "CPUs": "C P Us",
    "KV": "K V",
    "URL": "U R L",
    "URLs": "U R Ls",
    "URI": "U R I",
    "URIs": "U R Is",
    "PID": "process I D",
    "PIDs": "process I Ds",
    "AST": "A S T",
    "OS": "O S",
    "CI": "C I",
    "GGUF": "G G U F",
    "RPC": "R P C",
    "IPC": "I P C",
    "PKCE": "P K C E",
    "T3": "T 3",
    "SSD": "S S D",
    "LAN": "lan",
    "WAN": "wan",
    "DNS": "D N S",
    "TLS": "T L S",
    "SSL": "S S L",
    "TCP": "T C P",
    "UDP": "U D P",
    "RTF": "R T F",
    "TTFA": "T T F A",
    "TTFT": "T T F T",
    "FPS": "F P S",
    "UI": "U I",
    "UX": "U X",
    "ID": "I D",
    "IDs": "I Ds",
    "JSON": "Jason",
    "ONNX": "onyx",
    "CUDA": "Cuda",
    "VRAM": "video ram",
    "RAM": "ram",
    "OOM": "out of memory",
    "UNIX": "Unix",
    "AI": "A I",
    "PR": "pull request",
    "PRs": "pull requests",
    "QEMU": "Q emu",
    "GTK": "G T K",
}

_LOW_ACRONYMS: dict[str, str] = {
    "ocr": "O C R",
    "pdf": "P D F",
    "cli": "C L I",
    "mcp": "M C P",
    "tts": "T T S",
    "stt": "S T T",
    "llm": "L L M",
}

_LANG_MAP: dict[str, str] = {
    "py": "Python",
    "python": "Python",
    "ts": "TypeScript",
    "js": "JavaScript",
    "sh": "shell",
    "bash": "shell",
    "rs": "Rust",
    "json": "Jason",
    "toml": "tommel",
    "yaml": "yammel",
    "sql": "sequel",
}

_BRANCH_MAP: dict[str, str] = {
    "feat": "feature",
    "fix": "fix",
    "chore": "chore",
    "docs": "docs",
    "refactor": "refactor",
    "origin": "origin",
}

# Pre-compiled patterns so preprocessing stays sub-millisecond per reply.
_RE_HR = re.compile(r"^\s*[-*_]{3,}\s*$", re.MULTILINE)
_RE_CODE_BLOCK = re.compile(r"```([a-zA-Z0-9_-]*)\n.*?```", re.DOTALL)
_RE_TABLE = re.compile(r"(?:^\|.+\|\s*$\n?){2,}", re.MULTILINE)
_RE_TABLE_SEP = re.compile(r":?-{2,}:?")
_RE_MD_EMPH_CHARS = re.compile(r"[*_`]")
_RE_NUM_SIMPLE = re.compile(r"\d+(?:\.\d+)?%?")
_RE_NUM_VAL = re.compile(r"[\d.,+x×%-]+(?:\s*\S+)?")
_RE_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_RE_BLOCKQUOTE = re.compile(r"^\s*>\s?", re.MULTILINE)
_RE_HEADING = re.compile(r"^#{1,6}\s*(.+?)\s*$", re.MULTILINE)
_RE_BULLET = re.compile(r"^\s*[-*+]\s+", re.MULTILINE)
_RE_NUMLIST = re.compile(r"^\s*\d+\.\s+", re.MULTILINE)
_RE_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_RE_ITALIC = re.compile(r"(?<!\w)\*([^*\n]+)\*(?!\w)")

_SHA = r"(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}"
_RE_PAREN_SHA = re.compile(rf"\s*\(\s*{_SHA}(?:\s*,\s*{_SHA})*\s*\)")
_RE_COMMIT_SHA = re.compile(rf"\b(Committed|committed|commit)\s+{_SHA}\b")
_RE_PREP_SHA = re.compile(rf"\s+(?:as|in|at)\s+{_SHA}\b")
_RE_LEAD_SHA = re.compile(rf"(?m)^{_SHA}\s*\(([^)]+)\)")
_RE_BARE_SHA = re.compile(rf"\b{_SHA}\b")

_RE_BARE_HTTPS = re.compile(r"\bhttps://(?=\s|$|[.,;)])")
_RE_BARE_HTTP = re.compile(r"\bhttp://(?=\s|$|[.,;)])")
_RE_URL = re.compile(r"https?://[^\s)\"']+")
_RE_URL_HOST = re.compile(r"https?://([^/:]+)(?::(\d+))?")
_RE_LOCALHOST_PORT = re.compile(r"\b127\.0\.0\.1:(\d+)\b")
_RE_LOCALHOST = re.compile(r"\b127\.0\.0\.1\b")

_RE_GH_REPO_PR = re.compile(r"\b([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)#(\d+)\b")
_RE_PR_NUM = re.compile(r"\bPR\s*#(\d+)\b")
_RE_WORD_PR = re.compile(r"\b([A-Za-z0-9_-]+)\s+#(\d+)\b")

_RE_WIN_PATH = re.compile(r"%[A-Z_]+%\\[^\s),;\"']+|[A-Za-z]:\\[^\s),;\"']+")
_RE_BRANCH = re.compile(r"\b(feat|fix|chore|docs|refactor|origin)/([A-Za-z0-9_.-]+)\b")
_RE_UNIX_PATH = re.compile(
    r"(?:~|\.{1,2})?/(?:[A-Za-z0-9_.@-]+/)+[A-Za-z0-9_.@#-]*|"
    r"~/[A-Za-z0-9_.@-]+|"
    r"(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8}(?:#L\d+(?:-L\d+)?)?"
)
_RE_LINE_ANCHOR = re.compile(r"#L\d+(?:-L\d+)?$")
_RE_FILENAME = re.compile(r"^([A-Za-z0-9_.-]+)\.([A-Za-z0-9]+)$")

_RE_SPECIAL_TAG_WORD = re.compile(r"<\|([^|]+)\|>(?=\s+\w*\s*tags?\b)", re.IGNORECASE)
_RE_SPECIAL_TAG = re.compile(r"<\|([^|]+)\|>")
_RE_PLACEHOLDER = re.compile(r"<([a-zA-Z][a-zA-Z0-9_.-]*)(?:\.\.\.)?>")

_RE_RULE_RANGE = re.compile(r"\[([A-Z]{2,4})-(\d+)\]\s*[–-]\s*\[([A-Z]{2,4})-(\d+)\]")
_RE_RULE_ID = re.compile(r"\[([A-Z]{2,4})-(\d+)\]")
_RE_SEC_RANGE = re.compile(r"§\s*(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)")
_RE_SEC = re.compile(r"§\s*(\d+(?:\.\d+)?)")
_RE_CVE = re.compile(r"\bCVE-(\d{4})-(\d{4,7})\b")
_RE_ARXIV = re.compile(r"\b(\d{4})\.(\d{4,5})\b")
_RE_SCI = re.compile(r"(\d+(?:\.\d+)?)\s*[×x]\s*10\^(\d+)")
_RE_MINUS = re.compile(r"\u2212(\d+(?:\.\d+)?)")
_RE_RANGE_X = re.compile(r"(\d+(?:\.\d+)?)\s*–\s*(\d+(?:\.\d+)?)\s*×")
_RE_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*–\s*(\d+(?:\.\d+)?)")
_RE_TIMES = re.compile(r"(\d+(?:\.\d+)?)\s*×")

_RE_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
_RE_TIME = re.compile(r"\b(\d{1,2}):(\d{2})(?:\s*(AM|PM))?(?:\s*(PT|PST|PDT|ET|EST|EDT|CT|MT|UTC|GMT))?\b")
_RE_PORT = re.compile(r"\bport\s+(\d{2,5})\b")
_RE_SIZE_RATIO = re.compile(r"(\d[\d,\.]*)\s*(MiB|GiB|MB|GB)\s*/\s*(\d[\d,\.]*)\s*(MiB|GiB|MB|GB)")
_RE_INT_RATIO = re.compile(r"(?<![\d/])\b(\d[\d,]*)\s*/\s*(\d[\d,]*)\b(?![\d/])")
_RE_PCT_ZERO = re.compile(r"\b(\d+)\.00%")
_RE_PCT = re.compile(r"\b(\d+(?:\.\d+)?)%")
_RE_BETA = re.compile(r"\b(\d+(?:\.\d+)+)-beta\.?(\d+)\b")
_RE_ALPHA = re.compile(r"\b(\d+(?:\.\d+)+)-alpha\.?(\d+)\b")
_RE_RC = re.compile(r"\b(\d+(?:\.\d+)+)-rc\.?(\d+)\b")
_RE_SEMVER = re.compile(r"\bv(\d+\.\d+(?:\.\d+)?)\b")
_RE_UNICODE = re.compile(r"\\u([0-9a-fA-F]{4})\b")
_RE_HEX = re.compile(r"\b0x([0-9a-fA-F]{2,})\b")
_RE_MODE_OCT = re.compile(r"\bmode\s+(0[0-7]{3})\b")
_RE_OCT = re.compile(r"\b(0[0-7]{3})\b")
_RE_HTTP_CLASS = re.compile(r"\b([45])xx\b")

_IDIOMS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pat), rep)
    for pat, rep in (
        (r"\bNode\.js\b", "Node J S"),
        (r"\bllama\.cpp\b", "llama dot C P P"),
        (r"\bKokoro-82M\b", "Kokoro 82 million"),
        (r"\bQ8_0\b|\bq8_0\b", "Q 8"),
        (r"\bQ4_K_M\b|\bq4_k_m\b", "Q 4 K M"),
        (r"\b(\d+(?:\.\d+)?)B\b", r"\1 billion"),
        (r"\b(\d+(?:\.\d+)?)M\b", r"\1 million"),
        (r"\b(\d+(?:\.\d+)?)k\b", r"\1 thousand"),
        (r"\b(\d+(?:\.\d+)?)\s*tok/s\b", r"\1 tokens per second"),
        (r"\b(\d[\d,\.]*)\s*(?:MiB|MB)\b", r"\1 megabytes"),
        (r"\b(\d[\d,\.]*)\s*(?:GiB|GB)\b", r"\1 gigabytes"),
        (r"\b(\d+(?:\.\d+)?)\s*ms\b", r"\1 milliseconds"),
        (r"\b(\d+(?:\.\d+)?)\s*W\b", r"\1 watts"),
        (r"\b(\d+(?:\.\d+)?)s\b", r"\1 seconds"),
        (r"\b(\d+)\+", r"\1 plus"),
        (r"~(\d)", r"about \1"),
        (r"!=", " is not equal to "),
        (r"==", " equals "),
        (r"\bsystemd\b", "system D"),
        (r"\bJSON-RPC\b", "Jason R P C"),
        (r"\bUTF-8\b", "U T F 8"),
        (r"\bAT-SPI\b", "A T S P I"),
        (r"\bD-Bus\b", "D bus"),
        (r"\bx86_64\b", "x 86 64"),
        (r"\bstdio\b", "standard I O"),
        (r"\bpnpm\b", "P N P M"),
        (r"\bnpm\b", "N P M"),
    )
)

_RE_SERVICE = re.compile(r"\b([a-z0-9-]+)\.service\b")
_RE_STANDALONE_FILE = re.compile(rf"\b([A-Za-z0-9_.-]+\.(?:{'|'.join(_EXT_SPOKEN.keys())}))\b")
_RE_CLI_FLAG = re.compile(r"(?<!\w)--([a-zA-Z][a-zA-Z0-9-]*)")

_RE_BRANDS = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_PRESERVE_BRANDS, key=len, reverse=True)) + r")\b"
)
_RE_CAMEL = re.compile(
    r"\b(?:[a-z]+[A-Z][a-zA-Z0-9]*|"
    r"[A-Z][a-z]+[A-Z][a-zA-Z0-9]*|"
    r"[A-Z]{2,}[a-z]{2,}[a-zA-Z0-9]*)\b"
)
_RE_CAMEL_LOWER = re.compile(r"([a-z0-9])([A-Z])")
_RE_CAMEL_UPPER = re.compile(r"([A-Z]+)([A-Z][a-z])")
_RE_SNAKE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9]*(?:_[a-zA-Z0-9]+)+)\b")

_RE_SLASH_PAIR = re.compile(r"\b([A-Za-z]{2,})/([A-Za-z]{2,})\b")
_RE_QUOTED_TOKEN = re.compile(r'"([A-Za-z0-9_.-]+)"')
_RE_VS = re.compile(r"\bvs\.?\b")
_RE_ACRONYMS = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in sorted(_SPACED_ACRONYMS, key=len, reverse=True)) + r")\b"
)
_RE_LOW_ACRONYMS = re.compile(r"\b(" + "|".join(_LOW_ACRONYMS) + r")\b")

_RE_PARENS = re.compile(r"\(([^()]{1,240})\)")
_RE_COLON_NL = re.compile(r"\s*:\s*\n+")
_RE_MULTI_SPACE = re.compile(r"\s{2,}")
_RE_SPACE_PUNCT = re.compile(r"\s+([.,;!?])")
_RE_COMMA_PUNCT = re.compile(r",\s*([.!?;:])")
_RE_MULTI_COMMA = re.compile(r",\s*,+")
_RE_MULTI_DOT = re.compile(r"\.{2,}")
_RE_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])")


def _speak_port(port: str) -> str:
    if port in _PORT_NAMES:
        return _PORT_NAMES[port]
    if len(port) == 4 and port.isdigit():
        hi, lo = port[:2], port[2:]
        return port if lo == "00" else f"{hi} {lo}"
    return port


def _speak_iso_date(m: re.Match[str]) -> str:
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if 1 <= month <= 12 and 1 <= day <= 31:
        return f"{calendar.month_name[month]} {day}, {year}"
    return m.group(0)


def _speak_time(m: re.Match[str]) -> str:
    hh, mm = int(m.group(1)), int(m.group(2))
    ampm, tz = m.group(3), m.group(4)
    if hh > 23 or mm > 59:
        return m.group(0)
    if ampm:
        h12, suffix = hh, ampm
    else:
        suffix = "AM" if hh < 12 else "PM"
        h12 = hh % 12 or 12
    if mm == 0:
        base = f"{h12} {suffix}"
    elif mm < 10:
        base = f"{h12} oh {mm} {suffix}"
    else:
        base = f"{h12} {mm} {suffix}"
    return f"{base} {_TZ_SPOKEN.get(tz, tz)}" if tz else base


def _speak_table(m: re.Match[str]) -> str:
    lines = [ln.strip() for ln in m.group(0).strip().splitlines() if ln.strip()]
    rows: list[list[str]] = []
    for ln in lines:
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if all(_RE_TABLE_SEP.fullmatch(c.replace(" ", "")) for c in cells if c != ""):
            continue
        rows.append(cells)
    if len(rows) < 2:
        return "\n"

    headers = [_RE_MD_EMPH_CHARS.sub("", h).strip() for h in rows[0]]
    out_lines: list[str] = []
    for row in rows[1:]:
        if not row or not any(c.strip() for c in row):
            continue
        subj = row[0].strip()
        if len(row) == 2:
            val = row[1].strip()
            h2 = headers[1] if len(headers) > 1 else ""
            if _RE_NUM_SIMPLE.fullmatch(val) and h2 and len(h2.split()) <= 2:
                out_lines.append(f"{subj}: {val} {h2.lower()}.")
            else:
                out_lines.append(f"{subj}: {val.rstrip('.')}.")
        else:
            parts: list[str] = []
            for idx in range(1, len(row)):
                val = row[idx].strip()
                if not val or val in ("—", "-", "N/A"):
                    continue
                hdr = headers[idx] if idx < len(headers) else ""
                if _RE_NUM_VAL.fullmatch(val) and hdr and len(hdr.split()) <= 3:
                    parts.append(f"{hdr} {val}")
                elif hdr and len(val) < 28 and not val.endswith("."):
                    parts.append(f"{hdr}: {val}")
                else:
                    parts.append(val.rstrip("."))
            out_lines.append(f"{subj}: {'; '.join(parts)}." if parts else f"{subj}.")
    return "\n" + "\n".join(out_lines) + "\n"


def _url_to_speech(m: re.Match[str]) -> str:
    url = m.group(0).rstrip(".,);:")
    trail = m.group(0)[len(url) :]
    host_m = _RE_URL_HOST.search(url)
    if not host_m:
        return "the link" + trail
    host_full, port = host_m.group(1), host_m.group(2)
    if host_full in ("127.0.0.1", "localhost"):
        host = "localhost"
    else:
        parts = host_full.split(".")
        host = parts[0] if parts[0] != "www" else (parts[1] if len(parts) > 1 else host_full)
        host = host.replace("-", " ")
    return f"{host} on port {_speak_port(port)}{trail}" if port else f"{host}{trail}"


def _filename_to_speech(name: str) -> str:
    low = name.lower()
    if low == "readme.md":
        return "readme"
    if low == "agents.md":
        return "agents markdown"
    if low == "skill.md":
        return "skill markdown"
    m = _RE_FILENAME.match(name)
    if not m:
        return name.replace("-", " ").replace("_", " ")
    stem, ext = m.group(1), m.group(2).lower()
    if ext in _EXT_SPOKEN:
        stem_clean = stem.replace(".", " ").replace("-", " ").replace("_", " ")
        return f"{stem_clean} {_EXT_SPOKEN[ext]}"
    return name


def _unix_path_to_speech(m: re.Match[str]) -> str:
    full = m.group(0)
    raw = full.rstrip(".,;:!?")
    trail = full[len(raw) :]
    parts = [p for p in raw.split("/") if p and p not in (".", "..", "~")]
    if not parts:
        return ("home directory" if raw.startswith("~") else raw) + trail
    if len(parts) >= 3 and parts[0] == "home":
        parts = parts[2:]
    leaf = _RE_LINE_ANCHOR.sub("", parts[-1])
    if len(parts) >= 2 and leaf.lower() in ("skill.md", "readme.md", "index.ts", "index.js", "config", "config.toml"):
        parent = parts[-2].lstrip(".")
        stem = leaf.split(".")[0].lower()
        return f"{parent} config{trail}" if stem == "config" else f"the {parent} {stem} file{trail}"
    return _filename_to_speech(leaf) + trail


def _win_path_to_speech(m: re.Match[str]) -> str:
    raw = m.group(0)
    for k, v in (
        ("%LOCALAPPDATA%", "local app data"),
        ("%USERPROFILE%", "user profile"),
        ("%APPDATA%", "app data"),
        ("%TEMP%", "temp"),
    ):
        raw = raw.replace(k, v)
    parts = [p for p in raw.split("\\") if p]
    if len(parts) >= 2:
        return f"{parts[0]} {_filename_to_speech(parts[-1])}"
    return _filename_to_speech(parts[0]) if parts else raw


def _split_camel(token: str) -> str:
    if token in _PRESERVE_BRANDS:
        return _PRESERVE_BRANDS[token]
    s = _RE_CAMEL_LOWER.sub(r"\1 \2", token)
    return _RE_CAMEL_UPPER.sub(r"\1 \2", s)


def _speak_cve(m: re.Match[str]) -> str:
    year, num = m.group(1), m.group(2)
    if len(num) == 6:
        grouped = f"{num[:2]} {num[2:4]} {num[4:]}"
    elif len(num) in (4, 5):
        grouped = f"{num[:2]} {num[2:]}"
    else:
        grouped = " ".join(num)
    return f"C V E {year}, {grouped}"


def _code_block_cue(m: re.Match[str]) -> str:
    label = _LANG_MAP.get((m.group(1) or "").strip().lower(), "")
    return f"\nSee the {label} code block in chat.\n" if label else "\nSee the code block in chat.\n"


def to_speakable_lines(text: str) -> list[str]:
    """Convert raw agent text into clean spoken sentences, one item per sentence."""
    if not text or not text.strip():
        return []
    s = text.replace("\r\n", "\n")

    # 1. Smart typography & horizontal rules.
    s = s.replace("\u2019", "'").replace("\u2018", "'")
    s = s.replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2026", "...")
    s = _RE_HR.sub("", s)

    # 2. Code blocks & Markdown tables.
    if "```" in s:
        s = _RE_CODE_BLOCK.sub(_code_block_cue, s)
    if "|" in s:
        s = _RE_TABLE.sub(_speak_table, s)

    # 3. Media embeds, links, blockquotes, headings, lists, emphasis.
    if "[" in s:
        s = _RE_IMAGE.sub("", s)
        s = _RE_LINK.sub(r"\1", s)
    s = _RE_BLOCKQUOTE.sub("", s)
    s = _RE_HEADING.sub(lambda m: m.group(1).rstrip(".") + ".", s)
    s = _RE_BULLET.sub("", s)
    s = _RE_NUMLIST.sub("", s)
    s = s.replace("`", "")
    if "*" in s:
        s = _RE_BOLD.sub(r"\1", s)
        s = _RE_ITALIC.sub(r"\1", s)

    # 4. Drop noisy git SHAs.
    s = _RE_PAREN_SHA.sub("", s)
    s = _RE_COMMIT_SHA.sub(r"\1", s)
    s = _RE_PREP_SHA.sub("", s)
    s = _RE_LEAD_SHA.sub(r"\1", s)
    s = _RE_BARE_SHA.sub("the commit", s)

    # 5. URLs and localhost.
    if "http" in s:
        s = _RE_BARE_HTTPS.sub("H T T P S", s)
        s = _RE_BARE_HTTP.sub("H T T P", s)
        s = _RE_URL.sub(_url_to_speech, s)
    if "127.0.0.1" in s:
        s = _RE_LOCALHOST_PORT.sub(lambda m: f"localhost port {_speak_port(m.group(1))}", s)
        s = _RE_LOCALHOST.sub("localhost", s)

    # 6. GitHub PR references, paths, and branches.
    if "#" in s:
        s = _RE_GH_REPO_PR.sub(lambda m: f"{m.group(2).replace('-', ' ')} pull request {m.group(3)}", s)
        s = _RE_PR_NUM.sub(r"pull request \1", s)
        s = _RE_WORD_PR.sub(
            lambda m: (
                f"{m.group(1).replace('-', ' ')} pull request {m.group(2)}"
                if m.group(1).lower() != "step"
                else m.group(0)
            ),
            s,
        )
    if "\\" in s:
        s = _RE_WIN_PATH.sub(_win_path_to_speech, s)
    if "/" in s:
        s = _RE_BRANCH.sub(lambda m: f"{_BRANCH_MAP[m.group(1)]} {m.group(2).replace('-', ' ').replace('_', ' ')}", s)
        s = _RE_UNIX_PATH.sub(_unix_path_to_speech, s)

    # 7. Angle brackets, rule IDs, sections, CVEs, arXiv, math.
    if "<" in s:
        s = _RE_SPECIAL_TAG_WORD.sub(r"\1", s)
        s = _RE_SPECIAL_TAG.sub(r"\1 tag", s)
        s = _RE_PLACEHOLDER.sub(lambda m: m.group(1).replace("-", " ").replace("_", " "), s)
    if "[" in s:
        s = _RE_RULE_RANGE.sub(
            lambda m: f"{' '.join(m.group(1))} {m.group(2)} to {' '.join(m.group(3))} {m.group(4)}", s
        )
        s = _RE_RULE_ID.sub(lambda m: f"{' '.join(m.group(1))} {m.group(2)}", s)
    if "§" in s:
        s = _RE_SEC_RANGE.sub(r"sections \1 to \2", s)
        s = _RE_SEC.sub(r"section \1", s)
    if "CVE-" in s:
        s = _RE_CVE.sub(_speak_cve, s)
    s = _RE_ARXIV.sub(lambda m: f"{m.group(1)[:2]} {m.group(1)[2:]} dot {m.group(2)[:2]} {m.group(2)[2:]}", s)
    s = _RE_SCI.sub(r"\1 times 10 to the \2", s)
    s = _RE_MINUS.sub(r"minus \1", s)
    s = _RE_RANGE_X.sub(r"\1 to \2 times", s)
    s = _RE_RANGE.sub(r"\1 to \2", s)
    s = _RE_TIMES.sub(r"\1 times", s)

    # 8. Dates, times, ports, ratios, percentages, versions, hex/octal.
    s = _RE_ISO_DATE.sub(_speak_iso_date, s)
    if ":" in s:
        s = _RE_TIME.sub(_speak_time, s)
    s = _RE_PORT.sub(lambda m: f"port {_speak_port(m.group(1))}", s)
    if "/" in s:
        s = _RE_SIZE_RATIO.sub(r"\1 out of \3 \4", s)
        s = _RE_INT_RATIO.sub(r"\1 out of \2", s)
    if "%" in s:
        s = _RE_PCT_ZERO.sub(r"\1 percent", s)
        s = _RE_PCT.sub(r"\1 percent", s)
    s = _RE_BETA.sub(r"\1 beta \2", s)
    s = _RE_ALPHA.sub(r"\1 alpha \2", s)
    s = _RE_RC.sub(r"\1 release candidate \2", s)
    s = _RE_SEMVER.sub(r"version \1", s)
    if "\\u" in s:
        s = _RE_UNICODE.sub(lambda m: f"Unicode {m.group(1).upper()}", s)
    if "0x" in s:
        s = _RE_HEX.sub(lambda m: f"hex {m.group(1).upper()}", s)
    s = _RE_MODE_OCT.sub(lambda m: f"mode {' '.join(m.group(1))}", s)
    s = _RE_OCT.sub(lambda m: " ".join(m.group(1)), s)
    s = _RE_HTTP_CLASS.sub(r"\1 hundred", s)

    # 9. Technical idioms, standalone files, flags.
    for pat, rep in _IDIOMS:
        s = pat.sub(rep, s)
    s = _RE_SERVICE.sub(lambda m: m.group(1).replace("-", " ") + " service", s)
    s = _RE_STANDALONE_FILE.sub(lambda m: _filename_to_speech(m.group(1)), s)
    if "--" in s:
        s = _RE_CLI_FLAG.sub(lambda m: "dash dash " + m.group(1).replace("-", " "), s)

    # 10. Brands, camelCase/snake_case, slash pairs, acronyms.
    s = _RE_BRANDS.sub(lambda m: _PRESERVE_BRANDS[m.group(0)], s)
    s = _RE_CAMEL.sub(lambda m: _split_camel(m.group(0)), s)
    if "_" in s:
        s = _RE_SNAKE.sub(lambda m: m.group(1).replace("_", " "), s)
    if "/" in s:
        s = _RE_SLASH_PAIR.sub(r"\1 or \2", s)
    if '"' in s:
        s = _RE_QUOTED_TOKEN.sub(r"\1", s)
    s = _RE_VS.sub("versus", s)
    s = _RE_ACRONYMS.sub(lambda m: _SPACED_ACRONYMS[m.group(0)], s)
    s = _RE_LOW_ACRONYMS.sub(lambda m: _LOW_ACRONYMS[m.group(0)], s)

    # 11. Punctuation smoothing and sentence splitting.
    s = s.replace("\u2014", ", ").replace("\u2013", " to ").replace("→", ", then ")
    if "(" in s:
        s = _RE_PARENS.sub(r", \1,", s)
    s = _RE_COLON_NL.sub(". ", s)

    sentences: list[str] = []
    for raw_ln in s.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        ln = _RE_MULTI_SPACE.sub(" ", ln)
        ln = _RE_SPACE_PUNCT.sub(r"\1", ln)
        ln = _RE_COMMA_PUNCT.sub(r"\1", ln)
        ln = _RE_MULTI_COMMA.sub(",", ln)
        ln = _RE_MULTI_DOT.sub(".", ln)
        ln = ln.strip(" ,;")
        if not ln:
            continue
        for part in _RE_SENT_SPLIT.split(ln):
            p = part.strip(" ,;")
            if not p:
                continue
            if p[-1] not in ".!?":
                p += "."
            sentences.append(p)
    return sentences
