"""Whole-command matching. Only fixed launch targets and encoded queries reach ShellExecute."""

from __future__ import annotations

import ctypes
import os
import re
import sys
import unicodedata
import webbrowser
from ctypes import wintypes
from dataclasses import dataclass
from urllib.parse import quote_plus

from glidepilot.platform.base import PlatformError
from glidepilot.platform.win32 import Win32Input, load_user32

YOUTUBE = "https://www.youtube.com/results?search_query="
GOOGLE = "https://www.google.com/search?q="


@dataclass(frozen=True)
class Command:
    kind: str
    value: str
    label: str


# Speech engines and keyboards spell the same word with different code points: Arabic or
# Urdu yeh, kaf and heh, optional vowel marks and hamza, Hindi letters with or without nukta.
_LETTERS = str.maketrans("يىكهةۃ’‘", "ییکہہہ''")
_IGNORED = frozenset("\u0640\u093c")  # tatweel, nukta
_JOINERS = "\u200c\u200d\u200e\u200f"  # invisible, but normal in Urdu, Hindi and emoji


def _fold(text: str) -> tuple[str, list[int]]:
    """Return comparable text and, for each of its characters, the index it came from."""
    folded: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        for part in unicodedata.normalize("NFD", char.lower()):
            if (
                part in _IGNORED
                or (part == "\u0307" and folded and folded[-1] == "i")  # Turkish İ
                or "\u064b" <= part <= "\u065f"
                or part == "\u0670"
                or unicodedata.category(part) == "Cf"
            ):
                continue
            folded.append(part.translate(_LETTERS))
            origin.append(index)
    return "".join(folded), origin


# Polite and spoken endings, reduced to the one form that the tables below use.
_ENDINGS = [
    (re.compile(rf"(?:^|(?<= ))(?:{_fold(forms)[0]})$"), _fold(verb)[0])
    for verb, forms in {
        "karo": "kar ?do|kr ?do|kro|kar ?dein|kar ?den|karein|karen|kariye|kijiye|kar dijiye",
        "kholo": "khol ?do|khol dein|khol den|kholen|kholein|kholiye|khol dijiye",
        "chalao": "chala ?do|chala dein|chala den|chalaen|chalayen|chalaiye|laga ?do|lagao",
        "barhao": "barha ?do|barha dein|barhaen|badhao|badha ?do|badhaiye",
        "کرو": "کر ?دو|کر ?دیں|کریں|کیجیے|کیجئے|کر دیجیے",
        "کھولو": "کھول ?دو|کھول ?دیں|کھولیں|کھولیے|کھول دیجیے|کھلو",
        "چلاؤ": "چلا ?دو|چلا ?دیں|چلائیں|چلائیے|لگا ?دو|لگاؤ",
        "بڑھاؤ": "بڑھا ?دو|بڑھا ?دیں|بڑھائیں",
        "करो": "कर ?दो|कर ?दें|करें|कीजिए|कीजिये|कर दीजिए",
        "खोलो": "खोल ?दो|खोल ?दें|खोलें|खोलिए|खोलिये|खोल दीजिए",
        "चलाओ": "चला ?दो|चला ?दें|चलाएं|चलाएँ|चलाइए|लगा ?दो|लगाओ",
        "बढ़ाओ": "बढ़ा ?दो|बढ़ा ?दें|बढ़ाएं|बढ़ाइए",
    }.items()
]


def _canonical(folded: str) -> str:
    for pattern, verb in _ENDINGS:
        folded, count = pattern.subn(verb, folded)
        if count:
            break
    return folded


_PUNCTUATION = " .!?…،,;؟\u06d4।॥。，！？¿¡"
_COURTESY = r"lütfen|por favor|s'il te plaît|s'il vous plaît|bitte|пожалуйста"
_POLITE = re.compile(
    _fold(
        r"(?:please|plz|can you|could you|zara|meherbani karke|براہ کرم|براہ مہربانی|ذرا"
        rf"|{_COURTESY}|कृपया|ज़रा|من فضلك|لو سمحت)[,،]? +"
    )[0]
)
_POLITE_END = re.compile(
    _fold(rf"[,،]? +(?:{_COURTESY}|please|plz|پلیز|प्लीज़|من فضلك|لو سمحت)")[0] + "$"
)


