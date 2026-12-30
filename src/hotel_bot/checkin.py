"""Guest-reported kiosk progress. No device events, identity data or booking mutations."""

from __future__ import annotations

import re
import unicodedata


LANGUAGES = ("zh", "en", "ja", "ko")
LANG_LABELS = dict(zip(LANGUAGES, ("中文", "英语", "日语", "韩语")))
STEP_LABELS = {
    "welcome_kiosk": "询问是否需要陪护",
    "scan_id": "证件读取指引",
    "face_verify": "核验静候",
    "take_card": "取卡指引",
    "elevator_offer": "询问电梯带路",
    "completed": "陪护结束",
}
CHECKIN_HEAD_SCREEN = {
    "welcome_kiosk": "hotel_expr_welcome",
    "scan_id": "hotel_expr_guiding",
    "face_verify": "hotel_expr_listening",
    "take_card": "hotel_expr_smile",
    "elevator_offer": "hotel_expr_happy",
    "completed": "hotel_expr_happy",
    "handoff": "hotel_expr_apology",
}
HELP_REASONS = {
    "guest_request": "宾客请求人工协助",
    "id_read": "宾客反馈证件读取困难",
    "verification": "宾客反馈核验遇到困难",
    "card": "宾客反馈未取到房卡",
    "booking": "宾客反馈未找到预订",
    "payment": "宾客反馈支付遇到困难",
    "kiosk": "宾客反馈自助机无法操作",
    "staff_request": "现场工作人员请求协助",
}


def _lines(zh: str, en: str, ja: str, ko: str) -> dict[str, str]:
    return dict(zip(LANGUAGES, (zh, en, ja, ko)))


