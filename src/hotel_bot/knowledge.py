"""Index the same generated, source-labelled Markdown that the model receives."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
import unicodedata

_FAQ = re.compile(r"^### FAQ (\d{3})\n问：(.+)\n答：(.+)$", re.M)
_PARAGRAPH = re.compile(r"^【(概况|攻略) P(\d+)】(.+)$", re.M)
_LOCATION = re.compile(r"(.+?)(?:在|位于)?(?:哪儿|哪里|哪|几楼|几层|什么位置|哪个楼层|哪一层|怎么走)$")
_POLITE = re.compile(r"^(?:(?:您好|你好|(?:请|麻烦|我想|想)问(?:一下|下(?!雨|午|班|周|月|次))?|打扰一下|请告诉我|"
                     r"你们(?:这里|这儿|这)?|咱们(?:这里|这儿|这)?)[,， ]*)+")
_PARTICLES = re.compile(r"(?:呀|啊|呢|嘛|呐|谢谢(?:您|你)?)+$")
_BREAKFAST = {
    "en": ("breakfasthours", "breakfasttime", "whatarethebreakfasthours", "whattimeisbreakfast",
           "whenisbreakfast", "whattimedoesbreakfaststart"),
    "ja": ("朝食は何時からですか", "朝食の時間は", "朝食は何時ですか", "朝食の営業時間は"),
    "ko": ("조식몇시예요", "조식은몇시예요", "조식시간", "조식은몇시부터인가요"),
}
_CHINESE_RESTAURANT = {
    "en": ("whereisthechineserestaurant", "whereisyunhe", "whereisyunhechineserestaurant"),
    "ja": ("中華レストランはどこですか", "中華料理店はどこですか", "中華レストランは何階ですか"),
    "ko": ("중식레스토랑은어디에있나요", "중식당은어디인가요", "중식당은몇층인가요"),
}


def question_key(text: str) -> str:
    # Do not remove digits, negation, qualifiers, quotes or arbitrary trailing clauses.
    text = unicodedata.normalize("NFKC", text).casefold().strip()
    text = _POLITE.sub("", text)
    text = re.sub(r"[\s,、;。!?~]+", "", text).rstrip(".")
    text = _PARTICLES.sub("", text)
    text = re.sub(r"(?:一下|个|把|台|一把|一个)(?=充电器|数据线|雨伞|轮椅|熨斗|婴儿床)", "", text)
    text = re.sub(r"(?<=包)间(?=在|几楼|几层|怎么走)", "厢", text)
    return text


def spoken_floor(level: int, lang: str) -> str:
    if lang == "zh" and 0 < level < 100:
        digits = "零一二三四五六七八九"
        tens, units = divmod(level, 10)
        return (digits[tens] if tens > 1 else "") + ("十" if tens else "") + (digits[units] if units else "")
    if lang == "en":
        words = ("ground first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth "
                 "thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth").split()
        if 0 <= level < len(words):
            return words[level]
        suffix = "th" if level % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(level % 10, "th")
        return f"{level}{suffix}"
    return str(level)


def _number_variants(name: str) -> set[str]:
    names = {name}
    if match := re.fullmatch(r"(\d+)号(?:包厢)?(.+?)(?:包厢)?", name):
        n, title = match.groups()
        names.update((title, title + "包厢", n + "号包厢", n + "号" + title, "vip" + n))
        digits = "零一二三四五六七八九"
        number = int(n)
        if 0 < number < 20:
            zh = digits[number] if number < 10 else "十" + (digits[number % 10] if number > 10 else "")
            names.add(zh + "号包厢")
    return names


@dataclass(frozen=True)
class DiningVenue:
    """Guest destination from the source. Has no robot coordinates or executable POI."""

    key: str
    name: str
    floor: int
    number: int | None = None

    def spoken_name(self, lang: str) -> str:
        if lang == "zh":
            return self.name.replace("·", "")
        if self.number is not None:
            return {"en": f"private dining room {self.number}", "ja": f"{self.number}番の個室",
                    "ko": f"{self.number}번 별실"}[lang]
        # Translations for speech only. Floor and room number always come from the FAQ.
        translations = {
            "restaurant": ("Jia Café", "ジア・カフェ", "자 카페"),
            "yunhe": ("Yunhe Chinese Restaurant", "ユンハー中華レストラン", "윤허 중식당"),
            "hexiaoguan": ("He Xiaoguan Seafood Restaurant", "ホーシャオグアン海鮮レストラン", "허샤오관 해산물 식당"),
            "chinese_private": ("the Chinese restaurant’s private dining rooms", "中華レストランの個室", "중식당 별실"),
            "yunding": ("the Yunding private dining rooms", "ユンディンの個室", "윈딩 별실"),
            "lobby_bar": ("Yao Lobby Bar", "ヤオ・ロビーバー", "야오 로비 바"),
        }
        return translations[self.key][("en", "ja", "ko").index(lang)]


class HotelKnowledge:
    def __init__(self, text: str, patterns: dict[int, str]) -> None:
        entries = _FAQ.findall(text)
        if [int(i) for i, _, _ in entries] != list(range(3, 88)):
            raise ValueError("请重新生成 hotel_knowledge.md，FAQ 行号或格式不完整")
        self.answers = {int(i): answer for i, _, answer in entries}
        self._exact = {question_key(q): int(i) for i, q, _ in entries}
        self._patterns = [(i, re.compile(pattern)) for i, pattern in patterns.items()]
        self._locations: dict[str, int] = {}
        for i, question, _ in entries:
            if int(i) < 63:
                continue
            for name in re.findall(r"([^？]+?)在哪里", question):
                for alias in _number_variants(name):
                    self._locations[question_key(alias)] = int(i)
        self._locations.update({"大堂吧": 63, "四季宴会厅": 64, "中餐厅": 73, "云禾": 73, "云禾餐厅": 73})
        self._paragraphs = {(kind, int(i)): s for kind, i, s in _PARAGRAPH.findall(text)}
        self.venues: dict[str, dict[int, list[str]]] = {"meeting": defaultdict(list), "dining": defaultdict(list)}
        self.meeting_floors: dict[str, int] = {}
        for (kind, _), line in self._paragraphs.items():
            match = re.fullmatch(r"(\S+厅)\s+位于(\d+)楼\s+面积\d+平方.*", line)
            if kind == "概况" and match:
                name, floor = match.groups()
                row = self._locations.get(name)
                level = self.floor(row) if row else int(floor)
                self.venues["meeting"][level].append(name)
                self.meeting_floors[name] = level
        names = {int(i): q.split("在哪里")[0] for i, q, _ in entries}
        jia = re.search(r"位于(\d+)楼([^，]+)", self.answers[55])
        if not jia:
            raise ValueError("请复核 FAQ 055 的餐厅和楼层")
        self.cafe_floor = int(jia[1])
        self.dining = {"restaurant": DiningVenue("restaurant", jia[2], self.cafe_floor)}
        for key, row in (("yunhe", 73), ("hexiaoguan", 74), ("lobby_bar", 63), ("yunding", 85)):
            self.dining[key] = DiningVenue(key, names[row], self.floor(row))
        for key in ("yunhe", "hexiaoguan", "restaurant", "lobby_bar"):
            venue = self.dining[key]
            self.venues["dining"][venue.floor].append(venue.name)

        # FAQ 054 groups the Chinese restaurant and its dining area. Individual rooms
        # are looked up separately, never by interpreting a room number as a floor.
        group = re.search(r"(\d+)楼为[^；]+?、包厢：", self.answers[54])
        if not group or "中餐包厢" not in self._paragraphs.get(("概况", 22), ""):
            raise ValueError("请复核 FAQ 054 和概况 P22 的中餐包厢信息")
        self.dining["chinese_private"] = DiningVenue("chinese_private", "中餐包厢", int(group[1]))
        self.private_room_aliases: dict[str, str] = {}
        for row in (*range(75, 85), 86, 87):
            match = re.match(r"(\d+)号", names[row])
            if not match:
                raise ValueError(f"请复核 FAQ {row:03} 的包厢编号")
            number = int(match[1])
            key = f"vip_{number}"
            self.dining[key] = DiningVenue(key, names[row], self.floor(row), number)
            for alias, alias_row in self._locations.items():
                if alias_row == row:
                    self.private_room_aliases[alias] = key

    def floor(self, row: int) -> int:
        match = re.search(r"(\d+)楼", self.answers[row])
        if not match:
            raise ValueError(f"无法识别 FAQ {row} 楼层")
        return int(match[1])

    def lookup(self, text: str) -> int | None:
        key = question_key(text)
        if row := self._exact.get(key):
            return row
        if match := _LOCATION.fullmatch(key):
            if row := self._locations.get(match[1]):
                return row
        matches = [row for row, pattern in self._patterns if pattern.fullmatch(key)]
        return matches[0] if len(matches) == 1 else None

    def missing_private_room(self, text: str) -> bool:
        """A gap in the source numbering is never evidence that a room exists or is absent."""
        for alias in re.findall(r"(?:\d+|[一二两三四五六七八九十]+)号包[厢间]|vip\s*\d+", text, re.I):
            if question_key(alias).replace("包间", "包厢") not in self._locations:
                return True
        return False

    def translated_lookup(self, text: str, lang: str) -> tuple[int, str] | None:
        """Translate only reviewed question shapes. Numbers and intervals come from the FAQ."""
        key = question_key(text)
        if key in _CHINESE_RESTAURANT.get(lang, ()):
            level = self.floor(73)
            return 73, {
                "en": f"Yunhe Chinese Restaurant is on floor {level}.",
                "ja": f"ユンハー中華レストランは{level}階です。",
                "ko": f"윤허 중식당은 {level}층에 있습니다.",
            }[lang]
        if key in _BREAKFAST.get(lang, ()):
            hours = re.search(r"周一至周五营业时间为([\d:-]+)；周末及节假日延长至([\d:-]+)", self.answers[55])
            if not hours:
                return None
            weekday, weekend = hours.groups()
            level = self.cafe_floor
            return 55, {
                "en": f"Buffet breakfast is at Jia Café on floor {level}. Monday to Friday {weekday}, weekends and holidays {weekend}.",
                "ja": f"朝食は{level}階のジア・カフェで、平日は{weekday}、土日祝日は{weekend}です。",
                "ko": f"조식은 {level}층 자 카페에서 평일 {weekday}, 주말과 공휴일 {weekend}에 제공됩니다.",
            }[lang]
        return None

    def quick_extract(self, text: str, lang: str) -> tuple[str, str] | None:
        """Only short unqualified lookups. Leave recommendations with constraints to the LLM."""
        key = question_key(text)
        p = self._paragraphs
        if lang == "zh" and key in {"酒店在哪里", "酒店地址", "酒店地址是多少", "酒店位置", "酒店在哪"}:
            address = p.get(("概况", 3), "").split("，")[0]
            return ("hotel_address", address + "。") if "嘉兴" in address and "号" in address else None
        if lang == "zh" and key in {"附近有什么好吃的", "嘉兴特产", "嘉兴特产有哪些", "本地小吃"}:
            area = p.get(("攻略", 34), "").partition(". ")[2]
            food = p.get(("攻略", 37), "")
            snacks = next((s for s in food.split("。") if s.startswith("可打卡")), "").split("，")[0]
            if not area or not snacks:
                return None
            return "local_food", f"{area}{snacks}。"
        if key in {"推荐几个附近的旅游景点", "推荐附近的旅游景点", "附近有什么景点", "附近有什么好玩的",
                   "周边景点推荐", "周边有什么景点", "nearbyattractions"}:
            places = [p.get(("攻略", i), "").partition(". ")[2].split(" & ")[0] for i in (4, 15, 34)]
            if not all(places):
                return None
            if lang == "zh":
                reply = "附近可以去" + "、".join(places) + "。想逛哪一处？"
            elif lang == "en":
                # Pronunciation only. A changed Chinese name falls through for translation.
                names = {"槜李湖中央公园": "Zuili Lake Central Park", "南湖景区": "Nanhu Scenic Area",
                         "月河历史街区": "Yuehe Historic Street"}
                if not all(name in names for name in places):
                    return None
                reply = "Nearby highlights include " + ", ".join(names[name] for name in places) + "."
            else:
                return None
            return "nearby_attractions", reply
        return None