_APPS = {
    "https://www.google.com/": "Google|гугл|谷歌|گوگل|गूगल|جوجل|غوغل",
    "https://maps.google.com/": "Google Maps|گوگل میپس|गूगल मैप्स|خرائط جوجل",
    "chrome.exe": "Chrome|google chrome|хром|гугл хром|کروم|گوگل کروم|क्रोम|क्रॉम|كروم|谷歌浏览器",
    "https://www.youtube.com/": "YouTube|you tube|ютуб|ютюб|یوٹیوب|یو ٹیوب|यूट्यूब|यू ट्यूब|يوتيوب|اليوتيوب",
    "https://web.whatsapp.com/": "WhatsApp Web|whatsapp|what's app|واٹس ایپ|व्हाट्सएप|واتساب|واٹس ایپ ویب|व्हाट्सऐप|वॉट्सऐप|واتس اب|واتس آب",
    "whatsapp:": "WhatsApp App|whatsapp desktop|whatsapp application",
    "https://mail.google.com/": "Gmail|g mail|جی میل|जीमेल|جيميل",
    "https://chatgpt.com/": "ChatGPT|chat gpt|چیٹ جی پی ٹی|चैट जीपीटी|شات جي بي تي",
    "https://chat.deepseek.com/": "DeepSeek|deep seek|ڈیپ سیک|डीपसीक|ديب سيك",
    "notepad.exe": "Notepad|not defteri|bloc de notas|bloco de notas|bloc-notes|Editor|блокнот|note pad|نوٹ پیڈ|नोटपैड|المفكرة|记事本",
    "calc.exe": "Calculator|hesap makinesi|calculadora|calculatrice|Taschenrechner|калькулятор|کیلکولیٹر|कैलकुलेटर|الحاسبة|الآلة الحاسبة|计算器",
    "explorer.exe": "File Explorer|explorer|files|فائل ایکسپلورر|फ़ाइल एक्सप्लोरर|مستكشف الملفات|file manager",
    "vscode:": "VS Code|vscode|visual studio code|وی ایس کوڈ|वी एस कोड|في اس كود",
    "wt.exe": "Terminal|windows terminal|ٹرمینل|टर्मिनल|الطرفية",
    "ms-settings:": "Settings|ayarlar|ayarları|configuración|configurações|paramètres|Einstellungen|настройки|windows settings|سیٹنگز|सेटिंग्स|الإعدادات|الاعدادات|设置|setting|سیٹنگ|सेटिंग",
    "taskmgr.exe": "Task Manager|ٹاسک مینیجر|टास्क मैनेजर|مدير المهام",
}
_CONTROLS = {
    "ctrl w": "Close tab|close this tab|tab band karo|ٹیب بند کرو|टैब बंद करो|أغلق التبويب|اغلق التبويب|tab close karo|ٹیب کلوز کرو",
    "alt f4": "Close window|close this window|close|band karo|window band karo|بند کرو|ونڈو بند کرو|बंद करो|विंडो बंद करो|أغلق النافذة|اغلق النافذة|close karo",
    "ctrl tab": "Next tab|agla tab|اگلا ٹیب|अगला टैब|التبويب التالي",
    "ctrl shift tab": "Previous tab|pichla tab|پچھلا ٹیب|पिछला टैब|التبويب السابق",
    "ctrl t": "New tab|open new tab|open a new tab|naya tab kholo|نیا ٹیب کھولو|नया टैब खोलो|تبويب جديد",
    "win down": "Minimize|minimize window|minimize karo|چھوٹا کرو|छोटा करो|صغر النافذة|ونڈو چھوٹی کرو|منیمائز کرو|मिनिमाइज करो",
    "win up": "Maximize|maximize window|maximize karo|بڑا کرو|बड़ा करो|كبر النافذة|ونڈو بڑی کرو|میکسیمائز کرو|मैक्सिमाइज करो",
    "alt tab": "Switch window|switch windows|alt tab|window badlo|ونڈو بدلو|विंडो बदलो|بدل النافذة",
    "alt left": "Go back|back|wapas jao|peeche jao|واپس جاؤ|पीछे जाओ|ارجع|رجوع",
    "alt right": "Go forward|forward|aage jao|آگے جاؤ|आगे जाओ|تقدم",
    "f5": "Refresh|reload|refresh karo|ریفریش کرو|रिफ्रेश करो|تحديث|حدث الصفحة|refresh page|reload page|page refresh karo|پیج ریفریش کرو",
    "up": "Scroll up|upar scroll karo|oper scroll karo|اوپر سکرول کرو|اوپر اسکرول کرو|ऊपर स्क्रॉल करो|مرر لأعلى|مرر للأعلى|تمرير لأعلى|upar karo|upar jao|page up|scroll up karo|اوپر کرو|اوپر جاؤ|ऊपर करो|ऊपर जाओ",
    "down": "Scroll down|neeche scroll karo|niche scroll karo|نیچے سکرول کرو|نیچے اسکرول کرو|नीचे स्क्रॉल करो|انزل للأسفل|مرر لأسفل|مرر للأسفل|تمرير لأسفل|neeche karo|niche karo|neeche jao|niche jao|page down|scroll down karo|scroll karo|نیچے کرو|نیچے جاؤ|नीचे करो|नीचे जाओ|اسکرول کرو|स्क्रॉल करो",
    "ctrl c": "Copy|copy karo|کاپی کرو|कॉपी करो|انسخ|نسخ",
    "ctrl v": "Paste|paste karo|پیسٹ کرو|पेस्ट करो|الصق|لصق",
    "ctrl z": "Undo|undo karo|واپس کرو|पूर्ववत करें|تراجع",
    "ctrl a": "Select all|sab select karo|سب سلیکٹ کرو|सब सेलेक्ट करो|حدد الكل",
    "win printscreen": "Screenshot|take screenshot|take a screenshot|screenshot lo|اسکرین شاٹ لو|स्क्रीनशॉट लो|لقطة شاشة|screenshot le lo|screenshot lelo|اسکرین شاٹ لے لو|سکرین شاٹ لو|स्क्रीनशॉट ले लो|خذ لقطة شاشة",
    "volumeup": "Volume up|turn up the volume|volume zyada karo|volume tez karo|volume barhao|volume badhao|والیوم بڑھاؤ|آواز بڑھاؤ|آواز تیز کرو|आवाज बढ़ाओ|वॉल्यूम बढ़ाओ|زيادة الصوت|ارفع الصوت|turn volume up|increase volume|raise volume|louder|awaz barhao|awaz zyada karo|awaz tez karo|आवाज तेज करो",
    "volumedown": "Volume down|turn down the volume|volume kam karo|آواز کم کرو|والیوم کم کرو|आवाज़ कम करो|आवाज कम करो|वॉल्यूम कम करो|خفض الصوت|اخفض الصوت|خفض مستوى الصوت|turn volume down|decrease volume|lower volume|reduce volume|quieter|awaz kam karo|awaz halki karo",
    "mute": "Mute|mute volume|unmute|mute karo|volume band karo|awaz band karo|آواز بند کرو|आवाज़ बंद करो|म्यूट करो|اكتم الصوت|كتم الصوت|unmute volume",
    "playpause": "Play/pause|play|pause|play pause|pause karo|روکو|रुको|إيقاف مؤقت|تشغيل",
    "lock": "Lock screen|lock computer|lock pc|screen lock karo|سکرین لاک کرو|स्क्रीन लॉक करो|اقفل الشاشة|قفل الشاشة|computer lock karo|pc lock karo|laptop lock karo|اسکرین لاک کرو|کمپیوٹر لاک کرو|कंप्यूटर लॉक करो",
}
_LOCALIZED_CONTROLS = {
    "volumeup": (
        "sesi aç|sesi artır|sesi yükselt|sube el volumen|aumenta el volumen|aumente o volume"
        "|aumenta o volume|monte le son|augmente le volume|augmente le son|lauter|mach lauter"
        "|Lautstärke erhöhen|сделай громче|увеличь громкость|громче|调高音量|增大音量|音量调大"
    ),
    "volumedown": (
        "sesi kıs|sesi kis|sesi azalt|baja el volumen|baixe o volume|abaixe o volume"
        "|diminua o volume|diminui o volume|baisse le son|baisse le volume|leiser|mach leiser"
        "|Lautstärke verringern|сделай тише|уменьши громкость|тише|调低音量|减小音量|音量调小"
    ),
    "mute": "sesi kapat|sessize al|silencia el sonido|silenciar|coupe le son|stummschalten|выключи звук|静音",
    "alt f4": (
        "kapat|pencereyi kapat|cierra la ventana|feche a janela|fecha a janela|ferme la fenêtre"
        "|schließe das Fenster|schließ das Fenster|Fenster schließen|закрой окно|关闭窗口|关掉窗口"
    ),
    "ctrl w": "sekmeyi kapat|cierra la pestaña|feche a guia|feche a aba|ferme l'onglet|Tab schließen|schließe den Tab|закрой вкладку|关闭标签页",
    "ctrl t": "yeni sekme|yeni sekme aç|nueva pestaña|nova guia|nova aba|nouvel onglet|neuer Tab|новая вкладка|新建标签页",
    "down": (
        "aşağı kaydır|desplázate hacia abajo|desplaza hacia abajo|baja la página|rola para baixo"
        "|role para baixo|défile vers le bas|fais défiler vers le bas|descends|nach unten scrollen"
        "|scrolle nach unten|scroll nach unten|прокрути вниз|листай вниз|向下滚动|往下滚动|下滚"
    ),
    "up": (
        "yukarı kaydır|desplázate hacia arriba|desplaza hacia arriba|sube la página|rola para cima"
        "|role para cima|défile vers le haut|fais défiler vers le haut|monte|nach oben scrollen"
        "|scrolle nach oben|scroll nach oben|прокрути вверх|листай вверх|向上滚动|往上滚动|上滚"
    ),
    "f5": "yenile|actualiza|recarga la página|atualizar|atualize|actualise|aktualisieren|обнови|刷新",
    "alt left": "geri dön|atrás|voltar|retour|zurück|назад|返回",
    "ctrl c": "kopyala|copia|copiar|copie|kopieren|скопируй|复制",
    "ctrl v": "yapıştır|pega|colar|cole|colle|einfügen|вставь|粘贴",
    "win printscreen": "ekran görüntüsü al|captura de pantalla|captura de tela|capture d'écran|Bildschirmfoto|сделай скриншот|截图",
}
for keys, aliases in _LOCALIZED_CONTROLS.items():
    _CONTROLS[keys] += "|" + aliases

