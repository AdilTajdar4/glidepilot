"""Static checks that decide which commands and scripts need the owner's approval first.

A command line can be disguised in endless ways, so this is a safety net and not a sandbox.
It prefers one question too many: a hit only means that the owner is asked.
"""

from __future__ import annotations

import ast
import re
import unicodedata
from collections.abc import Iterator

from glidepilot.safety import COMMAND, CREDENTIALS, DELETE, MESSAGE, PAYMENT

Risk = tuple[str, str]  # category, what was found

# Where a program name can stand: at the start, after a separator, or after another program
# that runs it. An optional folder in front of the name is skipped.
_AT = (
    r"(?:^|[\n;&|({`]|(?:^|\s)/[ck]\s"
    r"|\s-c(?:ommand)?\s"
    r"|\b(?:sudo|doas|xargs|exec|nohup|then|do|else|time|command|env|start|start-process|saps|call)"
    r"\s(?:\s*-{1,2}\w\S*\s)*"
    r"|(?:^|[\n;&|]\s*)\w+=\S*\s)"
    r"\s*(?:[\w~.:$/\\-]*[/\\])?"
)


def _at(names: str) -> str:
    return rf"{_AT}(?:{names})(?:\.exe|\.com)?(?![\w.-])"


_SHELL_RULES: list[tuple[str, re.Pattern[str]]] = [
    (category, re.compile(pattern))
    for category, patterns in {
        DELETE: [
            r"(?<![\w.-])rm(?:\.exe)?\s+\S+(?:\s+-\S+)*",
            _at(r"rm|del|erase|rd|ri|rmdir|clc|cli") + r"(?=\s|[;&|}]|$|/[fsqp]\b)",
            r"\bgit\s+(?:-\S+\s+)*restore\b",
            _at(r"unlink|shred|srm|truncate|trash|sdelete(?:64)?") + r"\s+\S+",
            r"\bremove-(?!variable\b|module\b|job\b|event\b|pssession\b)\w+",
            r"\bclear-(?:content|disk|recyclebin|item|itemproperty|eventlog)\b",
            r"\]::delete\b|\.delete\w*\s*\(",
            r"\bgio\s+trash\b|\bfind\b.*\s-delete\b|\brsync\b.*\s--delete",
            r"\brobocopy\b.*\s/(?:mir|purge|move)\b",
            r"\bgit\s+(?:-\S+\s+)*(?:clean|reset\s+--hard|rm|branch\s+-d)\b",
            r"\bdrop\s+(?:table|database|schema)\b|\bdelete\s+from\b",
            r"\bfs\.(?:rm|unlink|rmdir)\w*|\brimraf\b",
            _at("format") + r"(?:\s+\S+)?",
            r"\b(?:format|initialize|reset)-(?:volume|disk|physicaldisk|computer\w*)\b",
            r"\b(?:diskpart|mkfs(?:\.\w+)?|wipefs|fdisk|sfdisk|parted|diskutil\s+(?:erase|partition|apfs)\w*)\b",
            r"\bdd\b.*\bof=",
            r">\s*/dev/(?!null|stdout|stderr|tty|fd)\w+",
            r"\bcipher(?:\.exe)?\s+.*/w",
            r"\b(?:vssadmin|wbadmin|wevtutil|fsutil)(?:\.exe)?\s+(?:delete|cl|resize)\b",
        ],
        COMMAND: [
            r"\breg(?:\.exe)?\s+(?:delete|import|restore|load|unload)\b.*",
            r"\breg(?:\.exe)?\s+add\s+[\"']?(?:hklm|hkey_local_machine|hkcr|hku)\b",
            r"\b(?:set|new|rename)-item(?:property)?\b.*\b(?:hklm|hkey_local_machine)\b",
            r"\bregedit(?:\.exe)?\s+\S+",
            r"\b(?:start-process|saps)\s+-filepath\s+(?:shutdown|taskkill|format|diskpart)\b",
            _at(r"shutdown|reboot|poweroff|halt|telinit|logoff"),
            r"\binit\s+[06]\b|\b(?:restart|stop)-computer\b|\bexitwindowsex\b",
            r"\bsystemctl\s+(?:-\S+\s+)*(?:poweroff|reboot|halt|kexec|suspend|hibernate|stop|disable|mask|isolate)\b",
            r"\b(?:bcdedit|bootrec|bcdboot|mbr2gpt)\b",
            _at(r"sudo|doas|su|pkexec|runas") + r"\s",
            r"-verb\s+[\"']?runas\b",
            r"\binvoke-expression\b|(?<![\w-])iex\b",
            r"\s-e(?:nc|ncodedcommand|c)\b\s+\S+",
            r"\bbase64\b.*\s(?:-d|--decode)\b|\bfrombase64string\b",
            r"\|\s*(?:sudo\s+)?(?:/\S*/)?(?:(?:ba|z|da|k|c)?sh|python[\d.]*|perl|ruby|node|pwsh|powershell)\b",
            r"(?<!&)&\s*\(|(?<!&)&\s*\$(?!env:)\w+|\$\{?ifs\b",
            _at("eval") + r"\s",
            r":\s*\(\s*\)\s*\{",
            r"\bset-executionpolicy\b|\b(?:add|set)-mppreference\b|\bnetsh\s+.*\b(?:firewall|advfirewall|reset)\b",
            r"\b(?:disable|uninstall|install|unregister|suspend)-\w+",
            r"\b(?:new|set|stop|restart)-service\b|\bsc(?:\.exe)?\s+(?:delete|stop|create|config)\b",
            r"\b(?:new|set|enable)-local(?:user|group)\b|\badd-localgroupmember\b",
            r"\bnet1?(?:\.exe)?\s+(?:user|localgroup|stop|share)\b",
            r"\bschtasks(?:\.exe)?\s+.*/(?:create|delete|change)\b|\bregister-scheduled\w+",
            r"\bcrontab\s+-?\w|\blaunchctl\s+(?:un)?(?:load|bootout|bootstrap|remove|disable)",
            _at(r"taskkill|kill|pkill|killall") + r"\s",
            r"\bstop-process\b|\bspps\b",
            r"\b(?:chmod|chown|chgrp)\s+(?:-\w*r|--recursive)|\bchmod\s+\S*[0-7]*777\b",
            r"\b(?:icacls|cacls|takeown)(?:\.exe)?\s",
            r"\b(?:mshta|regsvr32|rundll32|msiexec|bitsadmin|certutil|wmic)(?:\.exe)?\s",
            r"\b(?:winget|choco|scoop|brew|apt|apt-get|dnf|yum|zypper|snap|flatpak|pip[\d.]*|pipx|uv|npm|pnpm|yarn|gem|cargo)(?:\.exe)?\s+(?:-\S+\s+)*(?:pip\s+)?(?:install|uninstall|remove|purge|upgrade|autoremove|i|add)\b.*",
            r"\bpacman\s+-[sru]\w*",
            r"\bosascript\b.*(?:delete|empty|shut ?down|restart|log ?out|send|keystroke|do shell script)",
            # Input sent this way would skip the checks on clicks and keys.
            r"\bsendkeys\b|\bsendinput\b|\b(?:xdotool|ydotool|wtype)\b",
        ],
        MESSAGE: [
            r"\bsend-\w*(?:mail|message)\w*|\bsendmail\b|\bsmtps?\b",
            _at(r"mail|mailx|mutt|msmtp|swaks") + r"\s",
            r"\.send(?:mail|async|message)?\s*\(",
            r"\bcurl(?:\.exe)?\b.*\s(?:-d|-f|-t|--data\S*|--form\S*|--json|--upload-file|(?:-x|--request)[\s=]*[\"']?(?:post|put|patch|delete))\b",
            r"\bwget\b.*--(?:post|method|body)",
            r"\b(?:invoke-restmethod|invoke-webrequest|irm|iwr)\b.*\s-(?:method\s+[\"']?(?:post|put|patch|delete)|body|infile|form)\b",
            r"\.(?:upload(?:file|string|data|values)|postasync|putasync)\w*",
            r"\bhooks\.slack\.com|\bapi\.telegram\.org|\bdiscord(?:app)?\.com/api/webhooks|\bapi\.twilio\.com",
            r"\bgit\s+(?:-\S+\s+)*push\b|\bgh\s+\w+\s+(?:create|comment|merge|close|delete|edit)\b",
            r"\b(?:npm|yarn|pnpm|cargo|uv|poetry)\s+publish\b|\btwine\s+upload\b",
            _at(r"scp|sftp|ftp|nc|ncat|netcat|telnet"),
        ],
        PAYMENT: [
            r"https?://\S*(?:check-?out|payment|/pay\b|/buy\b|place-?order|billing|purchase|donate)\S*",
            r"\b(?:stripe|paypal|razorpay|braintree)\b.*\b(?:charge|payment|transfer|payout|order|create|trigger)\w*",
            r"\b(?:place order|buy now|pay now|complete purchase|confirm order)\b",
        ],
        CREDENTIALS: [
            r"\.ssh[/\\](?!known_hosts|config\b)\S+|\bid_(?:rsa|ed25519|ecdsa)\b(?!\.pub)",
            r"\.aws[/\\]credentials|\.netrc\b|\.git-credentials|\.glidepilot\b|\.gnupg\b",
            r"\bsecurity\s+(?:find|dump|export|delete)-\w+|\bcmdkey\b|\bvaultcmd\b|\bmimikatz\b",
            r"\bget-credential\b|\blogin data\b|\blogins\.json\b|/etc/shadow\b|\bntds\.dit\b",
        ],
    }.items()
    for pattern in patterns
]  # fmt: skip

