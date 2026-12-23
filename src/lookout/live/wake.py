"""The wake word for the open mic: "Computer", or the one in WAKE_WORD (the app's
settings write it). "系統" works too for someone who speaks Chinese (`languages`).

With the mic open all the time Tandem hears everything around you. It answers
speech that starts or ends with a wake word; after that the conversation is open
(no wake word) until you have said nothing for engaged_s() seconds.
Off switch: the file WAKE_OFF (the app's "Wake word" setting writes it)."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from ..config import current

WAKE_OFF = Path.home() / "Library/Application Support/Lookout/wake-off"
WAKE_IDLE = WAKE_OFF.with_name("wake-idle-seconds")  # the app's "Keep listening for" setting
WAKE_WORD = WAKE_OFF.with_name("wake-word")
WORD = "Computer"
ENGAGED_S = 30.0    # default: after you last spoke to Tandem (or it last answered you), no wake word needed
MIN_SPEECH_S = 0.15  # a quick "系統" has only 0.2 s above the noise
HINT_EVERY_S = 30.0  # the "say Computer first" hint shows at most this often

_HEY = r"^[\s,，、.。]*(?:(?:hey|hi|ok|okay|um|uh|hello|嘿|黑|嗨|喂|嗯|欸|诶|哎|你好|哈喽|哈囉)[\s,，、]*)?"
_CHINESE = "系統|系统"
CHINESE = re.compile(_HEY + f"(?:{_CHINESE})", re.I)


def word() -> str:
    """The wake word they chose. Read each time, so a change applies at once."""
    try:
        return " ".join(WAKE_WORD.read_text().split())[:40] or WORD
    except OSError:
        return WORD


def hint() -> str:
    return f"Say “{word()}” first"


@lru_cache(maxsize=8)
def _patterns(name: str, chinese: bool) -> tuple[re.Pattern, re.Pattern]:
    """The word at the start, and at the end after a comma (the comma tells it from "restart the computer")."""
    w = r"[\s,.\-]*".join(re.escape(p) for p in name.split())
    w = f"(?:{w}|{_CHINESE})" if chinese else f"(?:{w})"
    return (re.compile(_HEY + w + r"(?![a-z])[\s,.:;!?，。！？、-]*", re.I),
            re.compile(r"[,，、]\s*" + w + r"[\s.!?。！？]*$", re.I))


# "系統" said quickly is too short for the speech model: it came back as 期待, 西田, "Cito",
# "She don't". Words that sound like xì tǒng count when said alone, or first with a pause after.
_XI = "系係西希席洗喜戏戲细細习習息锡錫析吸稀惜溪夕昔悉熙膝袭襲媳期七其奇起气氣器骑騎齐齊旗棋妻企欺弃棄思四司丝絲斯死寺似私撕词詞次此刺慈磁"
_TONG = ("统統同通痛桶童铜銅筒彤动動冬东東懂洞冻凍董唐糖堂汤湯躺趟当當党黨档檔挡擋腾騰疼藤等灯燈登邓鄧待带帶代戴呆袋太台泰抬")
_SOUNDS = (rf"(?:[{_XI}][{_TONG}]|[西系希锡錫]田"
           r"|(?:see|sea|si|ci|xi|hsi|shi|she|chi)[\s-]?(?:to|ton|tong|tone|tom|tung|town|don|don['’]?t|done|dong|dung)(?![a-z]))")
_NOT = r"(?!启动|啟動|起动|起動|气动|氣動|四等|其同|七台|四台|四带|四代|七代)"
SOUNDS = re.compile(r"^[\s,，、.。]*(?:(?:hey|hi|嘿|黑|嗨|喂|嗯)[\s,，、]*)?" + _NOT + _SOUNDS + r"(?:\s*[,.:;!?，。！？、]+\s*|\s*$)", re.I)


def required() -> bool:
    return not WAKE_OFF.exists()


def engaged_s() -> float:
    """How long follow-ups need no wake word. Read each time, so a change applies at once."""
    try:
        return min(3600.0, max(5.0, float(WAKE_IDLE.read_text().strip())))
    except (OSError, ValueError):
        return ENGAGED_S


def strip(text: str, sounds: bool = True) -> str | None:
    """The request without its wake word; "" for the wake word alone; None if there is none.
    `sounds`: words that only sound like 系統 count too (not for a sentence still going on)."""
    chinese = current().speaks("Chinese")
    lead, tail = _patterns(word(), chinese)
    m = lead.match(text) or (SOUNDS.match(text) if sounds and chinese else None)
    if m:
        return text[m.end():].strip()
    m = tail.search(text)
    return text[:m.start()].strip() if m else None


# A lone, quick "系統" is often misheard or not heard at all. Heard right after two clear
# recordings of it, the speech model knows it: 30 of 30 test clips, against 15 without.
EXAMPLES_RATE = 24000
AGAIN_MAX_S = 6.0  # longer speech gives the model enough to go on
_EXAMPLES = Path(__file__).with_name("xitong.pcm")
_AFTER_EXAMPLES = re.compile(r"\W*系[統统]\W*系[統统]\W*(.*)", re.S)


def with_examples(pcm: bytes) -> bytes:
    return _EXAMPLES.read_bytes() + bytes(int(EXAMPLES_RATE * 0.35) * 2) + pcm


def after_examples(text: str) -> str | None:
    """What was said after the two recordings, if it starts with the wake word."""
    m = _AFTER_EXAMPLES.match(text)
    return m[1].strip() if m and CHINESE.match(m[1]) else None


def ack(text: str) -> str:
    """What to say back when you only said the wake word."""
    name = word()
    return "Yes?" if not re.search(r"[\u3400-\u9fff]", name) and _patterns(name, False)[0].match(text) else "嗯？"
