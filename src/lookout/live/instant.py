"""Requests that need no model: "scroll down", "next tab", "go back".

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
