"""Synthetic regression sequence. Never registered in the program library."""

from hotel_bot.programs.plan import compile_plan


def handoff_plan():
    return compile_plan("双确认回环测试", [
        {"type": "scene", "text": "开场测试", "asset_id": "hotel_banner_gala",
         "expression_id": "welcome", "expression_delay_sec": 1},
        {"type": "speech", "text": "Welcome.", "lang": "en"},
        {"type": "speech", "text": "留出两米净空。"},
        {"type": "wait", "label": "开场确认"},
        {"type": "scene", "text": "请看这里。", "expression_id": "love", "gesture_id": "hand_heart"},
        {"type": "parallel", "label": "三轨并行", "layers": [
            {"type": "dance", "gesture_id": "wedding_celebration_01"},
            {"type": "expression", "expression_id": "celebrate"},
            {"type": "speech", "text": "谢谢掌声。"},
        ]},
        {"type": "speech", "text": "准备合影。"},
        {"type": "wait", "label": "合影确认"},
        {"type": "countdown_photo", "countdown_sec": 5, "prompt_text": "看镜头。", "gesture_id": "photo_pose"},
        {"type": "scene", "text": "测试结束。", "expression_id": "farewell"},
    ])
