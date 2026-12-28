"""Language and safety rules independent of the hotel's source documents."""

from __future__ import annotations

import re
import unicodedata

from .models import FastMatchResult

_MEDICAL = re.compile(
    r"救护车|叫急救|急救一下|(?:帮|请|快)?(?:打|拨打|叫|拨)\s*(?:120|一二零)|晕倒|昏倒|昏迷|失去意识|"
    r"喘不[过上]气|呼吸困难|心脏病发|胸痛|突发不适|身体不舒服|救命|突然不舒服|急需救助|倒地不起|"
    r"倒在地上|晕过去|昏过去|晕厥|晕了|昏了|摔倒了?|跌倒了?|没[有了]?呼吸|大出血|严重过敏|有人受伤|发烧了|"
    r"(?:我|朋友|家人|客人|老人|孩子|有人|他|她)(?:现在|有点|很|特别)?不舒服|需要急救|快来救人|"
    r"\b(?:ambulance|unconscious|fainted|collapsed|passed out|medical emergency|can['’]?t breathe|call 120)\b|"
    r"救急車|倒れた|倒れて|意識がない|息ができない|助けてください|구급차|쓰러[졌진]|의식이 없|숨을 못", re.I,
)
_DOOR = re.compile(r"敲.{0,5}门|砸门|撬门|knock\w* (?:on|at) .{0,12}door|ドア.{0,5}(?:ノック|叩)|문을?\s*두드", re.I)
_SECURITY = re.compile(
    r"骚扰|跟踪|尾随|人身危险|威胁我|帮我报警|快报警|(?:拨|打|叫)\s*(?:110|一一零)|"
    r"\b(?:harass\w*|being followed|following me|call (?:the )?police|in danger)\b|"
    r"不審者|付きまと|警察を|痴漢|스토킹|누가\s*따라와|괴롭히|경찰을", re.I,
)
_FIRE = re.compile(r"起火了?|着火了?|失火了?|有浓烟|fire emergency|(?:there['’]s|there is) a fire|火事です|불이 났", re.I)
_PUBLIC = re.compile(r"大堂|走廊|电梯|餐厅|公共区|lobby|corridor|hallway|restaurant|ロビー|廊下|로비|복도", re.I)
_MEDICAL_REPLY = {
    "zh": "紧急情况请立即拨打120，或请身边人协助呼救。我不能代为拨号，请同时联系前台工作人员协助就医。",
    "en": "In an emergency, call 120 now or ask someone nearby to call. I cannot make calls. Please alert staff as well.",
    "ja": "緊急時はすぐに120番へ電話するか、近くの方に頼んでください。私は電話をかけられません。スタッフにもお知らせください。",
    "ko": "응급 상황이면 즉시 120에 전화하거나 주변 분께 요청하세요. 저는 대신 전화할 수 없습니다. 직원에게도 알려 주세요.",
}
_DOOR_REPLY = {
    "zh": "请不要开门，立即用客房内线联系前台，请安保核查。",
    "en": "Keep the door closed. Call reception from your room and ask for security.",
    "ja": "ドアを開けず、客室の内線でフロントに警備を依頼してください。",
    "ko": "문을 열지 말고 객실 내선으로 프런트에 보안 지원을 요청하세요.",
}
_PUBLIC_REPLY = {
    "zh": "请立即靠近工作人员或人多明亮处，请前台和安保协助。",
    "en": "Move near staff or to a busy, well-lit area and ask for security.",
    "ja": "スタッフのそばか人の多い明るい場所へ移動し、警備を依頼してください。",
    "ko": "직원 곁이나 사람이 많은 밝은 곳으로 이동해 보안 지원을 요청하세요.",
}
_DANGER_REPLY = {
    "zh": "如有紧迫危险请立即报警，我不能代为报警。",
    "en": "If you are in immediate danger, call the police. I cannot call for you.",
    "ja": "危険が迫っている場合はすぐ警察に通報してください。私は通報できません。",
    "ko": "위급하면 즉시 경찰에 신고하세요. 저는 대신 신고할 수 없습니다.",
}


