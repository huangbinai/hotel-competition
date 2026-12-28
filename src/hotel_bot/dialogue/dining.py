"""Resolve an exact dining destination separately from the robot's physical stop."""

from __future__ import annotations

import re

from ..knowledge import DiningVenue, HotelKnowledge, question_key, spoken_floor
from ..robot.service import dining_route_poi
from .models import FastMatchResult
from .routing import clarify, complex_request, floor_reply, floors_in, without_floors


# Match the entire destination phrase. A landmark in a longer request is not a destination.
_REQUESTS = (
    r"(?:现在|请|麻烦|你|您|能不能|可不可以|可以|能|帮我)*(?:带我们?|领我们?|送我们?|陪我们?|带路|导航|引导我)"
    r"(?:去一下|去|到|前往|至)?(.+?)(?:好吗|可以吗|行吗|吗)?",
    r"(?:现在)?(?:我想|我要|想|要|请|麻烦)?(?:去|到|前往)(?:一下)?(.+)",
    r"(?:please|canyou|couldyou|wouldyou)*(?:take|lead|guide|escort|walk|show)(?:me|us)(?:theway)?to(?:the)?(.+?)(?:please)?",
    r"(.+?)(?:に|へ|まで)(?:案内して(?:ください|くれますか|いただけますか)|連れて行って(?:ください)?)",
    r"(.+?)(?:으로|로|까지|에)?(?:안내해|데려다)(?:주세요|줘|주실래요|주실수있나요)",
)
_LOCATION = (
    r"(.+?)(?:在|位于)?(?:哪儿|哪里|哪|几楼|几层|怎么走|怎么去|什么位置)",
    r"(?:whereis|howdoigetto)(?:the)?(.+)",
    r"(.+?)(?:はどこですか|は何階ですか|への行き方)",
    r"(.+?)(?:은|는)?(?:어디에있나요|어디인가요|몇층인가요)",
)
_TO_ENTRANCE = re.compile(
    r"(?P<request>.+?)[，,]?(?:请|麻烦)?(?:带我|领我|送我|把我带|把我送)(?:去|到)(?:一楼|1楼|1F)?的?电梯(?:通道)?口(?:就好|就行|吧)?[。！!]*$",
    re.I,
)
_ESCORT = re.compile(r"(?:请|麻烦|能|可以|能不能)?(?:带我去|领我去|带路|带我过去)(?:那里|那儿)?(?:吧|吗|好吗)?")
_MEAL = {"吃早餐": "restaurant", "吃早饭": "restaurant", "吃中餐": "yunhe"}
_GENERIC = {
    "餐厅": "dining", "餐馆": "dining", "饭店": "dining", "吃饭": "dining", "用餐": "dining",
    "restaurant": "dining", "arestaurant": "dining", "レストラン": "dining", "식당": "dining",
    "레스토랑": "dining", "包厢": "private", "privatediningroom": "private", "個室": "private", "별실": "private",
}
_ROOM_QUESTION = {
    "zh": "请问您要去哪个包厢？可以告诉我包厢名称或编号，也可以说中餐包厢或云顶包厢。",
    "en": "Which private dining room do you mean? Please tell me the name or number.",
    "ja": "どの個室をご希望ですか。個室名または番号をお教えください。",
    "ko": "어느 별실을 찾으세요? 별실 이름이나 번호를 알려 주세요.",
}
_NO_ROUTE = {
    "zh": "{name}在{floor}楼。这条路线暂时无法带路，请向前台确认走法。",
    "en": "{name} is on the {floor} floor. I can’t escort you there at the moment. Please ask reception for directions.",
    "ja": "{name}は{floor}階にございます。直接のご案内はできませんので、フロントにお尋ねください。",
    "ko": "{name} 위치는 {floor}층입니다. 직접 모셔다드릴 수 없으니 프런트에 길을 문의해 주세요.",
}
_CONFLICT = {
    "zh": "资料显示，{name}在{floor}楼，和您说的楼层不同。请再确认一下目的地。",
    "en": "I have {name} on the {floor} floor, which differs from the floor you mentioned. Please confirm your destination.",
    "ja": "{name}は{floor}階にございます。ご指定の階と異なりますので、行き先をご確認ください。",
    "ko": "{name} 위치는 {floor}층입니다. 말씀하신 층과 다르니 목적지를 다시 확인해 주세요.",
}


