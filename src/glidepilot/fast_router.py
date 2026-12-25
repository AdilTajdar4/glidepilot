"""Whole-command matching. Only fixed launch targets and encoded queries reach ShellExecute."""

from __future__ import annotations

import ctypes
import os
import re
from dataclasses import dataclass
from urllib.parse import quote_plus

from glidepilot.platform.win32 import Win32Input, load_user32

YOUTUBE = "https://www.youtube.com/results?search_query="
GOOGLE = "https://www.google.com/search?q="


@dataclass(frozen=True)
class Command:
    kind: str
    value: str
    label: str


_APPS = {
    "chrome.exe": "Chrome|google chrome|کروم|گوگل کروم|क्रोम|क्रॉम|كروم|谷歌浏览器",
    "https://www.youtube.com/": "YouTube|you tube|یوٹیوب|یو ٹیوب|यूट्यूब|यू ट्यूब|يوتيوب|اليوتيوب",
    "https://web.whatsapp.com/": "WhatsApp Web|whatsapp|what's app|واٹس ایپ|व्हाट्सएप|واتساب",
    "whatsapp:": "WhatsApp App|whatsapp desktop|whatsapp application",
    "https://mail.google.com/": "Gmail|g mail|جی میل|जीमेल|جيميل",
    "https://chatgpt.com/": "ChatGPT|chat gpt|چیٹ جی پی ٹی|चैट जीपीटी|شات جي بي تي",
    "https://chat.deepseek.com/": "DeepSeek|deep seek|ڈیپ سیک|डीपसीक|ديب سيك",
    "notepad.exe": "Notepad|note pad|نوٹ پیڈ|नोटपैड|المفكرة|记事本",
    "calc.exe": "Calculator|کیلکولیٹر|कैलकुलेटर|الحاسبة|الآلة الحاسبة|计算器",
    "explorer.exe": "File Explorer|explorer|files|فائل ایکسپلورر|फ़ाइल एक्सप्लोरर|مستكشف الملفات",
    "vscode:": "VS Code|vscode|visual studio code|وی ایس کوڈ|वी एस कोड|في اس كود",
    "wt.exe": "Terminal|windows terminal|ٹرمینل|टर्मिनल|الطرفية",
    "ms-settings:": "Settings|windows settings|سیٹنگز|सेटिंग्स|الإعدادات|الاعدادات|设置",
    "taskmgr.exe": "Task Manager|ٹاسک مینیجر|टास्क मैनेजर|مدير المهام",
}
_CONTROLS = {
    "ctrl w": "Close tab|close this tab|tab band karo|ٹیب بند کرو|टैब बंद करो|أغلق التبويب|اغلق التبويب",
    "alt f4": "Close window|close this window|close|band karo|window band karo|بند کرو|ونڈو بند کرو|बंद करो|विंडो बंद करो|أغلق النافذة|اغلق النافذة",
    "ctrl tab": "Next tab|agla tab|اگلا ٹیب|अगला टैब|التبويب التالي",
    "ctrl shift tab": "Previous tab|pichla tab|پچھلا ٹیب|पिछला टैब|التبويب السابق",
    "ctrl t": "New tab|open new tab|open a new tab|naya tab kholo|نیا ٹیب کھولو|नया टैब खोलो|تبويب جديد",
    "win down": "Minimize|minimize window|minimize karo|چھوٹا کرو|छोटा करो|صغر النافذة",
    "win up": "Maximize|maximize window|maximize karo|بڑا کرو|बड़ा करो|كبر النافذة",
    "alt tab": "Switch window|switch windows|alt tab|window badlo|ونڈو بدلو|विंडो बदलो|بدل النافذة",
    "alt left": "Go back|back|wapas jao|peeche jao|واپس جاؤ|पीछे जाओ|ارجع|رجوع",
    "alt right": "Go forward|forward|aage jao|آگے جاؤ|आगे जाओ|تقدم",
    "f5": "Refresh|reload|refresh karo|ریفریش کرو|रिफ्रेश करो|تحديث|حدث الصفحة",
    "up": "Scroll up|upar scroll karo|oper scroll karo|اوپر سکرول کرو|اوپر اسکرول کرو|ऊपर स्क्रॉल करो|مرر لأعلى|مرر للأعلى|تمرير لأعلى",
    "down": "Scroll down|neeche scroll karo|niche scroll karo|نیچے سکرول کرو|نیچے اسکرول کرو|नीचे स्क्रॉल करो|انزل للأسفل|مرر لأسفل|مرر للأسفل|تمرير لأسفل",
    "ctrl c": "Copy|copy karo|کاپی کرو|कॉपी करो|انسخ|نسخ",
    "ctrl v": "Paste|paste karo|پیسٹ کرو|पेस्ट करो|الصق|لصق",
    "ctrl z": "Undo|undo karo|واپس کرو|पूर्ववत करें|تراجع",
    "ctrl a": "Select all|sab select karo|سب سلیکٹ کرو|सब सेलेक्ट करो|حدد الكل",
    "win printscreen": "Screenshot|take screenshot|take a screenshot|screenshot lo|اسکرین شاٹ لو|स्क्रीनशॉट लो|لقطة شاشة",
    "volumeup": "Volume up|turn up the volume|volume zyada karo|volume tez karo|volume barhao|volume badhao|والیوم بڑھاؤ|آواز بڑھاؤ|آواز تیز کرو|आवाज बढ़ाओ|वॉल्यूम बढ़ाओ|زيادة الصوت|ارفع الصوت",
    "volumedown": "Volume down|turn down the volume|volume kam karo|آواز کم کرو|والیوم کم کرو|आवाज़ कम करो|आवाज कम करो|वॉल्यूम कम करो|خفض الصوت|اخفض الصوت|خفض مستوى الصوت",
    "mute": "Mute|mute volume|unmute|mute karo|volume band karo|awaz band karo|آواز بند کرو|आवाज़ बंद करो|म्यूट करो|اكتم الصوت|كتم الصوت",
    "playpause": "Play/pause|play|pause|play pause|pause karo|روکو|रुको|إيقاف مؤقت|تشغيل",
    "lock": "Lock screen|lock computer|lock pc|screen lock karo|سکرین لاک کرو|स्क्रीन लॉक करो|اقفل الشاشة|قفل الشاشة",
}
_COMMANDS = {}
for target, names in _APPS.items():
    for alias in names.lower().split("|"):
        for template in (
            "{}",
            "open {}",
            "launch {}",
            "start {}",
            "play {}",
            "kholo {}",
            "{} kholo",
            "{} khol do",
            "{} chalao",
            "{} kholen",
            "{} کھولو",
            "{} کھول دو",
            "{} کھولیں",
            "{} چلاؤ",
            "{} چلائیں",
            "{} खोलो",
            "{} खोलें",
            "{} चलाओ",
            "افتح {}",
            "شغل {}",
            "abra {}",
            "abre {}",
            "ouvre {}",
            "öffne {}",
            "打开{}",
        ):
            _COMMANDS[template.format(alias)] = Command("open", target, names.split("|")[0])