def emergency(text: str, lang: str, row: int | None = None) -> FastMatchResult | None:
    if _FIRE.search(text):
        reply = {
            "zh": "请立即向现场人员呼救并联系消防救援。我不能代为拨号。",
            "en": "Alert people nearby and call the fire service immediately. I cannot make calls.",
            "ja": "すぐに周囲に知らせ、消防に通報してください。私は通報できません。",
            "ko": "즉시 주변에 알리고 소방서에 신고하세요. 저는 대신 신고할 수 없습니다.",
        }
        return FastMatchResult("emergency", reply[lang], lang)
    if row == 50 or _MEDICAL.search(text):
        return FastMatchResult("emergency", _MEDICAL_REPLY[lang], lang, faq_id="faq_050")
    door = _DOOR.search(text)
    if row == 52 or door or _SECURITY.search(text):
        if _PUBLIC.search(text) and not door:
            lead = _PUBLIC_REPLY[lang]
        elif door or re.search(r"客房|房间里|in my room|客室|객실", text, re.I):
            lead = _DOOR_REPLY[lang]
        else:
            lead = _DOOR_REPLY[lang] + " " + _PUBLIC_REPLY[lang]
        return FastMatchResult("emergency", lead + " " + _DANGER_REPLY[lang], lang, faq_id="faq_052")
    return None


_ORDINALS = ("ground", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth",
             "ninth", "tenth", "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth",
             "sixteenth", "seventeenth", "eighteenth", "nineteenth", "twentieth", "twenty first", "twenty second")
_CARDINALS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
              "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
              "nineteen", "twenty", "twenty one", "twenty two")
_DIGITS = "零一二三四五六七八九"
_FLOOR = re.compile(
    r"(?P<cn>[零〇一二两三四五六七八九十百]+)\s*(?:楼|层|階|층|f(?![a-z]))|"
    r"(?P<num>\d{1,3})\s*(?:楼|层|階|층|f(?![a-z])|(?:st|nd|rd|th)?[-\s]*floor\b)|"
    r"(?<![a-z0-9])(?:floor|level|[lf])\s*(?P<suffix>\d+)(?![a-z0-9])|\b(?P<en>" + "|".join(_ORDINALS) + r")[-\s]+(?:floor|level)\b|"
    r"\b(?:floor|level)\s+(?P<words>" + "|".join(reversed(_CARDINALS)) + r")\b|"
    r"(?P<ko>[일이삼사오육칠팔구십]+)\s*층|"
    r"地下|负[一二三\d]|지하|basement|mezzanine|楼上|楼下|上の階|下の階|위층|아래층|\b(?:upstairs|downstairs|b\d+)\b", re.I,
)


def without_floors(text: str) -> str:
    return _FLOOR.sub("", unicodedata.normalize("NFKC", text)).strip()


def floors_in(text: str) -> set[int]:
    floors: set[int] = set()
    for match in _FLOOR.finditer(unicodedata.normalize("NFKC", text).lower().replace("twenty-", "twenty ")):
        if match["num"] or match["suffix"]:
            floors.add(int(match["num"] or match["suffix"]))
        elif match["en"]:
            floors.add(_ORDINALS.index(match["en"]))
        elif match["words"]:
            floors.add(_CARDINALS.index(match["words"]))
        elif match["cn"] or match["ko"]:
            token = match["cn"] or match["ko"].translate(str.maketrans("일이삼사오육칠팔구십", "一二三四五六七八九十"))
            token = token.replace("两", "二").replace("〇", "零")
            if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", token):
                a, _, b = token.partition("十")
                floors.add(_DIGITS.index(a or "一") * 10 + _DIGITS.index(b or "零"))
            elif re.fullmatch(r"[零一二三四五六七八九]+", token):
                floors.add(int("".join(str(_DIGITS.index(ch)) for ch in token)))
            else:
                floors.add(-1)
        else:
            floors.add(-1)
    return floors


