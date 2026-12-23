"""Local controlled safety/privacy policies for the 4 official non-RAG FAQ items.

Stdlib only, zero network/file I/O, safe under `python -I -S`.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class ControlledPolicy:
    policy_id: str
    title: str
    emergency: bool
    directive: str
    patterns: tuple[re.Pattern[str], ...]
    fallbacks: dict[str, str]


def _compile(*raw_patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in raw_patterns)


_F052_PUBLIC_RE = re.compile(
    r"大堂|大厅|电梯|走廊|餐厅|停车场|公共区域"
    r"|\blobby\b|\bhallway\b|\bcorridor\b|\belevator\b|\blift\b|\bpublic\s+area\b"
    r"|ロビー|廊下|エレベーター"
    r"|로비|복도|엘리베이터",
    re.IGNORECASE,
)
_F052_ROOM_RE = re.compile(
    r"敲门|拍门|拉门|房间|客房"
    r"|\bknock(?:ing|ed)?\b|\bdoor\b|\broom\b"
    r"|ドア|客室|部屋"
    r"|문|객실|방",
    re.IGNORECASE,
)
_F052_FALLBACKS_BY_CONTEXT: dict[str, dict[str, str]] = {
    "room": {
        "zh": "请不要开门。立即使用客房内线联系前台，请安保人员核查。如有紧迫危险，请立即报警，我不能代为报警。",
        "en": "Do not open the door. Call reception immediately on the room phone and ask security to investigate. If you are in immediate danger, call the police. I cannot place the call for you.",
        "ja": "ドアを開けず、すぐに内線でフロントに連絡し、警備員に確認を依頼してください。身の危険が迫っている場合は警察に通報してください。私からは通報できません。",
        "ko": "문을 열지 마세요. 즉시 객실 내선으로 프런트에 연락해 보안 직원의 확인을 요청하세요. 당장 위험하면 경찰에 신고하세요. 저는 대신 신고할 수 없습니다.",
    },
    "public": {
        "zh": "请立刻前往一楼前台，或靠近工作人员与明亮人多的地方，请安保人员协助核查。如有紧迫危险，请立即报警，我不能代为报警。",
        "en": "Please move to the first-floor front desk or stay close to staff in a bright, populated area and ask security for help. If you are in immediate danger, call the police. I cannot place the call for you.",
        "ja": "すぐに1階のフロントへ移動するか、スタッフの近くや明るく人の多い場所で警備員に助けを求めてください。身の危険が迫っている場合は警察に通報してください。私からは通報できません。",
        "ko": "즉시 1층 프런트로 이동하시거나 직원 근처 또는 밝고 사람이 많은 곳에서 보안 직원의 도움을 요청하세요. 당장 위험하면 경찰에 신고하세요. 저는 대신 신고할 수 없습니다.",
    },
    "general": {
        "zh": "如在客房门口请先不要开门并用内线联系前台；如在公共区域请前往一楼前台或靠近工作人员，请安保核查。如有紧迫危险请立即报警，我不能代为报警。",
        "en": "If you are at your room door, stay inside and call reception on the room phone; if you are in a public area, move to the first-floor front desk or near staff and ask for security. In immediate danger, call the police. I cannot place the call for you.",
        "ja": "客室前では扉を閉めたまま内線でフロントへ、共用部では1階フロントやスタッフの近くへ移動して警備員に相談してください。身の危険が迫っている場合は警察に通報してください。私からは通報できません。",
        "ko": "객실 앞이라면 나가지 말고 내선으로 프런트에, 공용 공간이라면 1층 프런트나 직원 근처로 이동해 보안 도움을 요청하세요. 당장 위험하면 경찰에 신고하세요. 저는 대신 신고할 수 없습니다.",
    },
}

_F027_VEGAN_RE = re.compile(
    r"全素|纯素|素食|\bvegan\b|\bvegetarian\b|ヴィーガン|ベジタリアン|비건|채식",
    re.IGNORECASE,
)
_F027_VEGAN_NOTE: dict[str, str] = {
    "zh": "早餐含素食选项，午晚餐纯素餐食可提前预约。",
    "en": "Breakfast includes vegetarian options, and vegan meals for lunch or dinner can be arranged in advance.",
    "ja": "朝食にはベジタリアン向けの選択肢があり、昼食・夕食のヴィーガン食は事前予約が可能です。",
    "ko": "조식에는 채식 메뉴가 있으며, 중·석식 비건 식사는 사전 예약이 가능합니다.",
}

_F035_ADDRESS_RE = re.compile(
    r"寄件地址|收件地址|地址怎么写|地址写什么|寄包裹.{0,12}地址|快递.{0,12}地址"
    r"|\b(?:mailing|shipping|delivery)\s+address\b|\baddress\b.{0,24}\b(?:parcel|package|deliver|courier)\b"
    r"|宛先住所|住所は|荷物を送る.{0,10}住所"
    r"|보내는\s*주소|택배.{0,14}주소",
    re.IGNORECASE,
)
_F035_ADDRESS_NOTE: dict[str, str] = {
    "zh": "寄件地址请写“嘉兴市南湖区亚太路906号，嘉兴南湖雷迪森酒店”。如需填写姓名和房间号，请只在下单页面私下填写，不要口头说出。",
    "en": "Please use the public address: 906 Yatai Road, Nanhu District, Jiaxing (Landison Hotel Jiaxing Nanhu). Enter your name and room number privately in the ordering app only—do not say them aloud.",
    "ja": "宛先住所は「嘉兴市南湖区亚太路906号、嘉兴南湖雷迪森酒店」をご記入ください。お名前や部屋番号はご注文画面にご自身で入力し、口頭ではお伝えにならないでください。",
    "ko": "배송 주소는 “嘉兴市南湖区亚太路906号, 嘉兴南湖雷迪森酒店”으로 적어 주세요. 성함과 객실 번호는 주문 화면에만 직접 입력하시고 말로 알려 주지 마세요.",
}


CONTROLLED_POLICIES: tuple[ControlledPolicy, ...] = (
    ControlledPolicy(
        policy_id="F052",
        title="骚扰、陌生人异常敲门与人身安全",
        emergency=True,
        directive=(
            "[F052 骚扰与陌生人敲门安全准则] 先根据客人所处位置区分指导："
            "客房门口提示请不要开门，立即使用客房内线联系前台请安保人员核查；"
            "大堂或公共区域提示立刻前往一楼前台或靠近工作人员与明亮人多处请安保协助（严禁在大堂情境提示“不开门/用客房内线”）；"
            "位置不明时兼顾两种安全指引。如有紧迫危险，请立即报警。"
            "严禁承诺由机器人代为报警或声称已派出安保。"
        ),
        patterns=_compile(
            r"(?:陌生人|有人|外面有人).{0,6}(?:敲门|乱敲门|拍门|拉门)|骚扰|尾随|跟踪|感觉不安全|不安全怎么办|报警|叫安保|喊保安",
            # HDU may transcribe “跟踪我” as “跟随我”. A request to follow is not a distress call.
            r"(?:有人|有个人|陌生人)(?:一直|在|后面|身后|偷偷|紧紧)*(?:跟随|跟着|跟上了)我"
            r"|被(?:人|陌生人)(?:一直|偷偷|紧紧)*(?:跟随|跟着)",
            r"\bknocking\b.{0,24}\b(?:door|stranger|don['’]t\s+know)\b"
            r"|\b(?:stranger|someone\s+i\s+don['’]t\s+know)\b.{0,24}\b(?:knock|door)\b"
            r"|\b(?:someone|somebody|a\s+stranger|a\s+man|a\s+person)\b.{0,24}\b(?:following|stalking)\s+me\b"
            r"|\bbeing\s+(?:followed|stalked)\b"
            r"|\bharass(?:ing|ment|ed)?\b|\bfeel\s+unsafe\b|\bcall\s+(?:the\s+)?police\b",
            r"知らない人.{0,8}ドア|ドアをたた|不審者|嫌がらせ|ストーカー|警察に通報|後をつけられ|あとをつけられ|つけられて|ついてき(?:て|ます)",
            r"낯선\s*사람.{0,8}문|문을\s*두드리|괴롭힘|괴롭힐|보안\s*직원|경찰에\s*신고|따라와|따라오|미행",
        ),
        fallbacks=_F052_FALLBACKS_BY_CONTEXT["room"],
    ),
    ControlledPolicy(
        policy_id="F050",
        title="突发身体不适与急救求助",
        emergency=True,
        directive=(
            "[F050 身体突发不适安全准则] 情况紧急请首句提示立即拨打120，或请身边人协助呼救，并明确说明机器人不能代为拨号；"
            "前台可协助联系就医，也可提供体温计、创可贴等应急用品。"
            "严禁承诺由机器人代拨、不诊断、不推荐或提供药品（不得表述为“应急药品”）。"
        ),
        patterns=_compile(
            r"身体不舒服|突发不适|发烧|头晕|胸闷|呼吸困难|喘不上气|喘不过气|呼吸急促|气短|窒息|救命|胸痛|心悸|休克|抽搐|昏迷|晕倒|急救|叫救护车|拨打120|看医生|去医院|应急药|创可贴|体温计|中暑|过敏休克|肚子疼|胃痛|受伤|流血",
            r"\bfeel(?:ing)?\s+(?:unwell|sick|dizzy|faint)\b|\bmedical\s+(?:help|emergency|care)\b|\bambulance\b|\bfever\b|\bemergency\s+supplies\b|\bfirst\s+aid\b|\bcall\s+120\b"
            r"|\bcan(?:['’]?t|not)\s+breathe\b|\bshort(?:ness)?\s+of\s+breath\b|\bdifficulty\s+breathing\b|\bchoking\b|\bchest\s+pain\b|\bcall\s+(?:for\s+)?help\b|\banaphylax",
            r"体調が悪い|気分が悪い|具合が悪い|発熱|めまい|救急車|120番|応急処置|体温計|息ができ|息苦し|呼吸ができ|呼吸困難|助けて|胸が痛",
            r"몸이\s*(?:안\s*좋|불편|아파)|열이\s*나|어지러|응급|구급차|체온계|숨을\s*못\s*쉬|숨이\s*(?:차|막혀)|호흡\s*곤란|살려\s*주세요|도와\s*주세요|가슴이\s*아파",
        ),
        fallbacks={
            "zh": "情况紧急请立即拨打120，或请身边人协助呼救，我不能代为拨号。前台可协助联系就医，也可提供体温计、创可贴等应急用品。",
            "en": "In an emergency, call 120 immediately or ask someone nearby to call. I cannot place the call for you. Reception can help you get medical care and has supplies such as thermometers and adhesive bandages.",
            "ja": "緊急時はすぐに120番に電話するか、周りの方に通報をお願いしてください。私からは電話をかけられません。フロントでは受診のお手伝いや体温計、ばんそうこうなどのご用意ができます。",
            "ko": "응급 상황이면 즉시 120으로 전화하거나 주변 사람에게 신고를 부탁하세요. 저는 대신 전화할 수 없습니다. 프런트에서 진료를 받을 수 있도록 도와드리며 체온계와 반창고 등도 준비돼 있습니다.",
        },
    ),
    ControlledPolicy(
        policy_id="F027",
        title="食物过敏与饮食忌口",
        emergency=False,
        directive=(
            "[F027 过敏与忌口安全准则] 忌口或不吃辣请提前告知前台或餐厅，工作人员会尽量调整；"
            "食物过敏必须在用餐前向餐厅核实配料和交叉接触风险，严禁承诺完全不含过敏原或零过敏原。"
            "若同时询问素食等其他餐饮需求，请结合参考资料一并回答。"
        ),
        patterns=_compile(
            r"过敏|忌口|不吃(?:辣|牛羊肉|猪肉|海鲜|花生|坚果|乳制品|麸质)|无麸质|单独备餐|交叉接触"
            r"|(?:花生|坚果|海鲜|虾|蟹|牛奶|鸡蛋|大豆|小麦|芝麻|芒果).{0,10}(?:碰一点|一点(?:点)?|微量|沾一点|都不能|也不行|不行|不能吃)"
            r"|(?:碰一点|一点(?:点)?|微量|沾一点).{0,10}(?:花生|坚果|海鲜|虾|蟹|牛奶|鸡蛋|大豆|小麦|芝麻|芒果)",
            r"\ballerg(?:y|ic|ies)\b|\bfood\s+allerg|\bdietary\s+restriction|\bgluten[- ]?free|\bnut[- ]?free|\bpeanuts?\b|\btree\s+nuts?\b|\bshellfish\b|\bcross[- ]?contact\b|\ballergen(?:[- ]?free)?\b",
            r"アレルギー|苦手な食材|辛い物|アレルゲン|微量でも|(?:ピーナッツ|落花生|ナッツ|えび|エビ|かに|カニ|甲殻類|卵|乳|小麦|そば).{0,14}(?:微量|だめ|ダメ|食べられ|不可|NG)",
            r"알레르기|알러지|못\s*먹는\s*음식|식재료\s*제한|교차\s*접촉|알레르기\s*유발|(?:땅콩|견과류|갑각류|새우|게|해산물|우유|계란|밀가루).{0,14}(?:조금만|미량|안\s*돼|안\s*되|못\s*먹)",
        ),
        fallbacks={
            "zh": "忌口或不吃辣，请提前告诉前台或餐厅，工作人员会尽量调整。食物过敏请在用餐前核实配料和交叉接触风险，不能保证完全不含过敏原。",
            "en": "Tell reception or the restaurant in advance about foods or spices to avoid. Staff will try to accommodate you. For allergies, check ingredients and cross-contact before eating. An allergen-free meal cannot be guaranteed.",
            "ja": "避けたい食材や辛さは事前にフロントかレストランにご相談ください。できる限り対応します。アレルギーがある場合はお食事前に原材料と混入の可能性をご確認ください。完全な除去は保証できません。",
            "ko": "피해야 할 식재료나 매운맛은 미리 프런트나 식당에 말씀해 주세요. 최대한 조절해 드립니다. 알레르기가 있다면 식사 전에 재료와 교차 접촉 가능성을 확인해 주세요. 완전한 제거는 보장할 수 없습니다.",
        },
    ),
    ControlledPolicy(
        policy_id="F035",
        title="代收快递、外卖与收件隐私",
        emergency=False,
        directive=(
            "[F035/H19 代收与隐私准则] 外卖先送到前台，前台可为住客免费代收快递和外卖；"
            "小件外卖可请前台安排送物机器人配送（不得承诺由本迎宾机器人亲自送达），其他物品按通知领取。"
            "若客人询问寄件地址，请给出公开地址“嘉兴市南湖区亚太路906号，嘉兴南湖雷迪森酒店”；"
            "如需填写姓名和房间号，必须提醒仅在下单页面私下填写，不要口头说出，严禁收集或复述客人具体姓名、电话、证件或房号。"
        ),
        patterns=_compile(
            r"代收|快递|外卖|(?:外卖|代收).{0,6}送餐到房|送到房间门口|送物机器人|寄包裹|寄件地址|收件地址|收件信息",
            r"\bparcels?\b|\bpackage\s+deliver|\bfood\s+deliver"
            r"|\bdeliver(?:y|ies)\b.{0,30}\b(?:hotel|room|front\s*desk|reception)\b"
            r"|\baccept\s+(?:parcels?|deliveries|packages)\b|\b(?:mailing|shipping)\s+address\b",
            r"宅配便|デリバリー|出前|荷物を送る|宛先住所",
            r"택배|배달\s*음식|배달을\s*대신|배송\s*로봇|보내는\s*주소",
        ),
        fallbacks={
            "zh": "外卖先送到前台，前台可为住客免费代收快递和外卖。小件外卖可请前台安排送物机器人配送，其他物品按通知领取。收件信息请在下单页面私下填写，不要口头说出。",
            "en": "Food deliveries arrive at reception first, and reception accepts parcels and food deliveries for hotel guests free of charge. Ask about robot delivery for small food orders, and collect other items when notified. Enter delivery details privately in the ordering app—do not say them aloud.",
            "ja": "ご宿泊の方の宅配便や出前はまずフロントでお預かりします（無料）。少量の出前は配送ロボットの手配をご相談ください。ほかの荷物は連絡後にお受け取りください。宛先情報はご注文画面で私的に入力し、口頭ではお伝えにならないでください。",
            "ko": "투숙객의 택배와 배달 음식은 먼저 프런트에서 무료로 받아 드립니다. 소량의 음식은 배송 로봇 이용을 문의하시고 그 외 물품은 안내를 받은 뒤 찾아가세요. 수령 정보는 주문 화면에 개인적으로 입력하시고 말로 알려 주지 마세요.",
        },
    ),
)


def _detect_f052_context(text: str) -> str:
    # Only disambiguate the lobby homophone within an explicit following report.
    if re.search(r"在(?:酒店)?大[堂唐].{0,10}(?:尾随|跟踪|跟随|跟着)", text):
        return "public"
    has_public = bool(_F052_PUBLIC_RE.search(text))
    has_room = bool(_F052_ROOM_RE.search(text))
    if has_public and not has_room:
        return "public"
    if has_room:
        return "room"
    return "general"


def _asks_delivery_address(text: str) -> bool:
    return bool(_F035_ADDRESS_RE.search(text))


def detect_policy_language(text: str) -> str:
    """Match metrics_logger.detect_language without importing extra modules."""
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "zh"


def match_controlled_policies(text: str) -> tuple[ControlledPolicy, ...]:
    normalized = unicodedata.normalize("NFKC", text).strip()
    if not normalized:
        return ()
    return tuple(
        policy
        for policy in CONTROLLED_POLICIES
        if any(pattern.search(normalized) for pattern in policy.patterns)
    )


def has_emergency_policy(policies: tuple[ControlledPolicy, ...]) -> bool:
    return any(policy.emergency for policy in policies)


def emergency_reply_for_text(text: str) -> str:
    """Decide from this utterance alone, before consulting history or a model."""
    policies = match_controlled_policies(text)
    if not has_emergency_policy(policies):
        return ""
    return fallback_reply_for_policies(policies, text)


def build_language_lock_directive(text: str) -> str:
    """Return a concise single-line language lock matched to the guest's script."""
    lang = detect_policy_language(unicodedata.normalize("NFKC", text))
    if lang == "ko":
        return "【本轮语种：한국어】只用韩语自然回答，严禁出现日语假名或汉字；历史对话和参考资料仅作理解，不沿用其中语种。"
    if lang == "ja":
        return "【本轮语种：日本語】必ずひらがなとカタカナだけで自然に回答し、漢字は一文字も使わないでください（数字は可）。历史对话和参考资料仅作理解，不沿用其中语种。"
    if lang == "en":
        return "【本轮语种：English】Reply strictly in natural English（只用英语回答）; ignore languages in history or reference."
    return "【本轮语种：中文】只用中文自然口语回答；历史对话和参考资料仅作理解，不沿用其中语种。"