_COMMANDS: dict[str, Command] = {}
_TEMPLATES = (
    """
{}|open {}|open up {}|launch {}|start {}|run {}|go to {}|play {}|open {} app|{} app|kholo {}
{} kholo|{} ko kholo|{} chalao|{} ko chalao|{} open karo|{} start karo|{} app kholo
{} کھولو|{} کو کھولو|{} چلاؤ|{} کو چلاؤ|{} اوپن کرو|{} ایپ کھولو
{} खोलो|{} को खोलो|{} चलाओ|{} को चलाओ|{} ओपन करो|{} ऐप खोलो
افتح {}|افتح تطبيق {}|افتح برنامج {}|شغل {}
{} aç|{}'u aç|{}'ı aç|{}'i aç|{}'ü aç|{}'yi aç|{}'yu aç|{}'yı aç
abra {}|abra o {}|abra a {}|abre {}|abre el {}|abre la {}|abre o {}
ouvre {}|ouvre la {}|ouvre les {}|ouvrez {}|öffne {}|öffne den {}|{} öffnen|starte {}
открой {}|откройте {}|запусти {}|打开{}|打开 {}|启动{}|启动 {}|请打开{}|请打开 {}
""".strip()
    .replace("\n", "|")
    .split("|")
)
for target, names in _APPS.items():
    command = Command("open", target, names.split("|")[0])
    for alias in names.split("|"):
        for template in _TEMPLATES:
            _COMMANDS[_fold(template.format(alias))[0]] = command