PROMPTS = {
    "manual_start": _lines(
        "如果您已在自助入住机旁，请按屏幕提示操作，刷脸前告诉我。需要分步讲解吗？",
        "If you’re at the kiosk, follow the screen and tell me before the face check. Need help with the steps?",
        "自動チェックイン機の前でしたら、画面に従い、顔認証の前にお声がけください。手順をご案内しましょうか？",
        "기기 앞이시면 화면 안내에 따라 진행하시고 얼굴 인증 전에 알려 주세요. 순서대로 도와드릴까요?",
    ),
    "welcome_kiosk": _lines(
        "自助入住机到了。请按屏幕提示操作，刷脸前告诉我。需要我在这里等您，取卡后带您去电梯口吗？",
        "Here’s the kiosk. Follow the screen and tell me before the face check. Shall I wait here and guide you to the elevators once you have your key?",
        "自動チェックイン機です。画面に従い、顔認証の前にお声がけください。ここでお待ちして、カードキーを受け取った後にエレベーターまでご案内しましょうか？",
        "셀프 체크인 기기입니다. 화면 안내에 따라 진행하시고 얼굴 인증 전에 알려 주세요. 여기서 기다렸다가 키를 받으시면 엘리베이터까지 안내해 드릴까요?",
    ),
    "assisted": _lines(
        "我在这里等您。请按屏幕提示操作，要刷脸时请告诉我。可以说“找前台”。需要分步讲解吗？",
        "I’ll wait here. Follow the screen and tell me before the face check. You can ask for the front desk. Need step-by-step help?",
        "ここでお待ちします。画面に従い、顔認証の前にお声がけください。フロントも呼べます。手順をご説明しましょうか？",
        "여기서 기다릴게요. 화면에 따라 진행하시고 얼굴 인증 전에 알려 주세요. 직원도 부를 수 있어요. 순서대로 도와드릴까요?",
    ),
    "scan_id": _lines(
        "请根据屏幕提示选择入住，将证件放在标示的感应区。需要刷脸时请告诉我，也可以随时说“找前台”。",
        "Follow the screen and place your ID on the marked reader. Tell me when it asks for a face check, or ask for the front desk.",
        "画面に従い、身分証を読み取り部に置いてください。顔認証の画面が出たら教えてください。フロントも呼べます。",
        "화면 안내에 따라 신분증을 표시된 곳에 올려 주세요. 얼굴 인증 화면이 나오면 알려 주세요. 프런트에 도움을 요청하셔도 됩니다.",
    ),
    "id_placed": _lines(
        "请按屏幕提示继续。需要刷脸时请先告诉我，取到房卡后可以叫我带路。",
        "Follow the screen. Tell me before a face check, or when you have your key and want directions.",
        "画面に従ってください。顔認証の前や、カードキーを受け取って道案内が必要な時はお声がけください。",
        "화면에 따라 진행해 주세요. 얼굴 인증 전이나 키를 받은 뒤 길 안내가 필요할 때 알려 주세요.",
    ),
    "face_verify": _lines(
        "请按自助机提示操作。我会原地静候，结束后请告诉我“刷脸结束了”。",
        "Please follow the kiosk instructions. I’ll stay still. Tell me when the face check is over.",
        "画面の案内に従ってください。ここで動かずにお待ちします。顔認証が終わったら教えてください。",
        "화면 안내에 따라 진행해 주세요. 움직이지 않고 기다릴게요. 얼굴 인증이 끝나면 알려 주세요.",
    ),
    "take_card": _lines(
        "请以自助机显示为准。若提示取卡，请从出卡口取走房卡，拿到后告诉我。如果没有出卡，可以请前台协助。",
        "Follow the screen. If prompted, collect your room key from the slot and tell me when you have it. I can request staff assistance.",
        "画面に受け取りの案内が出たら、カードキーを取り出して教えてください。出てこない場合はフロントにおつなぎします。",
        "화면에 카드 수령 안내가 뜨면 배출구에서 객실 키를 꺼내고 알려 주세요. 카드가 나오지 않으면 프런트에 도움을 요청할 수 있어요.",
    ),
    "elevator_offer": _lines(
        "请收好证件和房卡。需要我带您去一楼电梯口吗？",
        "Please keep your ID and room key with you. Shall I guide you to the elevators on this floor?",
        "身分証とカードキーをお忘れなく。1階のエレベーター前までご案内しましょうか？",
        "신분증과 객실 키를 챙겨 주세요. 1층 엘리베이터 입구까지 안내해 드릴까요?",
    ),
    "completed": _lines(
        "好的，有需要再叫我。",
        "Of course. Just ask if you need me.",
        "はい、またお声がけください。",
        "네, 필요하시면 다시 불러 주세요.",
    ),
    "returning": _lines(
        "好的，我先回迎宾处。祝您入住愉快！",
        "Of course. I’ll head back to the welcome area. Enjoy your stay!",
        "かしこまりました。お出迎えの場所に戻ります。どうぞごゆっくりお過ごしください。",
        "네, 저는 로비의 안내 위치로 돌아갈게요. 편안한 시간 보내세요.",
    ),
    "end_here": _lines(
        "好的，我会留在原地。",
        "Of course. I’ll stay here.",
        "承知しました。ここで待機します。",
        "네, 여기서 대기할게요.",
    ),
    "wait": _lines(
        "好的，我在这里等您。准备好后请告诉我。",
        "Of course. I’ll wait here. Let me know when you’re ready.",
        "はい、ここでお待ちします。準備ができたらお声がけください。",
        "네, 여기서 기다릴게요. 준비되시면 말씀해 주세요.",
    ),
    "retry": _lines(
        "请按屏幕提示，将证件平放在标示的感应区再试一次。还是读不出来的话，请告诉我。",
        "Please try placing your ID flat on the marked reader again. Tell me if it still doesn’t work.",
        "身分証を読み取り部に平らに置き直してください。まだ読み取れない場合は教えてください。",
        "신분증을 표시된 곳에 평평하게 다시 놓아 주세요. 그래도 읽히지 않으면 알려 주세요.",
    ),
    "handoff": _lines(
        "已在前台看板登记协助工单，等待工作人员接手。请保管好证件，久等无人接手请直接联系一楼前台。",
        "I’ve logged a request on the front desk dashboard. Please keep your ID with you. If no one responds, contact the first-floor front desk directly.",
        "フロントの管理画面にご依頼を登録しました。身分証はお手元にお持ちください。応答がなければ1階フロントへ直接お声がけください。",
        "프런트 화면에 도움 요청을 등록했어요. 신분증을 잘 챙기시고 응답이 없으면 1층 프런트에 직접 문의해 주세요.",
    ),
    "staff_accepted": _lines(
        "前台已接手您的求助，请保管好证件。",
        "The front desk has accepted your request. Please keep your ID with you.",
        "フロントがご依頼を受け付けました。身分証をお手元にお持ちください。",
        "프런트에서 요청을 확인했어요. 신분증을 잘 챙겨 주세요.",
    ),
    "pending": _lines(
        "抱歉，前台工单暂未送达。请直接联系一楼前台，并保管好证件。",
        "Sorry, the request hasn’t reached the dashboard. Please contact the first-floor front desk and keep your ID with you.",
        "依頼を送信できていません。身分証をお持ちのうえ、1階のフロントに直接お声がけください。",
        "도움 요청이 아직 전달되지 않았어요. 신분증을 챙기고 1층 프런트에 직접 문의해 주세요.",
    ),
    "unclaimed": _lines(
        "求助暂时还没有人接手。请保管好证件，直接联系一楼前台。",
        "No one has accepted the request yet. Please keep your ID with you and contact the first-floor front desk directly.",
        "まだ担当者が応答していません。身分証をお持ちのうえ、1階フロントへ直接お声がけください。",
        "아직 요청을 접수한 직원이 없어요. 신분증을 챙기고 1층 프런트에 직접 문의해 주세요.",
    ),
    "guide": _lines(
        "好的，请跟我去一楼电梯口。",
        "Please follow me to the elevators on this floor.",
        "1階のエレベーター前までご案内します。こちらへどうぞ。",
        "1층 엘리베이터 입구까지 안내해 드릴게요. 저를 따라오세요.",
    ),
    "blocked": _lines(
        "目前无法确认安全出发，请联系一楼前台协助。",
        "I can’t confirm it’s safe to leave. Please ask the front desk for help.",
        "安全に出発できるか確認できません。フロントへお声がけください。",
        "안전하게 출발할 수 있는지 확인되지 않았어요. 프런트에 문의해 주세요.",
    ),
    "stop_unconfirmed": _lines(
        "未能确认机器人已停稳。请保持距离，请现场工作人员立即核实，必要时按下硬件急停按钮。",
        "I can’t confirm I’ve stopped. Please keep your distance and have staff check immediately. Use the emergency stop button if needed.",
        "停止を確認できません。距離を取り、すぐに係員に確認を依頼してください。必要な場合は非常停止ボタンを押してください。",
        "정지 여부를 확인할 수 없어요. 거리를 두고 현장 직원에게 즉시 확인을 요청해 주세요. 필요하면 비상 정지 버튼을 눌러 주세요.",
    ),
    "privacy": _lines(
        "我会原地静候。请在核验结束后明确告诉我，或请现场工作人员确认。",
        "I’ll stay still. Please tell me when the face check is over, or ask staff to confirm.",
        "ここで動かずにお待ちします。顔認証の終了をお知らせいただくか、係員にご確認ください。",
        "여기서 움직이지 않고 기다릴게요. 얼굴 인증이 끝나면 알려 주시거나 직원에게 확인해 주세요.",
    ),
    "protect_details": _lines(
        "请不要向我口述个人信息，请按自助机提示操作。",
        "Please keep your personal details private and follow the kiosk screen.",
        "個人情報は口に出さず、チェックイン機の画面に従ってください。",
        "개인 정보는 말씀하지 마시고 기기 화면의 안내를 따라 주세요.",
    ),
    "privacy_closed": _lines(
        "陪护已结束，运动锁仍然开启。请让现场工作人员确认核验区域已安全。需要协助可以说“找前台”。",
        "This session has ended. Motion is locked until staff check the area. For help, say “call the front desk”.",
        "ご案内は終了しました。係員が安全を確認するまで移動はロックされています。お困りの際は「フロントを呼んで」とお伝えください。",
        "안내가 끝났어요. 직원이 안전을 확인할 때까지 이동이 잠겨 있어요. 도움이 필요하시면 ‘프런트 직원을 불러 주세요’라고 말씀해 주세요.",
    ),
    "staff_finished": _lines(
        "前台已结单，运动锁仍然开启。如需继续协助，请直接联系现场工作人员。",
        "The front desk has closed the request. Motion is still locked. Please contact staff directly for further help.",
        "フロントで対応が完了しています。移動は引き続きロックされています。引き続きお困りの場合は係員に直接お声がけください。",
        "프런트에서 요청 처리를 마쳤어요. 이동은 계속 잠겨 있어요. 더 필요하신 사항은 현장 직원에게 직접 문의해 주세요.",
    ),
    "clarify": _lines(
        "需要讲解可以说“怎么操作”，需要工作人员可以说“找前台”。",
        "For instructions, ask “how do I use this?” For staff, say “call the front desk”.",
        "「使い方を教えて」または「フロントを呼んで」とお伝えください。",
        "‘방법을 알려 주세요’ 또는 ‘직원을 불러 주세요’라고 말씀해 주세요.",
    ),
    "offer_again": _lines(
        "如需带路，请说“带我去电梯口”。不需要可以说“不用了”。",
        "Say “take me to the elevators” if you’d like a guide, or “no thanks” to finish.",
        "「エレベーターまで案内して」または「結構です」とお答えください。",
        "‘엘리베이터까지 안내해 주세요’ 또는 ‘괜찮아요’라고 말씀해 주세요.",
    ),
}


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("’", "'")
    text = re.sub(r"^[\s,。!]*(?:(?:小智|小元|小雷|机器人|你好|您好|hey robot|excuse me)[,\s、]*)+", "", text)
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    return " ".join(text.strip(" \t\r\n，,。.!！、~").split())


