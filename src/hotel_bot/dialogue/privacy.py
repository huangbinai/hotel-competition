"""Remove explicit guest identifiers before ASR callbacks, model requests, speech and turn records."""

from __future__ import annotations

import re


_NUMBER = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|\d{15}|(?:\+?86[- ]?)?1[3-9]\d[- ]?\d{4}[- ]?\d{4})(?!\d)")
_ROOM = re.compile(r"((?:房号|房间号|房间号码|room number|客室番号|객실 번호)\s*(?:是|为|is|[:：])?\s*)\d{3,5}(?!\d)", re.I)
_NAME = re.compile(
    r"((?:(?<![帮替给为])我叫|我的名字是|姓名[为是:：]|收件人[为是:：]|入住人[为是:：])\s*)"
    r"(?!救护车|一二零|一一零|急救|外卖|辆车|一辆车|服务员|出租车|什么|谁)"
    r"[\u4e00-\u9fff·]{2,6}(?=[，,。！？?!、\s]|$)|"
    r"((?:my name is|guest name[:：]|recipient[:：])\s+)[a-z'-]+(?: [a-z'-]+){0,3}", re.I,
)


def private_text(text: str) -> str:
    text = _NUMBER.sub("…", text)
    text = _ROOM.sub(r"\1…", text)
    return _NAME.sub(lambda m: (m[1] or m[2]) + "…", text)