for keys, names in _CONTROLS.items():
    for alias in names.split("|"):
        _COMMANDS[_canonical(_fold(alias)[0])] = Command("control", keys, names.split("|")[0])

_YT = r"(?:you ?tube|یو ?ٹیوب|यू ?ट्यूब|يوتيوب|اليوتيوب)"
_GO = r"(?:google|گوگل|गूगल|جوجل|غوغل)"
_ON = r"(?:pe|par|per|pr|mein|main|me|پر|پہ|پے|میں|पर|पे|में)"
_FIND = r"(?:search karo|dhundo|dhoondo|سرچ کرو|تلاش کرو|ڈھونڈو|सर्च करो|खोजो|ढूंढो)"
# Match the provider before generic verbs so it stays out of the query.
_PROVIDER_SEARCHES = [
    (kind, pattern.format(site))
    for kind, site in (("search", "google|гугле|谷歌"), ("videos", "you ?tube|ютубе|油管"))
    for pattern in (
        r"(?:{})'?d[ae] (.+) ara",
        r"busca en (?:{}) (.+)",
        r"busca (.+) en (?:{})",
        r"(?:pesquise|pesquisa|busque) no (?:{}) (?:por )?(.+)",
        r"(?:pesquise|pesquisa|busque) (?:por )?(.+) no (?:{})",
        r"(?:cherche|recherche) sur (?:{}) (.+)",
        r"(?:cherche|recherche) (.+) sur (?:{})",
        r"suche (?:bei|auf|in) (?:{}) (?:nach )?(.+)",
        r"suche (?:nach )?(.+) (?:bei|auf|in) (?:{})",
        r"(?:найди|ищи) (?:в|на) (?:{}) (.+)",
        r"(?:найди|ищи) (.+) (?:в|на) (?:{})",
        r"(?:在|用)? *(?:{}) *搜索 *(.+)",
    )
]
for site in ("google", "youtube"):
    _COMMANDS["busca en " + site] = _COMMANDS[site]