# Only a whole, affirmative utterance can authorize a departure. Do not use
# substring matches, a slow-channel tool or a generic "next" for that decision.
_YES = re.compile(
    r"(?:好[的啊呀]?|是的|可以[的啊]?|需要[的啊]?|要[的啊]?|麻烦[你您]了|请带路|带路吧|带我去吧|行[啊的]?|嗯好)"
    r"(?:[, ]*(?:谢谢[你您]?|麻烦[你您]了))?|(?:yes|sure|ok(?:ay)?|i do|go ahead)(?:[, ]+(?:please|thanks|thank you))?"
    r"|はい(?:[、, ]*お願いします)?|お願いします|ぜひ|네(?:[, ]*(?:부탁해요|부탁드립니다|안내해 주세요))?|예|좋아요|부탁해요"
)
# Asking the robot to explain the kiosk never authorizes an elevator departure.
_ASSIST = re.compile(
    r"(?:(?:好[的啊]?|可以的?|需要|要)[, ]*)?(?:请|麻烦|能|可以)?[你您]?(?:一步一步)?"
    r"(?:(?:教|指导|帮|陪|协助)我(?:一下|怎么操作|操作|办(?:理|一下)?入住)?|(?:给我)?(?:讲解|介绍|讲)(?:一下|操作步骤)?)(?:吧|吗|么)?\??"
    r"|(?:yes[, ]+)?(?:please[, ]+)?(?:help (?:me|us)(?: check[ -]?in)?|stay with (?:me|us)|talk me through (?:it|the steps))"
    r"|(?:i|we) (?:need|would like) (?:some )?(?:guidance|help (?:checking in|with check[ -]?in))"
    r"|(?:はい[、, ]*)?(?:チェックインを|操作方法を|手順を)?(?:教えて|手伝って|説明して|案内して)(?:ください|もらえますか)?\??"
    r"|(?:네[, ]*)?(?:체크인(?:을)? ?|(?:이용 )?방법을 ?)?(?:도와|알려|설명해|안내해) ?(?:주세요|줘요|주실래요)\??"
)
_ELEVATOR = re.compile(
    r"(?:好[的啊了]?[, ]*)?(?:请|麻烦)?(?:你|您)?(?:带我|领我|陪我|带我们|领我们)(?:去|到|前往)?(?:一楼|1楼)?电梯(?:口|入口|通道口|那里|那边)?[吧啊]?"
    r"|(?:可以|能|能不能|可不可以)(?:请你)?(?:带我|领我|带我们)(?:去|到)(?:一楼|1楼)?电梯(?:口|入口|那里|那边)?(?:吗|么)?\??"
    r"|(?:yes[, ]+)?(?:please )?(?:take|guide|lead|show|walk|escort) (?:me|us) (?:to )?(?:the )?(?:lifts?|elevators?)(?: lobby)?(?: please)?"
    r"|(?:can|could|would) you (?:please )?(?:take|guide|lead|walk|escort) (?:me|us) to (?:the )?(?:lifts?|elevators?)(?: please)?\??"
    r"|エレベーター(?:前|乗り場)?(?:まで|へ|に)(?:案内して|連れて行って|お願いします)(?:ください|もらえますか|いただけますか)?\??"
    r"|엘리베이터(?: 입구)?(?:까지|로|에) ?(?:안내해|데려다|데려가) ?(?:줘|줘요|주세요|주십시오|주실래요|줄래요)\??"
    r"|엘리베이터(?: 입구)?까지 ?안내 ?부탁(?:해요|드립니다)"
)
_CANCEL = re.compile(
    r"(?:我|我们)(?:自己|自行)(?:去)?(?:找|联系)前台(?:就好|就行|吧|了)?"
    r"|i(?:'ll| will) (?:go to|contact|call) (?:the )?(?:front desk|reception) myself"
    r"|自分でフロントに(?:行きます|連絡します)|직접 ?(?:프런트|프론트)에 ?(?:갈게요|연락할게요)|"
    r"(?:不必|不用|不需要)(?:再)?(?:讲解|介绍|等我|陪我|陪着我|陪伴|分步讲解|帮我)(?:了|啦)?(?:[, ]*谢谢[你您]?)?"
    r"|(?:你|您)?先(?:去忙|回去|回迎宾点)吧?(?:[, ]*谢谢[你您]?)?|(?:我自己来|我自己办)(?:就行|就好|吧)?[, ]*(?:谢谢[你您]?)?"
    r"|(?:you (?:can|may) )?(?:go now|leave me to it)|(?:please )?(?:don'?t|do not) wait(?: for me)?"
    r"|もう待たなくて(?:いいです|大丈夫です)|기다리지 ?(?:마세요|않으셔도 돼요)|"
    r"(?:不需要|不用|不要|不必|不去|不了|算了|取消|结束|停止|我自己(?:来|办|操作|过去|走)|不用再等)"
    r"(?:你|您)?(?:了|啦|吧|陪护|陪同|带路|帮忙|引导|办理|入住|服务|等我|去电梯口|帮我|管我|再等)?[了吧]?(?:[, ]*谢谢[你您]?)?"
    r"|(?:(?:不用|不需要)了?[, ]*)?我自己(?:来|操作|办理|去(?:电梯口?)?|过去|走过去|走)(?:就行|就好|吧)?"
    r"|我(?:自己)?(?:不需要|不用)(?:帮助|帮忙|陪护|带路|陪同)了?(?:[, ]*谢谢)?"
    r"|i (?:don'?t|do not) need (?:help|assistance|a guide)(?:[, ]+thanks)?"
    r"|no(?:[, ]+(?:thanks|thank you))?|no need|cancel(?: this)?|stop(?: helping| assistance)?|(?:no[, ]+)?i(?:'m| am) (?:fine|good)|i(?:'ll| will) (?:do it|go) myself"
    r"|(?:no(?: thanks)?[, ]+)?i can (?:manage|do it|handle it)(?: myself| on my own)?"
    r"|いいえ(?:[、, ]*結構です)?|大丈夫です|(?:案内は)?(?:結構です|不要です)|自分で(?:やります|できます|行きます)|案内をやめて(?:ください)?"
    r"|아니요|아뇨|괜찮아요|(?:안내는 )?필요 ?없어요|혼자 (?:할게요|갈게요)|그만(?:해 주세요|할게요)?|취소(?:할게요)?"
)
# A stop or cancellation must never be interpreted as permission to leave.
_END_HERE = re.compile(
    r"(?:请|麻烦)?[你您]?先?(?:停|停下[来]?|停止|暂停|(?:别|不要|不用)(?:动|移动|返航|返回|回去|回迎宾点)"
    r"|原地(?:待命|等待|停下)|(?:停|留|待)在(?:这里|这儿|原地)|(?:取消|停止|暂停)(?:返航|导航|移动)|取消|结束)"
    r"(?:一下|陪护|陪同|带路|服务)?[了吧]?(?:[, ]*谢谢[你您]?)?"
    r"|(?:please )?(?:stop(?: here| helping| assistance| moving| and wait here)?|pause|cancel(?: this| the return)?"
    r"|(?:don'?t|do not) (?:move|go back|return)(?: yet)?|stay put)(?:[, ]+please)?"
    r"|(?:止まって|やめて|動かないで|戻らないで)(?:ください)?|キャンセル|案内をやめて(?:ください)?"
    r"|멈춰(?:요| ?주세요)?|움직이지 ?마세요|돌아가지 ?마세요|그만(?:해 주세요|할게요)?|취소(?:할게요)?"
)
_WAIT = re.compile(
    r"(?:请|麻烦)?(?:再)?(?:等[我一下会儿等]+|稍等[一会儿下]*|先别走|别走|还没好|慢一点|我还没弄好|等我\d*分钟|等我把东西收好)吧?"
    r"|(?:我还没好[, ]*)?(?:请|麻烦)?[你您]?先?(?:别|不要|不用)(?:走|离开|回去)(?:啊|吧|了)?(?:[, ]*等我?(?:一下|一会儿?))?"
    r"|(?:好的?|需要|可以)[, ]*(?:请|麻烦)?你?(?:在这里)?等我(?:一下|一会儿?)?(?:吧|谢谢)?"
    r"|(?:please )?(?:don'?t|do not) (?:go|leave)(?: yet)?|行かないで(?:ください)?|가지 ?마세요"
    r"|(?:yes[, ]+)?(?:please )?(?:wait(?: for me| a (?:moment|minute|second))?|hold on|one moment|not yet|give me a (?:minute|moment|second))(?: please)?"
    r"|(?:ちょっと|少々|少し|もう少し)?(?:お待ち|待って)(?:ください|ね)?|まだです|잠시만요|잠깐만요|(?:(?:조금만|잠깐|잠시) )?기다려 ?(?:주세요|줘요)|아직이요"
)
_REPEAT = re.compile(
    r".*(?:再(?:说|讲|重复|播)一[遍次下]|没听清|重复一下|重新讲|怎么操作|怎么用|没听懂|不会操作|怎么弄|放哪|放在哪|怎么放|怎么刷|哪里刷|哪[儿里]取|哪里拿|取卡口在哪)"
    r".*|.*\b(?:repeat|say (?:it|that) again|say that once more|where (?:do|should) i (?:put|place|scan|collect)|how (?:do|can) i (?:use|scan|do)|didn'?t (?:hear|understand))\b.*"
    r"|.*(?:もう一度|もう一回|聞こえません|どこに|どうすれば|使い方|다시 ?(?:말|설명|알려)|한 번 더|어디에|어떻게|못 들었).*"
)
_INSTRUCTIONS = re.compile(
    r"怎么(?:操作|使用|用|弄|办(?:理)?入住|放|刷)|不会操作|放哪|放在哪|哪里刷|哪儿刷|分步讲解|一步步教|操作步骤"
    r"|\b(?:how (?:do|can|should) (?:i|we) (?:use|scan|do|check in|start)|where (?:do|should) i (?:put|place|scan)|step.by.step)\b"
    r"|使い方|操作方法|どうすれば|(?:身分証|パスポート).*どこ|手順を|어떻게|사용법|신분증.*어디|방법을"
)
_CARD_INSTRUCTIONS = re.compile(
    r"(?:房卡|取卡口|出卡口).{0,6}(?:在哪|哪里|哪儿|怎么取|怎么拿)|(?:哪里|哪儿|怎么)(?:取|拿)(?:房)?卡"
    r"|(?:where|how).*(?:collect|pick up|get|take).*(?:card|key)"
    r"|(?:カード|キー).*(?:どこ|どうやって)|(?:카드|키).*(?:어디|어떻게)"
)
_STAY = re.compile(
    r"(?:请|麻烦)?(?:你|您)?(?:在旁边)?(?:陪我一会儿?|陪我等一下|陪我办(?:理)?入住|在这[里儿]?等我|全程陪护|多等一会儿?)吧?"
    r"|(?:please )?(?:stay here|wait here|stay by my side)(?: with me| for me)?(?: please)?"
    r"|(?:ここで|そばで)(?:待って|お待ち)(?:ください)?|(?:여기서|옆에서) ?기다려 ?주세요"
)
_HELP = re.compile(
    r".*(?:叫|联系|找|转|喊|通知|请|需要|呼叫|麻烦|帮我叫)(?:一下|下|个|一位|一下子)?(?:前台|人工|工作人员|服务员|人来|人帮忙).*"
    r"|人工(?:服务|协助|客服)?|前台(?:帮忙|协助|过来一下)?|帮帮我|帮我找人|(?:我|我们)?需要(?:帮助|帮忙|协助)|(?:能|可以)帮(?:帮)?我(?:一下)?吗\??"
    r"|.*\b(?:call|contact|get|ask|need|want|speak to|talk to|send)(?: me| to speak to)? (?:the |a |some )?(?:front desk|reception(?:ist)?|staff|someone|human|person|an? employee|assistance)\b.*"
    r"|(?:please )?(?:help(?: me)?|front desk|staff|(?:we|i) need (?:some )?help|(?:can|could) you help (?:me|us))(?:[, ]+please)?\??"
    r"|.*(?:フロント|係員|スタッフ|人を).*(?:呼んで|連絡|お願い|つないで|助け).*|助けて(?:ください)?"
    r"|.*(?:프런트|프론트|직원|사람).*(?:불러|연락|연결|필요|도움|도와|요청).*|도와 ?주세요|도움이 필요해요"
)
_FAULTS = (
    ("verification", re.compile(
        r"(?:核验|刷脸|人脸|验证|认证).{0,8}(?:失败|没过|没通过|不通过|不了|不行|有问题|不过|不成功|没反应|识别不出)"
        r"|(?:face|verification|camera).{0,26}(?:fail|won't|not work|n't work|unsuccessful|error|can'?t)"
        r"|(?:顔|認証|本人確認).*(?:失敗|できません|できな|通ら|通りません|エラー|うまくいきません)|(?:얼굴|인증).*(?:실패|안 ?돼|안 ?되|오류)"
    )),
    ("card", re.compile(
        r"卡纸|没(?:有)?(?:拿到|取到|出|吐|发)(?:房)?卡|不(?:出|吐|发)卡|(?:房卡|卡片?).{0,8}"
        r"(?:没出|不出|出不来|没拿到|没发|取不出|拿不到|卡住|失败|没有出来)|取不到房卡|拿不到房卡"
        r"|(?:card|key).{0,25}(?:stuck|won't come|didn't come|not (?:come|dispensed|issued)|isn't coming|jammed|missing)"
        r"|(?:no |didn't get (?:my |a )?|don't have (?:my |a )?|haven't (?:got|received) (?:my |a )?)(?:room )?(?:key|card)"
        r"|(?:カード|キー).*(?:出ない|出ません|取れな|取れません|詰ま|出てこない|出てきません)"
        r"|(?:카드|키).*(?:안 ?나|나오지|못 ?받|없어|걸렸)"
    )),
    ("booking", re.compile(
        r"(?:查不到|找不到|没有找到|没找到)(?:我的)?(?:预[订定]|订单)|(?:预[订定]|订单).{0,6}(?:查不到|找不到|不存在)"
        r"|(?:booking|reservation).*(?:not found|missing|(?:cannot|can't|couldn't|could not) be found|doesn't show up)"
        r"|(?:can't|cannot|could not) find .*(?:booking|reservation)"
        r"|予約.*(?:見つから|見つかりません|ありません|表示されません|出てきません)|예약.*(?:없|찾을 수 없|안 ?보여|안 ?나와)"
    )),
    ("payment", re.compile(
        r"(?:支付|付款|押金|扣款|付钱).{0,8}(?:失败|有问题|异常|错误|出错|不了|不成功|重复|扣了两次)|(?:付不了|付不上|重复扣款|不能支付|没法支付)"
        r"|\b(?:payment|deposit|charge).{0,20}(?:fail|declin|error|problem|twice|not work)|(?:can'?t|cannot|unable to) pay\b"
        r"|(?:支払い|決済|精算).*(?:エラー|失敗|できな|できません)|(?:결제|보증금).*(?:실패|오류|안 ?돼|안 ?되)"
    )),
    # A reader that does not respond gets one retry. A frozen kiosk needs staff immediately.
    ("id_read", re.compile(
        r"读不(?:出|了|到)|不读[卡证]|刷不(?:出|了|过)|(?:身份证|证件|读卡|读取|感应).{0,9}"
        r"(?:不行|失败|没读|无法|不能|没识别|识别不|没反应|没响应)"
        r"|(?:can't|cannot|won't|couldn't|doesn't|didn't|not) (?:read|scan)"
        r"|\b(?:reader|id|scan)\b.{0,22}(?:fail|error|n't work|won't scan|not (?:read|scan|work))"
        r"|読み取れ|読み取り.*失敗|スキャンできな|スキャンできません|(?:신분증|카드|인식|읽기).*(?:안 ?돼|안 ?되|실패|못 읽|읽히지|안 읽)"
    )),
    ("kiosk", re.compile(
        r"死机|黑屏|没反应|没响应|断网|离线|机器坏|卡住|自助(?:入住)?机.{0,5}(?:故障|坏|用不了)"
        r"|(?:办理|入住|办理入住)(?:失败|不成功|出错)了?|\bcheck[ -]?in (?:has )?failed\b"
        r"|チェックイン(?:に|が)?(?:失敗|できません)|체크인(?:에|이)? ?(?:실패|안 ?돼|안 ?되)"
        r"|(?:machine|kiosk|screen).{0,20}(?:offline|broken|frozen|stuck|error|n't work|not work|not respond)"
        r"|(?:機械|画面|チェックイン機).*(?:動か|動きません|故障|反応し)|(?:기기|화면|키오스크).*(?:고장|멈|안 ?돼|반응이 없)"
    )),
)
_ID_DONE = re.compile(
    r"(?:我|我的)?(?:把)?(?:身份证|证件)(?:已(?:经)?)?(?:放好|放上去|读好|读完|刷好|刷完|识别(?:好|成功)?|读取成功|扫好|扫描完)了?"
    r"|(?:我)?(?:已(?:经)?)?(?:刷完|扫完|放好)(?:了)?(?:身份证|证件)了?|我放好了"
    r"|i(?:'ve| have)? (?:scanned|placed|put down) (?:my |the )?(?:id|passport)(?: on the reader)?"
    r"|(?:身分証|パスポート)(?:を|が)?(?:置きました|読み取りました|読み取れました|スキャンしました)"
    r"|신분증(?:을|이)? ?(?:올려놨어요|올렸어요|인식됐어요|스캔했어요)"
)
_CARD_READY = re.compile(
    r"(?:屏幕|现在|自助机|机器)?(?:提示|让)(?:我)?取(?:房)?卡了?|(?:房卡|卡)(?:已经)?出来了|(?:自助机|机器)(?:已经)?出卡了"
    r"|(?:the |my )?(?:room )?(?:key ?card|key|card) (?:has come out|came out|is ready)"
    r"|(?:カードキー|カード)が出てきました|(?:객실 키|카드|키)가 ?나왔어요"
)
_CARD_TAKEN = re.compile(
    r"(?:好[了的]?[, ]*)?(?:我|我们)?(?:已(?:经)?)?(?:(?:拿到|取到|取走|拿好|拿了|取了|领到|收好)了?(?:我的)?(?:房卡|卡)|(?:房卡|卡)(?:我)?(?:已(?:经)?)?(?:拿到|取到|拿好|取好|取走|领到|拿了|取了))了?[啦啊]?"
    r"|(?:我|我们)?(?:已(?:经)?)?(?:取完|取好|拿完|拿好|取)(?:房)?卡了[啦啊]?"
    r"|(?:我|我们)?已(?:经)?取(?:房)?卡|房卡已(?:经)?取走?"
    r"|(?:我|我们)?(?:已(?:经)?)?取(?:房)?卡(?:完成|完毕)了?"
    r"|i(?:'ve| have)? (?:got|collected|received|picked up|taken|have) (?:my |the |a )?(?:room |key )?(?:key ?card|card|key)(?: now)?"
    r"|(?:カードキー|ルームキー|カード)(?:を|は|が)?(?:受け取りました|受け取った|取りました|取れました|手に入りました|もらいました)"
    r"|(?:객실 |방 |룸 ?)?(?:키 ?카드|카드 ?키|키|카드)(?:를|는)? ?(?:받았어요|받았습니다|가져왔어요|뽑았어요|찾았어요)"
)
_FACE_DONE = re.compile(
    r"(?:我)?(?:已(?:经)?)?(?:人脸(?:核验|识别|认证|验证|比对)?|刷脸|核验|验证|认证)(?:已(?:经)?)?(?:(?:结束|通过|成功|完成)[了啦]?|(?:好|完|过)[了啦])"
    r"|(?:我)?(?:已经)?(?:刷完脸[了啦]?|刷好了脸|刷好脸[了啦]|脸(?:已经)?刷(?:完|好)[了啦])"
    r"|(?:(?:the|my) )?(?:(?:face |facial |identity )(?:check|verification|scan|recognition)|verification)"
    r"(?:(?: is|'s)? (?:done|complete|completed|over|finished|passed|successful)| has (?:finished|ended))"
    r"|(?:i(?:'ve| have)? (?:finished|completed|passed)|i(?:'m| am) done with) (?:the |my )?(?:face |facial |identity )(?:check|verification|scan|recognition)"
    r"|(?:顔認証|本人確認|認証)(?:が|は)?(?:済みました|済んだ|終わりました|終わった|完了(?:しました|です)?|できました|通りました)よ?"
    r"|(?:(?:얼굴 ?|본인 ?)?인증|얼굴 ?인식)(?:이|을)? ?(?:(?:다 ?)?(?:끝났어요|끝났습니다)|다 ?했어요|완료했어요|완료됐어요|완료되었습니다|됐어요|성공했어요|마쳤어요)"
)
_FACE_START = re.compile(
    r"(?:人脸|刷脸|脸部|面部|对着摄像头|拍照|核验|身份验证)"
    r"|\b(?:face|facial|camera|verification|selfie|verify my identity)\b|顔認証|顔写真|本人確認|カメラ|얼굴|본인 ?인증|카메라"
)
_NEXT = re.compile(
    r"下一步(?:呢|是什么)?|然后呢|接下来呢|继续(?:吧|讲|操作)?|好了|弄好了|准备好了|我准备好了|办好了|完成了|读好了|刷好了"
    r"|next(?: step)?(?: please)?|what(?:'s| is) next\??|continue|done|ready|i(?:'m| am) ready|i scanned my id"
    r"|次(?:へ|は|をお願いします)?|次は何ですか\??|できました|続けて(?:ください)?|準備できました"
    r"|다음(?: 단계|이요|으로|은요)?|다음 ?단계로 ?넘어가 ?주세요|계속(?:해 주세요)?|준비됐어요|됐어요|끝났어요"
)
_HYPOTHETICAL = re.compile(
    r"假如|如果|比如|要是|他说|她说|万一|假设|\b(?:if|suppose|said|for example)\b"
    r"|もし|たらどう|場合は|万が一|만약|라면|면 어떻게"
)
_DECLINE_STAFF = re.compile(
    r"别(?:帮我)?(?:叫|找|联系)|不(?:要|用|需要|想)[^,。!?、]{0,8}(?:前台|人工|工作人员)|(?:前台|人工).{0,5}(?:不用|不必|不要)"
    r"|\b(?:don'?t|do not|no need to|would rather not) (?:call|ask|need|want|get|contact|speak to)\b"
    r"|呼ばない|連絡しない|呼ぶ必要はありま|부르지|연락하지|(?:프런트|프론트|직원).*(?:필요 ?없|원하지)"
)
_FACE_ONGOING = re.compile(
    r"(?:正在|还在|开始|要|在)(?:做|进行)?(?:刷脸|人脸|面部核验)|还没刷完脸|脸还没刷完|(?:刷脸|人脸|核验).{0,5}(?:还没|进行中|正在)"
    r"|(?:face|facial) (?:check|scan|verification).{0,12}(?:not (?:over|done|finished)|in progress|isn'?t (?:over|done|finished))"
    r"|(?:i'm|i am|still) (?:doing|having|in the middle of) (?:a |the |my )?(?:face|facial) (?:check|scan|verification)"
    r"|顔認証(?:中|がまだ|の途中)|(?:얼굴|본인) ?(?:인증|인식) ?(?:중|하는 중)"
)
_NEGATED = re.compile(
    r"不是|不要|不用|还没|没有|不想|不去|不需要|别叫|别找|暂不|不方便|先别|不带|没说|假如|如果|比如|他说|她说"
    r"|\b(?:not|never|don'?t|no|haven'?t|won'?t|if|said|didn'?t)\b|ないで|まだ|不要|結構|ませんでした|なくて|しなくて"
    r"|않|말아|마세요|아직|아니|안 해|필요 없"
)