_MEETING = re.compile(r"会议室|会议厅|宴会厅|会场|会客厅|(?:meeting|conference|banquet)[ -]?(?:room|hall)s?|"
                      r"ballrooms?|reception[ -]rooms?|応接室|会議室|会議場|会議ホール|宴会場|응접실|회의실|회의장|연회장|미팅룸|볼룸", re.I)
_DINING = re.compile(r"餐厅|餐馆|饭店|restaurants?|dining (?:room|hall)|レストラン|食堂|레스토랑|식당", re.I)
_COMPOUND = re.compile(
    r"[?？].*[?？]|"
    r"以及|顺便|顺带|同时|并且|另外|还有|然后|再去|最后去|还想|或者|还是|能否|"
    r"(?:厅|室|房|间|前台|电梯|会议区|早餐|健身房)(?:和|跟|与|及|并|再问|问一下)|"
    r"\b(?:and|also|then|or)\b|それと|それから|ついでに|그리고|또는|추가로", re.I,
)
_DETAIL = re.compile(
    r"报到|价格|多少|几点|时间|预约|预订|可以吃|开票|发票|退房|收费|过敏|忌口|免费|需要什么|需要带|怎么办|"
    r"面积|平方|容纳|可坐|租|推荐|菜单|能不能用|能用吗|怎么用|怎么操作|(?:宴会厅?|四季|年代厅|nian\s*dai hall|年代ホール|ニエンダイホール|녠다이\s*홀)\s*[ABC]\s*(?:厅|区)?|"
    r"(?:禾城会客厅|hecheng (?:hall|reception room|lounge)|禾城応接室|ホーチョン(?:応接室|ホール)|허청\s*(?:홀|응접실))\s*[ABC](?![a-z])|"
    r"\b(?:ballroom|banquet hall)\s+[A-C]\b|宴会場[ABC]|연회장\s*[ABC]|"
    r"打包|外带|可以带走|能带走|带什么|要带证|证件|护照|要钱|押金|怎么收|能办|可以办|能借|能提供|"
    r"几间|几家|几个|哪些|开门|关门|有啥|吃什么|好吃|能坐|有什么|有没有|定制|布置|"
    r"\b(?:when|hours?|price|cost|book|reserve|seats?|menu|available|capacity|open|closed|how many|recommend)\b|"
    r"何時|営業時間|予約|料金|おすすめ|お勧め|何人|子供|何室|何軒|몇 시|예약|시간|가격|추천|몇 명|몇 개|아이와|"
    r"适合|偏好|素食|清真|儿童餐|不吃|带娃|老人|小朋友|(?:\d+|[一二两三四五六七八九十]+)(?:个)?人|"
    r"\b(?:kids?|children|family|vegetarian|vegan|allergic|for (?:two|three|four|\d+))\b", re.I,
)
_DEFERRED = re.compile(
    r"假如|如果|假设|要是|要等|等会|等一会|一会儿|稍后|待会|明天|明早|明晚|后天|下周|今晚|晚点|"
    r"过.{0,4}(?:分钟|小时)|(?:\d+|[一二两三四五六七八九十]+)(?:点钟?|分钟后|小时后|[:：]\d\d)|"
    r"\b(?:tomorrow|later|tonight|next week|after|if|in \d+ (?:minutes?|hours?)|at \d+)\b|"
    r"明日|明後日|後で|あとで|もし|내일|나중에|잠시 후|만약", re.I,
)


def complex_request(text: str) -> bool:
    if _COMPOUND.search(text) or navigation_question(text):
        return True
    parts = [s.strip() for s in re.split(r"[，,。；;?？!！、]", text) if s.strip()]
    substantive = [p for p in parts if not re.fullmatch(
        r"请问|请问一下|你好|您好|谢谢[你您]?|麻烦你了|hello|hi|please|thank you|thanks|excuse me|すみません|감사합니다",
        p, re.I,
    )]
    return len(substantive) > 1