_SEARCHES = [
    (kind, re.compile(_fold(pattern)[0]))
    for kind, pattern in (
        ("videos", rf"search (?:on )?{_YT} for (.+)"),
        ("videos", rf"(?:search(?: for)?|find|ابحث عن) (.+) (?:on|في|على) {_YT}"),
        ("videos", rf"{_YT} {_ON} (.+) {_FIND}"),
        ("videos", rf"ابحث (?:في|على) {_YT} عن (.+)"),
        ("play", rf"(?:play|شغل|تشغيل) (.+) (?:on|على|في) {_YT}"),
        ("play", rf"{_YT} {_ON} (.+) (?:chalao|play karo|چلاؤ|پلے کرو|चलाओ|प्ले करो)"),
        ("search", rf"{_GO} {_ON} (.+) {_FIND}"),
        ("search", rf"search (?:on )?{_GO} for (.+)"),
        ("search", rf"(?:search(?: for)?|ابحث عن) (.+) (?:on|في|على) {_GO}"),
        ("search", rf"ابحث (?:في|على) {_GO} عن (.+)"),
        ("play", r"you ?tube'?da (.+) çal"),
        ("play", r"(?:reproduce|toca|toque|joue|spiele) (.+) (?:en|no|sur|auf) you ?tube"),
        ("play", r"включи (.+) на (?:ютубе|youtube)"),
        ("play", r"在 *youtube *播放 *(.+)"),
        *_PROVIDER_SEARCHES,
        ("search", r"搜索 *(.+)"),
        (
            "bare",
            r"(?:search(?: for)?|google|ابحث عن|busca|pesquise|pesquisa|cherche|suche nach|suche|найди) (.+)",
        ),
    )
]
_LABELS = {"videos": "YouTube results", "play": "YouTube", "search": "Google search"}
# "google chrome band karo" is an instruction, not something to look up.
_INSTRUCTION = re.compile(
    _fold(
        rf"{_ON} .*|.* (?:açma|kapatma)|(?:.* )?(?:karo|kholo|chalao|barhao|jao|کرو|کھولو|چلاؤ|بڑھاؤ|جاؤ|करो|खोलो|चलाओ|बढ़ाओ|जाओ)"
    )[0]
)
_NEGATED = re.compile(_fold(r".* (?:mat|nahi|nahin|مت|نہ|نہیں|मत|नहीं)")[0])
_COMPOUND = re.compile(
    _fold(r"[;,،，]| (?:then|and then|phir|پھر|फिर|ثم|and open|and play) ")[0]
)
_TYPE = r"(?:type|write|likho|لکھو|ٹائپ کرو|लिखो|टाइप करो|اكتب|أكتب)"
_TYPE_LAST = r"(?:likho|type karo|لکھو|ٹائپ کرو|लिखो|टाइप करो)"
_MARK = "[.!؟\u06d4।]?"
_POLITE_TYPE = r"(?:(?:please|can you|could you|براہ کرم|कृपया|من فضلك)[,،]? )?"
_QUOTED = [
    re.compile(rf'{_POLITE_TYPE}{_TYPE}[:,]? ["“”](.+)["“”]{_MARK}', re.I),
    re.compile(rf'["“”](.+)["“”] {_TYPE_LAST}{_MARK}', re.I),
]
_UNQUOTED = re.compile(rf'{_POLITE_TYPE}(?:type|likho|لکھو|लिखो|اكتب|أكتب) ([^"“”]+)', re.I)
_CANCEL_WORDS = (
    "stop|cancel|stop glidepilot|never mind|nevermind|ruk jao|cancel karo|rehne do"
    "|رک جاؤ|رکو|کینسل کرو|منسوخ کرو|رہنے دو|रुक जाओ|कैंसल करो|रद्द करो|रहने दो"
    "|توقف|قف|إلغاء|ألغ"
    "|iptal|iptal et|cancela|cancelar|annule|abbrechen|отмена|отмени|取消"
)
_CANCEL = {_fold(word)[0] for word in _CANCEL_WORDS.split("|")}
MAX_COMMAND = 500