def _stop_clause(utterance: str) -> bool:
    return any(_END_HERE.fullmatch(part.strip()) for part in re.split(r"[,。!、;]", utterance))


def is_kiosk_stop(text: str) -> bool:
    """A final or partial stop may veto motion even if speech output is muted."""
    return _stop_clause(_clean(text))


def classify(text: str, step: str) -> str:
    """Match a final local turn. Anything ambiguous stays in the current step."""
    utterance = _clean(text)
    if not utterance or len(utterance) > 180:
        return "unknown"
    if _END_HERE.fullmatch(utterance):
        return "end_here"
    if _WAIT.fullmatch(utterance):
        return "wait"
    if _CANCEL.fullmatch(utterance):
        return "end_here" if utterance.startswith(("停止", "取消", "结束")) else "cancel"
    if _STAY.fullmatch(utterance):
        return "stay"
    if step == "welcome_kiosk" and _ASSIST.fullmatch(utterance):
        return "assist"
    if _YES.fullmatch(utterance):
        return "yes"
    if _ELEVATOR.fullmatch(utterance):
        return "elevator"
    if _CARD_TAKEN.fullmatch(utterance):
        return "card_taken"
    if _FACE_DONE.fullmatch(utterance):
        return "face_done"
    if _CARD_READY.fullmatch(utterance):
        return "card_ready"
    if _ID_DONE.fullmatch(utterance):
        return "id_done"
    face_ongoing = bool(_FACE_ONGOING.search(utterance))
    hypothetical = _HYPOTHETICAL.search(utterance)
    if hypothetical:
        # “正在刷脸，如果失败怎么办” reports a real hold and a hypothetical fault.
        return "face_start" if _FACE_ONGOING.search(utterance[:hypothetical.start()]) else "unknown"
    if _DECLINE_STAFF.search(utterance):
        return "face_start" if face_ongoing else "unknown"
    help_requested = bool(_HELP.fullmatch(utterance))
    face_context = face_ongoing or bool(_FACE_START.search(utterance))
    if face_context and help_requested:
        return "verification"
    if step == "scan_id" and re.search(
        r"还是不行|又失败|还是读不|still (?:failed|doesn't work|isn't working)|まだ(?:だめ|ダメ|できません)|그래도 안", utterance
    ):
        if face_context:
            return "verification"
        return "id_read_help" if help_requested else "id_read"
    for reason, pattern in _FAULTS:
        if pattern.search(utterance):
            if face_context:
                return "verification"
            return "id_read_help" if reason == "id_read" and help_requested else reason
    if help_requested:
        return "help"
    if face_ongoing:
        return "face_start"
    if _stop_clause(utterance):
        return "wait" if any(_WAIT.fullmatch(part.strip()) for part in re.split(r"[,。!、;]", utterance)) else "end_here"
    if _NEGATED.search(utterance):
        return "unknown"
    if _FACE_START.search(utterance):
        return "face_start"
    if _CARD_INSTRUCTIONS.search(utterance):
        return "card_instructions"
    if _INSTRUCTIONS.search(utterance):
        return "instructions"
    if _REPEAT.fullmatch(utterance):
        return "repeat"
    if _NEXT.fullmatch(utterance):
        return "next"
    return "unknown"