# Python code inside a shell command, or code that does not parse.
_PYTHON_TEXT: list[tuple[str, re.Pattern[str]]] = [
    (DELETE, re.compile(r"\brmtree\b|\bos\.(?:remove|unlink|rmdir|removedirs|truncate)\b|\.(?:unlink|rmdir)\s*\(|\bsend2trash\b")),
    (MESSAGE, re.compile(r"\bsmtplib\b|\brequests\.(?:post|put|patch|delete)\b")),
]  # fmt: skip

_INLINE_PYTHON = re.compile(
    r"\bpy(?:thon[\d.]*)?(?:\.exe)?[\"']?\s+(?:-[a-z]+\s+)*-[a-z]*c\s*([\"'])(.*?)\1",
    re.S | re.I,
)

# References in Python code, with imports resolved to the full name.
_PYTHON_RULES: list[tuple[str, re.Pattern[str]]] = [
    (category, re.compile(pattern))
    for category, pattern in {
        DELETE: (
            r"(?:^|\.)(?:rmtree|unlink|rmdir|removedirs|Delete\w*|deleteFile)$"
            r"|^(?:os|posix|nt)\.(?:remove|truncate|replace|ftruncate|O_TRUNC)$|^send2trash\b|^pathlib\..*\.replace$"
        ),
        MESSAGE: (
            r"^smtplib\b|^ftplib\b|^paramiko\b|^twilio\b|^pywhatkit\b|^telegram\b"
            r"|\.(?:sendmail|send_message|Send|post|put|patch)$"
            r"|^(?:requests|httpx)\.(?:delete|request)$"
        ),
        COMMAND: (
            r"^(?:(?:builtins\.)?(?:eval|exec|compile|__import__)|importlib\.import_module|runpy\.\w+)$"
            r"|^os\.(?:kill|killpg|chown|setuid|abort)$|\.kill$"
            r"|^winreg\.(?:Delete|Set|Create|Load)\w*$|^ctypes\b"
            r"|^(?:pyautogui|pynput|pywinauto|keyboard|mouse|uiautomation|pydirectinput)\b"
        ),
        PAYMENT: r"^(?:stripe|paypalrestsdk|braintree|razorpay)\b",
        CREDENTIALS: r"^(?:keyring|browser_cookie3|win32crypt)\b",
    }.items()
]
_LAUNCHES = re.compile(
    r"^subprocess\b|^os\.(?:system|popen|startfile|exec\w+|spawn\w+|posix_spawn\w*)$"
    r"|^asyncio\.create_subprocess_\w+$|^pty\.spawn$|\.(?:Run|ShellExecute|Exec)$"
)
_GUARDED_MODULES = frozenset({"os", "shutil", "subprocess", "builtins", "posix", "nt"})