def _printable(text: str) -> bool:
    return all(char.isprintable() or char in _JOINERS for char in text)


def is_cancel(text: str) -> bool:
    return _canonical(_fold(" ".join(text.split()).strip(_PUNCTUATION))[0]) in _CANCEL


def _lookup(phrase: str) -> Command | None:
    phrase = " ".join(re.sub("[,،，]", " ", phrase).split())
    phrase = re.sub(r"\ba+wa+z\b", "awaz", phrase)
    return _COMMANDS.get(phrase) or _COMMANDS.get(re.sub(r"\b(?:the|this|my) ", "", phrase))


def route(text: str) -> Command | None:
    raw = text.strip().strip("\u200e\u200f\ufeff")
    for pattern in _QUOTED:
        match = pattern.fullmatch(raw)
        if match and _printable(match[1]) and not re.search('["“”]', match[1]):
            return Command("type", match[1], "Type text")
    if len(raw) > MAX_COMMAND:
        return None  # a long dictation is a task for the model
    phrase = " ".join(raw.split()).strip(_PUNCTUATION)
    folded, origin = _fold(phrase)
    # Trim politeness from both ends, keeping positions so queries keep their spelling.
    polite = _POLITE.match(folded)
    if polite:
        folded, origin = folded[polite.end() :], origin[polite.end() :]
    trailing = _POLITE_END.search(folded)
    limit = len(phrase)
    if trailing:
        folded, limit = folded[: trailing.start()], origin[trailing.start()]
    # Only the closing verb changes here, which comes after any query.
    folded = _canonical(folded)
    direct = _lookup(folded)
    if direct:
        return direct
    if _COMPOUND.search(folded):
        return None
    match = _UNQUOTED.fullmatch(raw)
    if match and _printable(match[1]):
        return Command("type", match[1], "Type text")
    for kind, search in _SEARCHES:
        match = search.fullmatch(folded)
        if not match:
            continue
        start, end = match.span(1)
        if kind == "bare":
            kind = "search"
            if _INSTRUCTION.fullmatch(match[1]):
                return None
        elif _NEGATED.fullmatch(match[1]) and _INSTRUCTION.fullmatch(folded):
            return None  # "jazz mat chalao" means do not play jazz
        stop = origin[end] if end < len(folded) else limit
        query = phrase[origin[start] : stop].strip()
        return Command(kind, query, _LABELS[kind])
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