for keys, names in _CONTROLS.items():
    for alias in names.lower().split("|"):
        _COMMANDS[alias] = Command("control", keys, names.split("|")[0])

_YT = r"(?:you ?tube|یو ?ٹیوب|यूट्यूब|يوتيوب|اليوتيوب)"
_GO = r"(?:google|گوگل|गूगल|جوجل|غوغل)"
_ON = r"(?:pe|par|پر|پہ|पर|पे)"
_SEARCHES = [
    ("play", rf"(?:play|شغل|تشغيل) (.+) (?:on|على) {_YT}"),
    ("play", rf"{_YT} {_ON} (.+) (?:chalao|play karo|چلاؤ|چلائیں|चलाओ|चलाएं)"),
    ("search", rf"{_GO} {_ON} (.+) (?:search karo|سرچ کرو|تلاش کرو|सर्च करो|खोजो)"),
    ("search", rf"(?:search(?: for)?|ابحث عن) (.+) (?:on|في|على) {_GO}"),
    ("search", rf"ابحث في {_GO} عن (.+)"),
    ("search", r"(?:search(?: for)?|google|ابحث عن|busca|cherche|suche) (.+)"),
]


def route(text: str) -> Command | None:
    raw = text.strip()
    match = re.fullmatch(
        r'(?:type|write|likho|لکھو|लिखो|اكتب) ["“](.+)["”][.!؟\u06d4।]?', raw, re.I
    )
    if match and match[1].isprintable() and not re.search('["“”]', match[1]):
        return Command("type", match[1], "Type text")
    phrase = " ".join(raw.split()).rstrip(".!?؟\u06d4।")
    phrase = re.sub(
        r"^(?:please|can you|could you|براہ کرم|कृपया|من فضلك) ", "", phrase, flags=re.I
    )
    phrase = re.sub(r" please$", "", phrase, flags=re.I)
    direct = _COMMANDS.get(phrase.lower())
    if direct:
        return direct
    if re.search(
        r"(?:[;,،]| (?:then|and then|phir|پھر|फिर|ثم|and open|and play) )", phrase, re.I
    ):
        return None
    match = re.fullmatch(r"(?:type|likho|لکھو|लिखो|اكتب) ([^\"“”]+)", raw, re.I)
    if match and match[1].isprintable():
        return Command("type", match[1], "Type text")
    for kind, pattern in _SEARCHES:
        match = re.fullmatch(pattern, phrase, re.I)
        if match:
            return Command(kind, match[1], "YouTube" if kind == "play" else "Google search")
    return None