# After an idle timeout the robot is available to everyone. Require an explicit
# kiosk subject or a direct request for staff before opening a fresh session.
_KIOSK_SUBJECT = re.compile(
    r"自助(?:入住)?机|办理入住|办入住|身份证|证件|护照|取卡|房卡|出卡|刷脸|人脸|核验"
    r"|\b(?:kiosk|check[ -]?in|passport|id|room key|key ?card|face (?:check|scan|verification)|facial recognition)\b"
    r"|チェックイン|身分証|パスポート|カードキー|ルームキー|顔認証|本人確認"
    r"|체크인|키오스크|신분증|여권|객실 ?키|키 ?카드|얼굴 ?(?:인증|인식)|본인 ?인증"
)
_ASK_STAFF = re.compile(
    r"(?:请|麻烦|我想|我需要)?(?:你|您)?(?:帮我)?(?:找|叫|联系|通知|呼叫|转)(?:一下|下|个|一位)?(?:前台|人工|工作人员|服务员)(?:来|来一下|帮忙|协助|吧|谢谢)?"
    r"|(?:please |(?:can|could|would) you (?:please )?)?(?:call|contact|send|get) (?:the |a |some )?(?:front desk|reception|staff|receptionist)(?:[, ]+please)?\??"
    r"|(?:フロント|係員|スタッフ)(?:の人)?(?:を|に)(?:呼んで|連絡して)(?:ください|もらえますか)?\??"
    r"|(?:(?:프런트|프론트)(?: ?직원)?|직원)(?:을|를)? ?(?:불러|연결해) ?(?:주세요|줘요)"
)
_OTHER_CONTEXT = re.compile(
    r"别人|他人|朋友|顾客说|客人说|我自己去|我去找|带我去|在哪里吃|怎么去|餐厅|早餐|洗衣|停车费|外卖"
    r"|\b(?:my friend|someone else|he|she|they|take me to|directions to|restaurant|breakfast|laundry|parking)\b"
    r"|友達|友人|と言っ|とのこと|レストラン|朝食|駐車場|친구|다른 사람|라고 했|식당|아침 식사|주차"
)