def _launch(command: Command, target: str) -> None:
    if not hasattr(os, "startfile"):  # macOS and Linux
        if not target.startswith("https:"):
            raise PlatformError("This local command needs Windows")
        webbrowser.open(target)
        return
    try:
        os.startfile(target)
    except OSError as error:
        raise PlatformError(f"{command.label} could not be opened. Is it installed?") from error


def _active_window(user) -> int:
    """The window to close or resize; never the desktop or the taskbar."""
    handle = user.GetForegroundWindow()
    name = ctypes.create_unicode_buffer(64)
    if handle:
        user.GetClassNameW(ctypes.c_void_p(handle), name, 64)
    if not handle or name.value in {"Progman", "WorkerW", "Shell_TrayWnd"}:
        raise PlatformError("Click the window you want first")
    return handle


def _pointer_on_widget(user) -> bool:
    """Windows sends the wheel to the window under the pointer, not the focused one."""
    point = wintypes.POINT()
    if not user.GetCursorPos(ctypes.byref(point)):
        return False
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = ctypes.c_void_p
    owner = wintypes.DWORD()
    user.GetWindowThreadProcessId(user.WindowFromPoint(point), ctypes.byref(owner))
    return owner.value == os.getpid()


def execute(command: Command, cancel=None) -> str:
    value = command.value
    if command.kind in {"open", "search", "play", "videos"}:
        if command.kind == "search":
            value = GOOGLE + quote_plus(value)
        elif command.kind == "videos":
            value = YOUTUBE + quote_plus(value)
        elif command.kind == "play":
            value = playback(value)
        if cancel is not None and cancel.is_set():
            return "Stopped"
        _launch(command, value)
        return "Opening · " + (
            "YouTube results" if value.startswith(YOUTUBE) else command.label
        )
    try:
        _control(command)
    except AttributeError as error:  # ctypes has no WinDLL elsewhere
        if sys.platform == "win32":
            raise
        raise PlatformError("This local command needs Windows") from error
    return "✓ " + command.label


def _control(command: Command) -> None:
    value = command.value
    if command.kind == "type":
        Win32Input().type_text(value)
    elif value in {"win down", "win up"}:
        user = load_user32()
        user.ShowWindow(_active_window(user), 6 if value == "win down" else 3)
    elif value == "lock":
        if not load_user32().LockWorkStation():
            raise PlatformError("Windows refused to lock the screen")
    elif value in {"up", "down"} and not _pointer_on_widget(load_user32()):
        Win32Input().scroll(0, 5 if value == "up" else -5)
    else:
        if value == "alt f4":
            _active_window(load_user32())
        _press(Win32Input(), {"up": "pageup", "down": "pagedown"}.get(value, value))


def _press(keyboard: Win32Input, keys: str) -> None:
    held = []
    try:
        for key in keys.split():
            keyboard.key_down(key)
            held.append(key)
    finally:
        for key in reversed(held):
            keyboard.key_up(key)
