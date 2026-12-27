"""Read-only hotel scripts, available even on installations with edited legacy seeds."""

from __future__ import annotations

from typing import Any

from .plan import compile_plan


def _scene(label: str, text: str, expression: str, gesture: str = "", banner: str = "", **options: Any):
    return {
        "type": "scene", "label": label, "text": text, "expression_id": expression,
        "gesture_id": gesture, "asset_id": f"hotel_banner_{banner}" if banner else "", **options,
    }


def _wait(label: str):
    return {"type": "wait", "label": label}


def _photo(seconds: int, prompt: str, pose: str = "photo_pose"):
    return {"type": "countdown_photo", "label": "定格此刻", "countdown_sec": seconds,
            "prompt_text": prompt, "gesture_id": pose}


SCRIPTS = (
    (
        "nanhu_romance", "南湖浪漫婚宴", "wedding",
        "比赛示范 · 四季国际宴会厅。双语开场、司仪交接、比心祝福、庆典舞与五秒合影，含两次现场确认。",
        [
            _scene("湖光迎客", "欢迎各位来到嘉兴南湖雷迪森酒店四季国际宴会厅。今晚，让我们为两位新人留住这一刻。",
                   "welcome", banner="wedding", expression_delay_sec=3),
            _scene("双语问候", "Welcome, dear family and friends. Thank you for being part of this beautiful day.",
                   "smile", lang="en"),
            _scene("留出舞台", "请大家在两米线外欣赏，把中间的空地留给我。准备好掌声，一起迎接两位新人吧！", "guiding"),
            _wait("司仪确认新人入场、舞台净空和监护就位"),
            _scene("送一颗心", "今天，我学会了一个不用翻译的祝福。请看，这颗心送给你们！", "love", "hand_heart",
                   static_text="请看我脸上的这颗心。愿你们一直这样，笑着望向彼此！"),
            _scene("庆典迎宾舞", "让掌声再响亮一点！", "celebrate", "wedding_celebration_01",
                   "wedding", expression_delay_sec=2, static_text="亲友们，请用最热烈的掌声，把这份祝福送给两位新人！"),
            _scene("邀请合影", "请两位新人站在标记处，和我保持两米距离。亲友们请望向摄影师，一起比个心吧。", "smile"),
            _wait("摄影师确认取景与站位，监护员确认两米净空"),
            _photo(5, "准备好了吗？倒数到一，请摄影师按下快门。"),
            _scene("交还司仪", "愿你们往后的每一个平常日子，都有今天这样的笑容。祝二位新婚快乐！接下来，有请现场司仪。",
                   "love", banner="wedding", expression_delay_sec=3),
        ],
    ),
    (
        "wedding_wishes", "喜宴迎亲与祝酒", "wedding", "轻量婚宴串场。迎宾致意、祝酒交接和无动作合影，适合桌席间隙。",
        [
            _scene("迎接亲友", "亲爱的家人和朋友，欢迎入席。今晚，远道而来的每一份心意，都在这里团圆。", "welcome", banner="wedding"),
            _scene("敬谢来宾", "感谢大家把这一天留给两位新人。让我们一起举杯，把祝福送到他们身边。", "happy"),
            _wait("司仪确认祝酒结束，摄影师就位"),
            _photo(3, "请大家看向主镜头，留下今晚第一张全家福。", ""),
            _scene("喜宴开席", "愿这份喜悦，从今天的同席相聚，延续到往后的每一次相见。请大家慢用。", "love"),
        ],
    ),
    (
        "annual_gala", "同心同行 · 年会开场", "banquet", "迎宾、团队致谢、开场快闪、主持人交接，预留灯光与舞台核验。",
        [
            _scene("入场欢迎", "各位伙伴，晚上好。欢迎来到今晚的年会，请大家在座位上安坐。", "welcome", banner="gala"),
            _scene("致敬团队", "从第一声早安到最后一盏灯熄灭，每一份成绩里都有大家的身影。请把掌声送给身边的伙伴！", "happy"),
            _wait("灯光就绪，确认舞台两米内无人且有现场监护"),
            _scene("开场快闪", "让我们一起，为新的一年开个好头！", "celebrate", "solo_dance_01", "gala"),
            _scene("请主持人登场", "下面，把舞台交给今晚的主持人。掌声欢迎！", "welcome", "bow_welcome"),
        ],
    ),
    (
        "festival", "湖畔佳节 · 太极雅集", "festival", "以舒缓主持词引出太极韵律，再邀请宾客合影。动作前后留出安全转换时间。",
        [
            _scene("佳节相聚", "一盏清茶，一桌团圆。欢迎各位在南湖畔共度佳节，祝大家平安喜乐。", "happy", banner="festival"),
            _scene("观演提示", "请在两米线外驻足欣赏。接下来，让我们在一招一式之间，感受太极的从容。", "smile",
                   static_text="请大家在标记线外稍作停留，收下这份来自南湖畔的节日祝愿。"),
            _wait("现场确认观演区、通道与两米净空"),
            _scene("太极韵律", "", "neutral", "festival_dance_01", "festival", expression_delay_sec=4,
                   static_text="愿您忙时有收获，闲时有清欢，每一次团聚都有好心情。"),
            _scene("节日合意", "谢谢大家。想留下节日合影的朋友，请在标记线外看向镜头。", "welcome"),
            _photo(3, "请大家一起说，节日快乐！", ""),
            _scene("礼成", "祝您和家人在嘉兴玩得尽兴，住得舒心。", "farewell"),
        ],
    ),
    (
        "lobby", "初见南湖 · 大堂迎宾", "lobby_activity", "无肢体动作的中英双语短场，适合到店高峰。含办理入住、寄存和问询提示。",
        [
            _scene("初见南湖", "欢迎光临嘉兴南湖雷迪森酒店。一路辛苦了！", "welcome", banner="welcome", expression_delay_sec=2),
            _scene("英文欢迎", "Welcome to Nanhu. Our front desk team is here to help you check in.", "smile", lang="en"),
            _scene("到店指引", "办理入住或寄存行李，请前往一楼前台。您也可以在自助入住机办理入住。", "guiding"),
            _scene("温馨收尾", "祝您在南湖畔度过一段悠闲时光。", "smile"),
        ],
    ),
)


def builtins() -> list[dict[str, Any]]:
    return [
        {"program_id": f"preset_{key}", "is_template": True, "builtin": True, "review_state": "manual",
         **compile_plan(name, items, theme, description)}
        for key, name, theme, description, items in SCRIPTS
    ]