_PERSONAL_DETAILS = re.compile(
    r"身份证号|证件号|护照号|手机号|预订号|订单号|房间号|入住人是|预订人是|姓名是|名字是"
    r"|\b(?:my (?:name|phone number|room number|booking (?:number|reference)|passport number|id number) is|guest name:)"
    r"|パスポート番号|予約番号|電話番号|私の名前は|宿泊者名|여권 ?번호|예약 ?번호|전화번호|제 이름은"
)


def contains_kiosk_details(text: str) -> bool:
    return bool(_PERSONAL_DETAILS.search(_clean(text)))


def is_kiosk_request(text: str, command: str) -> bool:
    """Only explicit new reports qualify. An old offer can never grant a ride."""
    utterance = _clean(text)
    if not utterance or _OTHER_CONTEXT.search(utterance):
        return False
    if command == "help":
        return bool(_ASK_STAFF.fullmatch(utterance) or _KIOSK_SUBJECT.search(utterance))
    if command in ("card_taken", "card_ready", "booking", "payment"):
        return True
    if command in ("assist", "instructions", "stay", "card_instructions", "face_start", "id_done", "id_read_help", *HELP_REASONS):
        return bool(_KIOSK_SUBJECT.search(utterance) or _FACE_ONGOING.search(utterance))
    return False