def _variants(text: str) -> set[str]:
    """The text itself, and without the quotes and escapes that can split a word."""
    folded = unicodedata.normalize("NFKC", text).lower()
    folded = "".join(c for c in folded if unicodedata.category(c) != "Cf")
    folded = re.sub(r"[`^\\]\r?\n", "", folded).replace("\r", "\n")
    folded = re.sub(r"[^\S\n]+", " ", folded)
    # cmd accepts a quoted command immediately after /c or /k.
    folded = re.sub(r'(/[ck])(?=")', r"\1 ", folded)
    unquoted = re.sub(r"[`^\"']", "", folded)
    return {folded, unquoted, re.sub(r"\\(?=[a-z])", "", unquoted)}


def _matches(text: str, rules: list[tuple[str, re.Pattern[str]]]) -> Iterator[Risk]:
    variants = sorted(_variants(text), key=len, reverse=True)
    for category, pattern in rules:
        for variant in variants:
            match = pattern.search(variant)
            if match:
                yield category, " ".join(match.group().strip(" \n;&|({`").split())[:80]
                break


def shell_risks(command: str) -> list[Risk]:
    found = [*_matches(command, _SHELL_RULES), *_matches(command, _PYTHON_TEXT)]
    for inline in _INLINE_PYTHON.finditer(command):
        try:
            found += _code_risks(ast.parse(inline[2]))
        except (SyntaxError, ValueError, RecursionError):
            continue
    return _unique(found)