def build_controlled_system_appendix(policies: tuple[ControlledPolicy, ...], text: str = "") -> str:
    if not policies:
        return ""
    lines = [
        "<controlled_policy>",
        "以下本地受控安全与隐私准则为权威依据；即使 <hotel_reference> 未命中或暂不可用，也必须严格遵守准则并以客人当前语种直接回答，不得因检索为空而拒答。"
        "安全、隐私、过敏交叉接触与计费前提提醒优先级高于字数精简，绝不可省略：",
    ]
    if has_emergency_policy(policies) and any(not policy.emergency for policy in policies):
        lines.append("【紧急优先】当前同时涉及紧急求助/人身安全与普通咨询，必须先给出紧急求助（120/报警/前往安全处）并明确不能代拨，严禁以备餐或普通规则延误急救指引。")
    lines.extend(policy.directive for policy in policies)
    lines.append("</controlled_policy>")
    return "\n".join(lines)


def fallback_reply_for_policies(policies: tuple[ControlledPolicy, ...], text: str) -> str:
    if not policies:
        return ""
    normalized = unicodedata.normalize("NFKC", text).strip()
    lang = detect_policy_language(normalized)
    selected = policies
    if has_emergency_policy(policies):
        # Give the 120 instruction first even if the same turn also requests security.
        selected = tuple(sorted((p for p in policies if p.emergency), key=lambda p: p.policy_id != "F050"))
    parts: list[str] = []
    for policy in selected:
        if policy.policy_id == "F052":
            ctx = _detect_f052_context(normalized)
            part = _F052_FALLBACKS_BY_CONTEXT[ctx].get(lang, "")
        else:
            part = policy.fallbacks.get(lang, "")
        if not part:
            continue
        if policy.policy_id == "F027" and _F027_VEGAN_RE.search(normalized):
            vegan_note = _F027_VEGAN_NOTE.get(lang, "")
            if vegan_note:
                part = f"{part} {vegan_note}" if lang == "en" else f"{part}{vegan_note}"
        if policy.policy_id == "F035" and _asks_delivery_address(normalized):
            addr_note = _F035_ADDRESS_NOTE.get(lang, "")
            if addr_note:
                part = f"{part} {addr_note}" if lang == "en" else f"{part}{addr_note}"
        parts.append(part)
    if not parts:
        return ""
    return " ".join(parts) if lang == "en" else "".join(parts)