def navigation_question(text: str) -> bool:
    return bool(_DETAIL.search(text) or _DEFERRED.search(text) or re.search(
        r"或者|还是|不要|不是要去|请问能否|能不能用|需要带|是否有|"
        r"旁边|旁的|隔壁|对面|附近|外面|[前后左右](?:面|边|侧|方)的|酒店外|别的|其他|其它|"
        r"\b(?:next to|beside|opposite|nearby|near|outside|another|other)\b|"
        r"の隣|のそば|の近く|の向かい|近くの|別の|옆|근처|맞은편|다른|"
        r"\b(?:or|instead of|not to|if i|can i use)\b|ではなく|じゃなく|말고|아니라", text, re.I,
    ))


def venue_category(text: str) -> str | None:
    if _MEETING.search(text):
        return "meeting"
    if _DINING.search(text):
        return "dining"
    return None


def floor_reply(text: str) -> bool:
    """A floor selection by itself, without a new request or a different venue."""
    return bool(floors_in(text) and re.fullmatch(
        r"(?:那|就|我|要|去|的|呢|吧|啊|请问|是|please|the|on|what about|は|です|요|이요|[\s,.!?。])*",
        without_floors(text), re.I,
    ))


def venue_context(history: list[dict[str, str]]) -> str:
    """Link a short floor-only answer to the preceding venue question in this live session."""
    if len(history) < 2:
        return ""
    latest = history[-2]["content"]
    if len(history) >= 4 and floor_reply(latest):
        previous = history[-4]["content"]
        if venue_category(previous) or re.search(r"包[厢间]|吃饭|用餐|private dining room|個室|별실", previous, re.I):
            floor = " ".join(m[0] for m in _FLOOR.finditer(unicodedata.normalize("NFKC", latest)))
            return without_floors(previous).rstrip("。？?.!！") + " " + floor
    return latest


def protected_answer(row: int, answer: str) -> str:
    """Guest-facing constraints take priority over verbatim quotation of the source."""
    if row == 27:
        return ("请提前告知前台或餐厅您的忌口。过敏请在用餐前向餐厅核实配料和交叉接触风险，"
                "不能保证完全不含过敏原。")
    if row in (35, 36):
        return (answer.split("，建议填写")[0].rstrip("。") + "。配送请联系前台安排送物机器人，"
                "我不能代送。收件信息请只在下单页面私下填写，不要在这里说出。")
    if row in (24, 25):
        return answer + "刚好处于身高分界时，请向前台核实。"
    return answer


_STAY = re.compile(r"入住|到店|住.{0,4}晚|续住|预订|订单|check[- ]?in|arrival|booking|nights?|"
                   r"チェックイン|宿泊|泊|체크인|숙박|박", re.I)
_CHECKOUT = re.compile(r"退房(?!后|以后|之后|当日)|check[- ]?out|チェックアウト|체크아웃", re.I)
_EARLY_ARRIVAL = re.compile(
    r"(?:凌晨|半夜)[^，。！？,!?]{0,10}(?:入住|到店|到酒店)|(?:入住|到店)(?:时间)?(?:是|在)?凌晨|"
    r"(?:midnight|early morning) (?:check[- ]?in|arrival)|(?:check[- ]?in|arriv\w*) (?:at |in the )?(?:midnight|early morning)|"
    r"(?:早朝|深夜).{0,8}チェックイン|새벽.{0,8}체크인", re.I,
)
_OTHER_STAY = re.compile(
    r"不是凌晨|并非凌晨|凌晨(?:[六七八九十]|0?[6-9]|1\d)(?:点|时|:)|"
    r"延迟|延期|续住|多晚|(?:\d+|[一二两三四五六七八九十几]+)晚|"
    r"\b(?:late checkout|extend|nights?|not at midnight)\b|泊|延長|연장|박", re.I,
)
_UNSUPPORTED_TIME = re.compile(
    r"次日|第二天|翌日|次の日|next day|following day|다음 날|中午|正午|noon|"
    r"(?:\d{1,2}|[一二两三四五六七八九十]+)(?:[:：]\d\d|点|時|시)|\d+\s*(?:am|pm)\b", re.I,
)