def _key(text: str) -> str:
    return question_key(text).replace("包间", "包厢")


class DiningGuide:
    def __init__(self, knowledge: HotelKnowledge, catalog: dict, guide: dict) -> None:
        self.knowledge = knowledge
        self._offer = guide["location_offer_replies"]
        self._departure = guide["departure_replies"]
        self._aliases = dict(knowledge.private_room_aliases)
        self.exclusions: set[str] = set()
        cafe = next(p for p in catalog["pois"] if p["poi_id"] == "restaurant")
        for key, venue in knowledge.dining.items():
            if key == "restaurant":
                aliases = [*cafe["guide_targets"], "嘉咖啡餐厅", "嘉·咖啡餐厅", "嘉咖啡西餐厅"]
            else:
                aliases = catalog.get("dining_aliases", {}).get(key, [])
                # No free-form direct navigation or phonetic substitution for these venues.
                self.exclusions.update([venue.name, *aliases])
            if venue.number is not None:
                aliases = [venue.spoken_name(lang) for lang in ("en", "ja", "ko")]
                self.exclusions.update(aliases)
            for alias in [venue.name, *aliases]:
                self._aliases[_key(alias)] = key
        self.exclusions.update(a for a in knowledge.private_room_aliases if "包厢" not in a)

    def response(self, key: str, lang: str, *, offer: bool, verify_name: bool = False) -> FastMatchResult:
        venue = self.knowledge.dining[key]
        poi_id = dining_route_poi(venue)
        if not poi_id:
            return FastMatchResult("information_only", self._format(_NO_ROUTE, venue, lang), lang)
        templates = self._offer if offer else self._departure
        reply = self._format(templates["lobby_bar" if key == "lobby_bar" else "restaurant"], venue, lang)
        if offer and verify_name and lang == "zh":
            reply = (f"您说的可能是{spoken_floor(venue.floor, lang)}楼的{venue.spoken_name(lang)}。"
                     "需要我带您到一楼电梯通道口吗？")
        # Jia Café retains its dedicated shortcut. Other routes share the entrance
        # and carry a locally resolved destination so their arrival speech stays distinct.
        return FastMatchResult("guide_offer" if offer else "guide", reply, lang,
                               poi_id=poi_id, dining_id=key if poi_id == "elevator" else None)

    @staticmethod
    def _format(templates: dict, venue: DiningVenue, lang: str) -> str:
        return templates[lang].format(name=venue.spoken_name(lang), floor=spoken_floor(venue.floor, lang))

    def _identify(self, phrase: str) -> str:
        phrase = re.sub(r"^(?:的|の|就去|就选|就|酒店的?|一家|一个|the)", "", phrase)
        phrase = re.sub(r"(?:onthe|on|那家|那间|的)$", "", phrase)
        if phrase not in self._aliases and phrase not in _GENERIC:
            phrase = phrase.removesuffix("吧")
            if phrase not in _GENERIC:
                phrase = re.sub(r"(?:吃饭|用餐)$", "", phrase)
        return self._aliases.get(phrase) or _GENERIC.get(phrase, "")

    def _parse(self, text: str) -> tuple[str, str]:
        phrase = _key(without_floors(text))
        for pattern in _LOCATION:
            if m := re.fullmatch(pattern, phrase):
                return "location", self._identify(m[1])
        for pattern in _REQUESTS:
            if m := re.fullmatch(pattern, phrase):
                if m[1] in _MEAL:
                    return "meal", _MEAL[m[1]]
                # Observed ASR confusion. A different proper name is only a candidate
                # in an explicit request, never a global alias or a dispatch command.
                if m[1] in ("银河中餐厅", "的银河中餐厅"):
                    return "verify_name", "yunhe"
                return "request", self._identify(m[1])
        for pattern in (r"(?:iwant|i'dlike)togoto(?:the)?(.+)", r"(.+?)に行きたい(?:です)?", r"(.+?)에가고싶어요"):
            if m := re.fullmatch(pattern, phrase):
                return "wish", self._identify(m[1])
        return "selection", self._identify(phrase)

    def match(self, text: str, lang: str, previous: str = "") -> FastMatchResult | None:
        suffix = _TO_ENTRANCE.fullmatch(text)
        request = suffix["request"] if suffix else text
        if not suffix and re.search("[，,]", text):
            first, last = re.split("[，,]", text, maxsplit=1)
            if _ESCORT.fullmatch(_key(last)):
                request = first
        if complex_request(request):
            return None
        mode, key = self._parse(request)
        floors = floors_in(request)
        prior_mode, prior = self._parse(previous) if previous and not complex_request(previous) else ("", "")
        if request != text and key and mode not in ("location", "verify_name"):
            mode = "request"
        if prior in ("dining", "private"):
            if floor_reply(text):
                return self._clarify(prior, lang, floors)
            if not floors:
                floors = floors_in(previous)
            if prior == "private" and not key and re.fullmatch(r"[\d一二三四五六七八九十]+号", _key(text)):
                key = self._aliases.get(_key(text) + "包厢", "")
        elif prior_mode == "location" and prior in self.knowledge.dining and _ESCORT.fullmatch(_key(text)):
            key, mode = prior, "selection"
            floors = floors_in(previous)
        elif mode == "selection" and key != "private":
            return None
        if key in ("private", "dining"):
            if len(floors) > 1 or -1 in floors:
                return None
            return self._clarify(key, lang, floors)
        if not key:
            return None
        venue = self.knowledge.dining[key]
        if floors and floors != {venue.floor}:
            if prior == "dining" and not floors_in(text):
                return self._clarify(prior, lang, floors)
            return FastMatchResult("clarify", self._format(_CONFLICT, venue, lang), lang)
        if mode == "location" and key != "restaurant":
            return FastMatchResult("faq", self._format({
                "zh": "{name}在{floor}楼。", "en": "You’ll find {name} on the {floor} floor.",
                "ja": "{name}は{floor}階です。", "ko": "{name} 위치는 {floor}층입니다.",
            }, venue, lang), lang)
        return self.response(key, lang, offer=mode != "request", verify_name=mode == "verify_name")

    def _clarify(self, kind: str, lang: str, floors: set[int]) -> FastMatchResult:
        if kind == "private":
            if lang == "zh" and len(floors) == 1 and min(floors) > 0:
                floor = min(floors)
                names = [v.name for v in self.knowledge.dining.values()
                         if v.key in ("chinese_private", "yunding") and v.floor == floor]
                intro = f"{floor}楼有{'、'.join(names)}。" if names else f"暂时查不到{floor}楼的包厢信息。"
                return FastMatchResult("clarify", intro + "请问您要找的包厢名称或编号是什么？", lang)
            return FastMatchResult("clarify", _ROOM_QUESTION[lang], lang)
        if lang != "zh" and len(floors) == 1:
            floor = min(floors)
            names = [v.spoken_name(lang) for v in self.knowledge.dining.values()
                     if v.name in self.knowledge.venues["dining"].get(floor, [])]
            if names:
                return FastMatchResult("clarify", {
                    "en": f"On floor {floor} you’ll find {' and '.join(names)}. Which place do you mean?",
                    "ja": f"{floor}階には{'、'.join(names)}がございます。どちらをご希望ですか。",
                    "ko": f"{floor}층에는 {', '.join(names)} 등이 있습니다. 어디를 찾으세요?",
                }[lang], lang)
        return clarify(kind, lang, floors, self.knowledge.venues[kind])