def playback(query: str) -> str:
    """Resolve the first public result off the UI thread, with browser search as fallback."""
    try:
        import yt_dlp

        with yt_dlp.YoutubeDL(
            dict(quiet=True, extract_flat=True, socket_timeout=4, retries=0)
        ) as client:
            video = next(
                iter(client.extract_info("ytsearch1:" + query, download=False)["entries"])
            )
            if re.fullmatch(r"[\w-]{11}", video["id"]):
                return "https://www.youtube.com/watch?v=" + video["id"]
    except (ImportError, OSError, LookupError, StopIteration, TypeError, ValueError):
        pass
    except yt_dlp.utils.DownloadError:
        pass
    return YOUTUBE + quote_plus(query)


def execute(command: Command, cancel=None) -> str:
    value = command.value
    if command.kind in {"open", "search", "play"}:
        if command.kind == "search":
            value = GOOGLE + quote_plus(value)
        elif command.kind == "play":
            value = playback(value)
        if cancel is not None and cancel.is_set():
            return "Stopped"
        os.startfile(value)  # type: ignore[attr-defined]
        return "Opening · " + (
            "YouTube results" if value.startswith(YOUTUBE) else command.label
        )
    if command.kind == "control" and value in {"win down", "win up"}:
        user = load_user32()
        user.ShowWindow(user.GetForegroundWindow(), 6 if value == "win down" else 3)
    elif value == "lock" and command.kind == "control":
        if not ctypes.windll.user32.LockWorkStation():  # type: ignore[attr-defined]
            raise ctypes.WinError()  # type: ignore[attr-defined]
    else:
        keyboard = Win32Input()
        if command.kind == "type":
            keyboard.type_text(value)
        elif value in {"up", "down"}:
            keyboard.scroll(0, 5 if value == "up" else -5)
        else:
            held = []
            try:
                for key in value.split():
                    keyboard.key_down(key)
                    held.append(key)
            finally:
                for key in reversed(held):
                    keyboard.key_up(key)
    return "✓ " + command.label
