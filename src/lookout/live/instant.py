"""Requests that need no model: "scroll down", "next tab", "go back", "click Refresh".

Only when that is all the user said, and only keys that do the same thing in the
app in front ("go back" is a page in a browser; in Notes the same keys change the
indent). Everything else is the model's.
"""
from __future__ import annotations

import re

BROWSERS = {"Safari", "Google Chrome", "Chrome", "Arc", "Firefox", "Microsoft Edge", "Brave Browser", "Vivaldi", "Opera", "Chromium",
            "Google Chrome Beta", "Google Chrome Canary", "Safari Technology Preview"}
TABBED = BROWSERS | {"Terminal", "Finder"}
BACK = BROWSERS | {"Finder", "System Settings"}

_PAGE = r"(?: (?:the|this) (?:page|window|screen|list))?"
_MORE = r"(?: (?:a )?(?:bit|little|more|further|again|a little more|a bit more))?"
# words -> step, and the apps it is for (None: any)
_RULES: list[tuple[str, str, set[str] | None]] = [
    (rf"(?:scroll|page){_PAGE} down{_PAGE}{_MORE}|(?:往下|向下)(?:滚|滾|滑|拉)(?:动|動)?(?:一点|一點|一下)?", "scroll down", None),
    (rf"(?:scroll|page){_PAGE} up{_PAGE}{_MORE}|(?:往上|向上)(?:滚|滾|滑|拉)(?:动|動)?(?:一点|一點|一下)?", "scroll up", None),
    (r"(?:go to |switch to |show )?(?:the )?next tab|下一?(?:个|個)(?:标签页?|分页|分頁|標籤頁?)", "press control+tab", TABBED),
    (r"(?:go to |switch to |show )?(?:the )?previous tab|上一?(?:个|個)(?:标签页?|分页|分頁|標籤頁?)", "press control+shift+tab", TABBED),
    (r"(?:open )?(?:a )?new tab|(?:打开|打開|开|開)?新(?:标签页?|分页|分頁|標籤頁?)", "press cmd+t", TABBED),
    (r"go back(?: (?:a|one|to the (?:previous|last)) page)?|(?:返回|回到)?上一?(?:页|頁)", "press cmd+[", BACK),
    (r"go forward(?: (?:a|one) page)?|(?:前往)?下一?(?:页|頁)", "press cmd+]", BACK),
    (r"(?:reload|refresh)(?: (?:the|this) (?:page|tab|site))?|(?:刷新|重新加载|重新載入|重新整理)(?:页面|頁面|网页|網頁)?", "press cmd+r", BROWSERS),
    (r"zoom in", "press cmd+=", BROWSERS | {"Preview"}),
    (r"zoom out", "press cmd+-", BROWSERS | {"Preview"}),
]
_COMPILED = [(re.compile(p, re.I), step, apps) for p, step, apps in _RULES]
_POLITE = re.compile(r"^(?:(?:ok|okay|now|please|can you|could you|just|and|then|请|請|帮我|幫我|麻烦|麻煩)[\s,，]+|(?:请|請|帮我|幫我))+|(?:[\s,，]+(?:please|for me|now|thanks|thank you)|吧|谢谢|謝謝)+$", re.I)


def instant(text: str) -> tuple[str, set[str] | None] | None:
    """The step for these words and the apps it works in; None: ask the model."""
    t = " ".join(text.split()).strip(" .,!?。，！？、")
    if len(t) > 60:
        return None
    t = _POLITE.sub("", t).strip(" .,!?。，！？、")
    return next(((step, apps) for p, step, apps in _COMPILED if p.fullmatch(t)), None)


# ------------------------------------------------------------ "click Refresh"
_CLICK = re.compile(r"(?:click|press|tap|hit|select)(?: on)?\s+(?:the )?(?P<name>.+?)(?: (?P<kind>button|link|tab))?|"
                    r"(?:点一下|點一下|按一下|点击|點擊|点|點|按)\s*[「“\"]?(?P<zh>.+?)[」”\"]?(?:按钮|按鈕|键|鍵)?", re.I)
_KINDS = {"button": {"AXButton", "AXMenuButton", "AXPopUpButton"}, "link": {"AXLink"}, "tab": {"AXTab", "AXRadioButton"}}
_ANY = set().union(*_KINDS.values()) | {"AXCheckBox"}


def _plain(name: object) -> str:
    return " ".join(str(name or "").lower().split()).strip(" .…。，,!?！？\"'")


def _called(text: str, elements: list[dict]) -> tuple[list[dict], list[dict]]:
    """What the user said to click: the things that can be clicked, and everything of that name."""
    t = " ".join(text.split()).strip(" .,!?。，！？、")
    m = _CLICK.fullmatch(_POLITE.sub("", t)) if len(t) <= 80 else None
    if m is None:
        return [], []
    names = {_plain(m["zh"])} if m["zh"] else {_plain(m["name"]), _plain(f"{m['name']} {m['kind'] or ''}")}
    names.discard("")
    hits = [e for e in elements if e.get("front") is not False and e.get("w", 0) > 1 and e.get("h", 0) > 1
            and names & {_plain(e.get(k)) for k in ("title", "label")}]
    roles = _KINDS[m["kind"].lower()] if m["kind"] else _ANY
    return [e for e in hits if e.get("role") in roles and not e.get("off")], hits


def named(text: str, elements: list[dict]) -> dict | None:
    """The one thing in the front window called exactly what the user said to click.
    None when nothing or more than one thing has that name: the model looks then."""
    can, hits = _called(text, elements)
    if len(can) != 1:
        return None
    e = can[0]
    # Text and pictures of that name count against it as well, unless they are inside it.
    inside = all(e["x"] - 2 <= o["x"] + o["w"] / 2 <= e["x"] + e["w"] + 2 and e["y"] - 2 <= o["y"] + o["h"] / 2 <= e["y"] + e["h"] + 2 for o in hits)
    return e if inside else None


def twice(text: str, elements: list[dict]) -> tuple[int, str]:
    """How many things have the name they said to click, and that name."""
    can, _ = _called(text, elements)
    return len(can), str(can[0].get("title") or can[0].get("label")) if can else ""