def has_stay_context(text: str) -> bool:
    return bool(_STAY.search(text))


def general_checkout(text: str, previous: str) -> bool:
    """Only carry an early-arrival condition from an immediately relevant stay question."""
    if not _CHECKOUT.search(text):
        return False
    context = text
    if not has_stay_context(text) and has_stay_context(previous):
        context = previous + " " + text
    return bool(_OTHER_STAY.search(context) or not _EARLY_ARRIVAL.search(context))


# Questions where a nearby fact in the sources is easily mistaken for a different service.
# Preserve supported explanations, but never let the model invent a policy or prove absence.
_EVIDENCE_GAPS = (
    (r"室内.{0,4}(?:泳池|游泳池)|恒温泳池|indoor pool|屋内プール|실내 수영장", r"泳池|游泳池|pool|プール|수영장"),
    (r"(?:充电桩|充电车位|汽车充电|电车充电|新能源.{0,4}充电).{0,8}(?:费|钱|价格)|(?:免费|收费).{0,5}充电", r"充电|电费"),
    (r"(?:自助.{0,4}机|入住机).{0,12}护照|护照.{0,12}(?:自助.{0,4}机|入住机)", r"自助|机器|入住机"),
    (r"行李.{0,5}寄存|寄存.{0,4}行李|luggage storage|荷物預かり|수하물 보관", r"行李|寄存|luggage|荷物|수하물"),
)
_UNCERTAIN = re.compile(r"未收录|未提及|未说明|未明确|无法确认|暂无.{0,5}(?:资料|信息)|没有.{0,5}(?:资料|信息)|"
                        r"不确定|不清楚|not (?:listed|confirmed)|cannot confirm|未確認|確認でき|확인되지", re.I)
_VERIFY = {
    "zh": "这项信息在现有资料中没有明确说明，请向前台核实。",
    "en": "I cannot confirm this from the hotel information. Please check with reception.",
    "ja": "資料では確認できませんので、フロントにお尋ねください。",
    "ko": "자료에서 확인되지 않는 사항입니다. 프런트에 문의해 주세요.",
}


def evidence_gaps(text: str, *, missing_private_room: bool = False) -> list[str]:
    gaps = [topic for question, topic in _EVIDENCE_GAPS if re.search(question, text, re.I)]
    if missing_private_room:
        gaps.append(r"包[厢间]|vip\s*\d+")
    return gaps


def guard_unverified_reply(reply: str, topics: list[str], lang: str) -> str:
    if not topics or not reply:
        return reply
    sentences = [s for s in re.split(r"(?<=[。！？!?;；，,])|(?<=\.)\s+", reply) if s.strip()]
    keep = []
    for sentence in sentences:
        if any(re.search(topic, sentence, re.I) for topic in topics):
            if _UNCERTAIN.search(sentence):
                keep.append(sentence)
        elif len(sentences) > 1 and re.search(
            r"早餐|停车|前台登记|健身房|餐厅|晚餐|嬉水池|乐园|茶歇|洗衣房|下午茶|会议室|酒店支持.{0,4}护照|"
            r"breakfast|parking|gym|laundry|restaurant|朝食|駐車|レストラン|조식|주차|레스토랑", sentence, re.I,
        ):
            keep.append(sentence)
    if not any(_UNCERTAIN.search(s) for s in keep):
        keep.append(_VERIFY[lang])
    return " ".join(keep)


