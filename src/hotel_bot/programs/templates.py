"""Read-only hotel scripts, available even on installations with edited legacy seeds."""

from __future__ import annotations

from typing import Any

from .plan import compile_plan


def _scene(label: str, text: str, expression: str, gesture: str = "", banner: str = "", **options: Any):
    return {
        "type": "scene", "label": label, "text": text, "expression_id": expression,
        "gesture_id": gesture, "asset_id": f"hotel_banner_{banner}" if banner else "", **options,
    }


def _wait(label: str, role: str = "stage"):
    return {"type": "wait", "label": label, "wait_mode": "required", "wait_role": role}


def _photo(seconds: int, prompt: str, pose: str = "photo_pose"):
    return {"type": "countdown_photo", "label": "定格此刻", "countdown_sec": seconds,
            "prompt_text": prompt, "gesture_id": pose}


SCRIPTS = (
    (
        "nanhu_wedding", "南湖喜宴 · 把祝福留在镜头里", "wedding",
        "比赛示范 · 司仪开场、比心与庆典舞、全场合影。两处现场确认，静态版改为宾客接话。",
        [
            _scene("迎宾与安全提示", "各位亲友，晚上好！请在两米线外，和我一起给两位新人送份祝福。",
                   "welcome", banner="wedding", expression_delay_sec=2.5),
            _wait("司仪给出开场信号，监护员核对现场条件", "safety"),
            _scene("比心接掌声", "我来比心，掌声就交给各位啦！", "love", "hand_heart",
                   static_text="掌声在哪里？请把祝福送给两位新人！", duration_sec=5),
            _scene("庆典舞或宾客接话", "", "celebrate", "wedding_celebration_01",
                   static_text="我说“新婚”，请大家接一句“快乐”！新婚——", duration_sec=8),
            _scene("合影准备", "请大家留在两米线外，看向主镜头。", "smile"),
            _wait("监护员确认停稳，摄影师确认构图就绪", "photo"),
            {**_photo(3, "数到一，请一起说“新婚快乐”！", ""), "label": "全场合影"},
            {"type": "expression", "label": "留给摄影师按快门", "expression_id": "love", "duration_sec": 2},
            _scene("交还司仪", "愿两位往后的每一天，都像今晚这样热闹又甜蜜。接下来，有请司仪！", "happy",
                   handoff_role="host"),
        ],
    ),
    (
        "wedding_wishes", "喜宴迎亲与祝酒", "wedding", "轻量婚宴串场。迎宾致意、祝酒交接和无动作合影，适合桌席间隙。",
        [
            _scene("迎接亲友", "亲爱的家人和朋友，欢迎入席。今晚，远道而来的每一份心意，都在这里团圆。", "welcome", banner="wedding"),
            _scene("敬谢来宾", "感谢大家把这一天留给两位新人。让我们一起举杯，把祝福送到他们身边。", "happy"),
            _wait("司仪确认祝酒结束，摄影师就位", "photo"),
            _photo(3, "请大家看向主镜头，留下今晚第一张全家福。", ""),
            _scene("喜宴开席", "愿这份喜悦，从今天的同席相聚，延续到往后的每一次相见。请大家慢用。", "love"),
        ],
    ),
    (
        "annual_gala", "同心同行 · 年会开场", "banquet", "迎宾、团队致谢、开场快闪、主持人交接，预留灯光与舞台核验。",
        [
            _scene("入场欢迎", "各位伙伴，晚上好。欢迎来到今晚的年会，请大家在座位上安坐。", "welcome", banner="gala"),
            _scene("致敬团队", "从第一声早安到最后一盏灯熄灭，每一份成绩里都有大家的身影。请把掌声送给身边的伙伴！", "happy"),
            _wait("灯光就绪，确认舞台两米内无人且有现场监护", "safety"),
            _scene("开场快闪", "让我们一起，为新的一年开个好头！", "celebrate", "solo_dance_01", "gala"),
            _scene("请主持人登场", "下面，把舞台交给今晚的主持人。掌声欢迎！", "welcome", "bow_welcome",
                   handoff_role="host"),
        ],
    ),
    (
        "festival", "湖畔佳节 · 太极雅集", "festival", "以舒缓主持词引出太极韵律，再邀请宾客合影。动作前后留出安全转换时间。",
        [
            _scene("佳节相聚", "一盏清茶，一桌团圆。欢迎各位在南湖畔共度佳节，祝大家平安喜乐。", "happy", banner="festival"),
            _scene("观演提示", "请在两米线外驻足欣赏。接下来，让我们在一招一式之间，感受太极的从容。", "smile",
                   static_text="请大家在标记线外稍作停留，收下这份来自南湖畔的节日祝愿。"),
            _wait("现场确认观演区、通道与两米净空", "safety"),
            _scene("太极韵律", "", "neutral", "festival_dance_01", "festival", expression_delay_sec=4,
                   static_text="愿您忙时有收获，闲时有清欢，每一次团聚都有好心情。"),
            _scene("节日合意", "谢谢大家。想留下节日合影的朋友，请在标记线外看向镜头。", "welcome"),
            _wait("监护员确认停稳，摄影师确认构图就绪", "photo"),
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