def python_risks(code: str) -> list[Risk]:
    try:
        return _unique(_code_risks(ast.parse(code)))
    except RecursionError:
        return [(COMMAND, "code nested too deeply to check")]
    except (SyntaxError, ValueError):
        # Python will refuse to run it too, but the answer should not depend on that.
        return _unique([*_matches(code, _PYTHON_TEXT), *_matches(code, _SHELL_RULES)])


def _unique(found: list[Risk]) -> list[Risk]:
    """One example per category is enough to explain a question."""
    return list(dict(reversed(found)).items())[::-1]


def _code_risks(tree: ast.AST) -> list[Risk]:
    aliases: dict[str, str] = {}
    imported: list[str] = []
    found: list[Risk] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                imported.append(name.name)
                top = name.name.split(".")[0]
                aliases[name.asname or top] = name.name if name.asname else top
        elif isinstance(node, ast.ImportFrom):
            for name in node.names:
                full = f"{node.module or ''}.{name.name}"
                if name.name == "*" and node.module in _GUARDED_MODULES:
                    found.append((COMMAND, full))
                imported.append(full)
                aliases[name.asname or name.name] = full

    names = list(imported)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Name)):
            names.append(_dotted(node, aliases))
        elif isinstance(node, ast.Call):
            called = _dotted(node.func, aliases)
            if called == "getattr" and node.args:
                owner = _dotted(node.args[0], aliases)
                if owner in _GUARDED_MODULES:
                    found.append((COMMAND, f"getattr({owner}, ...)"))
            if called.endswith(("urlopen", "request.Request")) and (
                len(node.args) > 1 or any(k.arg in ("data", "method") for k in node.keywords)
            ):
                found.append((MESSAGE, called))
    for used in names:
        found += [(category, used) for category, rule in _PYTHON_RULES if rule.search(used)]

    # Strings are only commands when something can run them. Prose may say "delete".
    launches = any(_LAUNCHES.search(used) for used in names)
    rules = [
        rule for rule in _SHELL_RULES if launches or rule[0] in (PAYMENT, CREDENTIALS)
    ]  # fmt: skip
    for node in ast.walk(tree):
        text = _literal(node)
        if text:
            found += _matches(text, rules)
    return found


def _dotted(node: ast.AST, aliases: dict[str, str]) -> str:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value, aliases)}.{node.attr}"
    if isinstance(node, ast.Call):
        return f"{_dotted(node.func, aliases)}()"
    return "?"


def _literal(node: ast.AST) -> str | None:
    """Text written in the code. Parts known only at run time become an "x"."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(_literal(part) or "x" for part in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left), _literal(node.right)
        return None if left is None and right is None else (left or "x") + (right or "x")
    if isinstance(node, (ast.List, ast.Tuple)):
        parts = [_literal(item) for item in node.elts]
        return " ".join(part or "x" for part in parts) if any(parts) else None
    return None


def is_risky_command(command: str, kind: str = "shell") -> bool:
    """Whether a ``shell`` command or ``python`` code needs approval before it runs."""
    return bool(python_risks(command) if kind == "python" else shell_risks(command))