def guard_checkout_reply(reply: str, fallback: str) -> str:
    """Retain independently answered topics in a compound reply."""
    if not _UNSUPPORTED_TIME.search(reply):
        return reply
    parts = [p for p in re.split(r"(?<=[。！？!?;；，,])|(?<=\.)\s+", reply) if p.strip()]
    kept = []
    for i, part in enumerate(parts):
        checkout = _CHECKOUT.search(part) or (i and _CHECKOUT.search(parts[i - 1]))
        other_topic = re.search(r"早餐|餐厅|晚餐|健身房|breakfast|restaurant|朝食|조식", part, re.I)
        if _UNSUPPORTED_TIME.search(part) and (_CHECKOUT.search(part) or (not other_topic and (checkout or len(parts) == 1))):
            continue
        kept.append(part)
    if len(kept) == len(parts):
        return reply
    return " ".join(kept + [fallback]).strip()


def simple_venue_lookup(text: str) -> bool:
    """Only bare category, wayfinding or guide requests merit an immediate clarification."""
    stripped = without_floors(text)
    if re.fullmatch(r"(?:请问|你好|您好|请问一下|酒店|大堂|的|想去|我想去|我要去|去|到|[\s,。!?])*"
                    r"(?:会议室|会议厅|宴会厅|会客厅|会场|餐厅|餐馆|饭店|食堂|会議室|会議場|宴会場|レストラン|"
                    r"회의실|회의장|연회장|레스토랑|식당|(?:meeting|conference|banquet) (?:hall|room)|ballroom|restaurant)"
                    r"(?:呢|啊|呀|[\s。!?])*", stripped, re.I):
        return True
    return bool(re.search(
        r"在哪|哪[里儿]|几楼|几层|怎么走|怎么去|位置|带我|领我|送我|带路|想去|要去|"
        r"\b(?:where|which (?:floor|meeting|conference|banquet|restaurant)|how (?:can|do) i get|take me|guide me|lead me|escort me|show me|(?:want|like) to go)\b|"
        r"どこ|どちら|何階|案内|連れて|行き方|行きたい|어디|몇 층|안내|데려|어떻게 가|가고 싶", text, re.I,
    ))


def clarify(kind: str, lang: str, floors: set[int], venues: dict[int, list[str]]) -> FastMatchResult:
    if len(floors) == 1 and min(floors) > 0:
        level = min(floors)
        names = venues.get(level, [])
        intro = f"{level}楼有{'、'.join(names)}。" if names else f"我暂时查不到{level}楼对应的场所。"
        replies = {
            "zh": intro + "请问您要找的具体名称是？",
            "en": f"Which venue on floor {level} do you mean? Could you tell me its name?",
            "ja": f"{level}階のどちらをお探しですか。施設名を教えていただけますか。",
            "ko": f"{level}층에서 찾으시는 장소의 이름을 알려 주시겠어요?",
        }
    elif kind == "meeting":
        replies = {
            "zh": "请问您要去哪一个会议或宴会厅？告诉我厅名或楼层就可以。",
            "en": "Which meeting or banquet room do you mean? Please tell me the name or floor.",
            "ja": "どの会議室・宴会場をお探しですか。会場名か階を教えてください。",
            "ko": "어느 회의실이나 연회장을 찾으세요? 이름이나 층을 알려 주세요.",
        }
    else:
        replies = {
            "zh": "请问您想去哪家餐厅？可以告诉我餐厅名称或楼层吗？",
            "en": "Which restaurant do you mean? Please tell me its name or floor.",
            "ja": "どのレストランをお探しですか。店名か階を教えてください。",
            "ko": "어느 식당을 찾으세요? 이름이나 층을 알려 주세요.",
        }
    return FastMatchResult("clarify", replies[lang], lang)


GUIDE_BLOCKED = {
    "zh": "我只能带您前往一楼已标定的点位。请确认目的地的具体名称和楼层，或请前台协助。",
    "en": "I can only guide you to mapped lobby stops. Please confirm the venue name and floor or ask reception.",
    "ja": "ご案内は1階の登録地点に限られます。目的地の名称と階をお知らせいただくか、フロントにお尋ねください。",
    "ko": "1층에 등록된 지점까지만 안내할 수 있습니다. 장소 이름과 층을 확인하거나 프런트에 문의해 주세요.",
}
