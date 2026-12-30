"""One strict, side-effect-free compiler for old timelines, the editor and live shows."""

from __future__ import annotations

import math
import re
import unicodedata
from typing import Any

from ..robot.library import NATIVE_KEY, WORK_KEY
from ..robot.service import (
    ARRIVAL_GESTURE_META, DANCE_CATALOG, GESTURE_CATALOG, GESTURE_RESOURCES,
    HEAD_SCREEN_CATALOG, PHOTO_CLIPS,
)


ITEM_LABELS = {
    "speech": "主持播报", "head_screen": "主题头屏", "expression": "面部表情",
    "gesture": "礼仪动作", "dance": "舞蹈表演", "countdown_photo": "合影倒计时",
    "wait": "等待现场确认", "scene": "同步演出",
}
GESTURES = {g["id"] for g in GESTURE_CATALOG}
DANCES = {d["id"] for d in DANCE_CATALOG}
SCREENS = {a["asset_id"] for a in HEAD_SCREEN_CATALOG if a["group"] != "安全警示"}
EXPRESSIONS = {a.removeprefix("hotel_expr_"): a for a in SCREENS if a.startswith("hotel_expr_")}
LANGUAGES = ("zh", "en", "ja", "ko")
WAIT_ROLES = ("stage", "host", "photo", "safety")
MAX_STEPS = 60
MAX_SECONDS = 3600

# Clip lengths are planning data, never a substitute for completion receipts.
# jugongzhixie2_Skeleton1.mcap spans 11.583 s, not the old 4 s placeholder.
MOTION_SECONDS: dict[str, float] = {
    "wave_hands": 4, "bow_welcome": 11.58, "hand_heart": 5, "photo_pose": 5,
    "greet_wave": 4, "taiji_pose": 12, "shrug_apology": 4, "look_around": 5,
    **{d["id"]: float(d["duration_sec"]) for d in DANCE_CATALOG},
    **{gid: duration / 1000 for gid, duration in ARRIVAL_GESTURE_META.values()},
}
TRACK_NAMES = {"screen": "表情", "speech": "TTS", "motion": "动作"}
TRIGGER_SOURCES = {"speech_start": "speech", "speech_end": "speech", "motion_end": "motion"}
PHOTO_DEFAULTS = {
    "zh": "请各位来宾看向镜头，保持微笑。", "en": "Please look at the camera and smile.",
    "ja": "カメラに向かって、笑顔でお願いします。", "ko": "카메라를 보고 웃어 주세요.",
}
_BRIDAL_CUES = (
    "新娘 新郎 入场 登场 就位 上台 一起 交换 致辞 双方 父母 家长 敬酒 合影 共同 携手 出场 走向 举杯 "
    "进场 走上 拥抱 退场 微笑 向前 确认 完成 准备 致谢 讲话 送上 鞠躬 互相 说出 迎接 到场 亮相 宣誓 "
    "相拥 亲友 家人 开场 朋友 代表 见证 现在 来到 步入 站在 请看 可以 礼成 请向 献花 的"
).split()
_PII = re.compile(
    r"(?<!\d)(?:\+?86[ -]?)?1[3-9](?:[\s-]*\d){9}(?!\d)|(?<!\d)\d{15}(?:\d{2}[\dXx])?(?!\d)"
    r"|(?:姓名|我叫|名叫|名字叫|名字是|名为)[\s：:]*[\u4e00-\u9fff]{2,4}"
    rf"|(?:新郎|新娘)[\s：:]*(?!{'|'.join(_BRIDAL_CUES)})[\u4e00-\u9fff]{{2,4}}(?=先生|女士|[与和、，。！\s]|$)"
    r"|[\u4e00-\u9fff]{2,4}(?=先生(?!们)|女士(?!们)|小姐(?!们)|同学(?!们)|夫妇)"
    r"|\b(?:Mr|Mrs|Miss|Ms|Dr)\.?\s+[A-Z][a-z]+\s+[A-Z][a-z]+\b"
)


def safe_text(value: Any, title: str, limit: int, *, required: bool = False) -> str:
    """Reject likely guest identifiers before logging, model submission or speech."""
    if not isinstance(value, str):
        raise ValueError(f"{title}应为文字")
    text = " ".join(value.split())
    if required and not text:
        raise ValueError(f"{title}不能为空")
    if len(text) > limit:
        raise ValueError(f"{title}最多 {limit} 个字符")
    normalized = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", unicodedata.normalize("NFKC", text))
    if _PII.search(normalized) or _PII.search(re.sub(r"(?<=\d)[\s.·-]+(?=\d)", "", normalized)):
        raise ValueError(f"{title}含疑似个人信息，请改用宾客称谓并移除姓名和证件、联系号码")
    if re.search(r"(?:https?://|file://|www\.|[a-zA-Z]:\\|/agibot/|<[^>]+>|[\w.+-]+@[\w.-]+\.\w+)", normalized, re.I):
        raise ValueError(f"{title}请使用纯文字，移除链接、路径、邮箱和标记")
    return text


def number(value: Any, low: float, high: float, title: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not low <= value <= high:
        raise ValueError(f"{title}须在 {low:g} 到 {high:g} 之间")
    return float(value)


def speech_seconds(text: str, lang: str) -> float:
    if not text:
        return 0
    units = len(text.split()) / 2.45 if lang == "en" else len(re.sub(r"\s", "", text)) / 4.3
    return max(1.0, math.ceil(units * 10) / 10)


def track_windows(step: dict[str, Any]) -> dict[str, tuple[float, float]]:
    """Validate cue-local links. Computed starts are only used to estimate the timeline."""
    has_screen = bool(step.get("asset_id") or step.get("expression_id"))
    switch = step.get("expression_delay_sec", 0)
    hold = step["duration_sec"]
    lengths = {}
    if has_screen:
        lengths["screen"] = max(hold, switch + 1 if switch else 0)
    if step.get("text"):
        lengths["speech"] = step["speech_sec"]
    if step.get("gesture_id"):
        lengths["motion"] = step["motion_sec"]
    end = step.get("screen_end", "cue")
    if end not in ("cue", "timed") or (end == "timed" and not has_screen):
        raise ValueError("画面结束方式无效，请先添加表情或头屏")
    if end == "timed":
        minimum = switch + 1 if switch else 0.5
        if hold < minimum:
            raise ValueError(f"画面时长至少为 {minimum:g} 秒，请留出表情显示时间")
    for channel, name in TRACK_NAMES.items():
        key = f"{channel}_trigger"
        trigger = step.get(key, "time")
        if trigger == "time":
            continue
        if not isinstance(trigger, str) or trigger not in TRIGGER_SOURCES or channel not in lengths:
            raise ValueError(f"{name}触发方式无效，请检查片段")
        source = TRIGGER_SOURCES[trigger]
        if source == channel:
            raise ValueError(f"{name}不能跟随自身")
        if source not in lengths:
            raise ValueError(f"{name}缺少跟随的{TRACK_NAMES[source]}片段")

    starts: dict[str, float] = {}

    def start(channel: str, path: tuple[str, ...] = ()) -> float:
        if channel in path:
            raise ValueError("TTS 和动作不能互相等待，请将其中一轨改为指定时间")
        if channel not in starts:
            value = step.get(f"{channel}_delay_sec", 0)
            trigger = step.get(f"{channel}_trigger")
            if trigger and trigger != "time":
                source = TRIGGER_SOURCES[trigger]
                value += start(source, (*path, channel))
                if trigger.endswith("_end"):
                    value += lengths[source]
            starts[channel] = value
        return starts[channel]

    return {key: (start(key), start(key) + length) for key, length in lengths.items()}


def layers_of(step: dict[str, Any]) -> list[dict[str, Any]]:
    return step["layers"] if step["type"] == "parallel" else [step]


def has_motion(step: dict[str, Any]) -> bool:
    return any(s.get("gesture_id") for s in layers_of(step))


def _parallel(label: str, layers: list[dict[str, Any]]) -> dict[str, Any]:
    # One physical output per lane. Check intervals here and also wait for
    # actual completion before reusing a channel on the device.
    windows = [track_windows(layer) for layer in layers]
    for channel, name in TRACK_NAMES.items():
        spans = sorted((*w[channel], i) for i, w in enumerate(windows, 1) if channel in w)
        for (_, end, first), (start, _, second) in zip(spans, spans[1:]):
            if start < end - 1e-6:
                raise ValueError(f"{name}轨第 {first}、{second} 个片段重叠，请把后一个移到 {end:.2f} 秒或之后")
    return {"type": "parallel", "label": label, "layers": layers,
            "estimated_sec": max(s["estimated_sec"] for s in layers)}


def _compile_parallel(raw: dict[str, Any], native: dict[str, dict]) -> dict[str, Any]:
    layers = raw.get("layers")
    if not isinstance(layers, list) or not 2 <= len(layers) <= MAX_STEPS:
        raise ValueError("并行环节需包含 2 至 60 个片段")
    label = safe_text(raw.get("label") or "并行环节", "环节标题", 64, required=True)
    compiled = []
    for i, layer in enumerate(layers, 1):
        if not isinstance(layer, dict) or layer.get("type") not in (
            "speech", "expression", "head_screen", "gesture", "dance", "scene"
        ) or "layers" in layer:
            raise ValueError("人工确认、合影和并行组不能嵌入并行环节")
        try:
            compiled.append(_compile_step(layer, native))
            if WORK_KEY.fullmatch(compiled[-1].get("gesture_id", "")):
                raise ValueError("灵创作品自带动作与音频，请单独放在舞蹈环节")
        except ValueError as exc:
            raise ValueError(f"片段 {i} · {exc}") from exc
    result = _parallel(label, compiled)
    if has_motion(result) or any(layer.get("static_text") for layer in compiled):
        try:
            static_step(result)
        except ValueError as exc:
            raise ValueError(f"静态替代 · {exc}") from exc
    return result


def _compile_step(raw: dict[str, Any], native: dict[str, dict] | None = None) -> dict[str, Any]:
    # Wave 2 stored editable properties inside params. Never pass arbitrary
    # input, hardware IDs or nested parameters through to the action backend.
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("参数格式无效")
    data = {**params, **raw}
    kind = data.get("type")
    if not isinstance(kind, str) or kind not in ITEM_LABELS:
        raise ValueError("未知环节类型")
    label = safe_text(data.get("label") or ITEM_LABELS[kind], "环节标题", 64, required=True)
    step: dict[str, Any] = {"type": kind, "label": label}
    if "handoff_role" in data:
        if kind not in ("speech", "scene") or data["handoff_role"] != "host":
            raise ValueError("只有播报与同步演出可标记司仪交接")
        step["handoff_role"] = "host"
    if data.get("static_text") and kind in ("scene", "speech", "dance", "gesture"):
        step["static_text"] = safe_text(data["static_text"], "静态演出台词", 500)
    duration = number(data.get("duration_sec", 0.0), 0, 600, "环节时长")
    lang = data.get("lang", "zh")
    if lang not in LANGUAGES:
        raise ValueError("请选择中文、英语、日语或韩语")
    if step.get("static_text"):
        step["lang"] = lang
    estimate = 0.0
    if kind in ("wait", "countdown_photo") and (
        any(data.get(f"{channel}_trigger", "time") != "time" for channel in TRACK_NAMES)
        or data.get("screen_end", "cue") != "cue"
    ):
        raise ValueError("人工确认和合影倒计时不支持自定义触发或画面结束方式")
    if kind == "wait":
        # Legacy cues include stage and clearance checks. Only an explicit
        # operator choice may turn one into a skippable hold.
        mode = data.get("wait_mode", "required")
        role = data.get("wait_role", "stage")
        if mode not in ("required", "optional") or role not in WAIT_ROLES:
            raise ValueError("请选择有效的确认方式和现场配合人员")
        if mode == "optional" and role == "safety":
            raise ValueError("现场监护确认不能设置为普通等待")
        step.update(wait_mode=mode, wait_role=role, duration_sec=0, estimated_sec=0)
        return step
    # Offsets are local to one cue. A photo owns its own prompt/count/pose
    # timing, and a manual wait is never part of a seekable time interval.
    def offset(channel: str, title: str) -> None:
        key = f"{channel}_delay_sec"
        value = number(data.get(key, 0), 0, 600, title)
        if value:
            step[key] = value

    if kind in ("speech", "scene"):
        text = safe_text(data.get("text", ""), "主持词", 500, required=kind == "speech")
        if text:
            step.update(text=text, lang=lang, speech_sec=speech_seconds(text, lang))
            offset("speech", "语音延迟")
    if kind in ("head_screen", "expression", "scene"):
        asset = data.get("asset_id") or ""
        expr = data.get("expression_id") or ""
        if not isinstance(asset, str) or not isinstance(expr, str):
            raise ValueError("头屏素材格式无效")
        if kind == "expression":
            expr = (expr or asset).removeprefix("hotel_expr_")
            if expr not in EXPRESSIONS or (asset and EXPRESSIONS[expr] != asset):
                raise ValueError("表情不存在或与头屏素材不匹配")
            asset = EXPRESSIONS[expr]
            step["expression_id"] = expr
        if asset or kind == "head_screen":
            if asset not in SCREENS:
                raise ValueError("请选择节目可用的头屏素材")
            step["asset_id"] = asset
        if kind == "scene" and expr:
            expr = expr.removeprefix("hotel_expr_")
            if expr not in EXPRESSIONS:
                raise ValueError("表情未收录")
            step["expression_id"] = expr
            if asset:
                delay = number(data.get("expression_delay_sec", 1.5), 0.5, 60, "画面切换时间")
                step["expression_delay_sec"] = delay
        if asset or expr:
            offset("screen", "画面延迟")
        if asset == "hotel_photo_countdown_321":
            # Legacy one-shot countdown screens must run through the last digit.
            duration = max(3.0, duration)
    if kind in ("gesture", "dance", "scene", "countdown_photo"):
        gid = data.get("gesture_id", data.get("dance_id") or data.get("action_id") or "")
        if kind == "countdown_photo" and "gesture_id" not in data:
            gid = "photo_pose"
        if not isinstance(gid, str):
            raise ValueError("动作编号无效")
        if WORK_KEY.fullmatch(gid) and (kind != "dance" or any(
            data.get(k) for k in ("text", "asset_id", "expression_id", "audio_id")
        )):
            raise ValueError("灵创作品须独立播放，不能叠加其他轨道")
        allowed = DANCES if kind == "dance" else (DANCES | GESTURES if kind == "scene" else GESTURES)
        if gid or kind in ("gesture", "dance"):
            extra = (native or {}).get(gid)
            if extra and kind in ("scene", "dance" if extra["kind"] == "dance" else "gesture"):
                step.update(gesture_id=gid, motion_sec=extra["seconds"],
                            motion_label=safe_text(extra["name"], "资源名称", 64, required=True))
            elif gid not in allowed or gid not in GESTURE_RESOURCES:
                raise ValueError("动作未收录或类别不匹配")
            else:
                step.update(gesture_id=gid, motion_sec=MOTION_SECONDS[gid])
            if kind == "countdown_photo":
                estimate = step["motion_sec"]
            else:
                offset("motion", "动作延迟")
    if kind == "countdown_photo":
        seconds = number(data.get("countdown_sec", 3), 1, 10, "倒计时秒数")
        if not seconds.is_integer():
            raise ValueError("倒计时须为整数秒")
        prompt = safe_text(data.get("prompt_text", data.get("text", PHOTO_DEFAULTS[lang])), "合影引导语", 200)
        # The old editor embedded the numbers inside its default prompt.
        if prompt == "请各位来宾面向镜头微笑，3-2-1 合影留念！":
            prompt = PHOTO_DEFAULTS[lang]
        prompt_sec = speech_seconds(prompt, lang)
        # Leave a one-second pose margin after the last spoken number on long countdowns.
        motion_delay = max(0, seconds - estimate + 1) if gid and seconds > estimate else 0
        step.update(countdown_sec=int(seconds), prompt_text=prompt, lang=lang, gesture_id=gid,
                    asset_id=PHOTO_CLIPS[int(seconds)], prompt_sec=prompt_sec, motion_delay_sec=motion_delay)
        estimate = prompt_sec + max(motion_delay + estimate, seconds)
    if kind == "scene" and not any(step.get(key) for key in ("text", "gesture_id", "asset_id", "expression_id")):
        raise ValueError("同步演出至少选择一个通道")
    # An operator may extend a hold, but a short legacy placeholder cannot
    # truncate speech or a long dance. Real completion is checked separately.
    hold = duration if kind in ("head_screen", "expression", "scene") else 0
    has_screen = kind != "countdown_photo" and (step.get("asset_id") or step.get("expression_id"))
    if has_screen and not hold and data.get("screen_end") != "timed":
        hold = 2.0
    step["duration_sec"] = hold
    if kind != "countdown_photo":
        for key in ("screen_end", "screen_trigger", "speech_trigger", "motion_trigger"):
            if key in data and data[key] != ("cue" if key == "screen_end" else "time"):
                step[key] = data[key]
        estimate = max([hold, *(end for _, end in track_windows(step).values())])
    step["estimated_sec"] = round(estimate, 2)
    return step


def compile_plan(name: str, items: list[dict[str, Any]], theme: str = "custom", description: str = "",
                 *, native: dict[str, dict] | None = None) -> dict[str, Any]:
    title = safe_text(name, "节目名称", 80, required=True)
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STEPS:
        raise ValueError(f"节目须包含 1 到 {MAX_STEPS} 个环节")
    steps = []
    count = 0
    for index, raw in enumerate(items, 1):
        try:
            if not isinstance(raw, dict):
                raise ValueError("环节格式无效")
            if raw.get("type") != "parallel" and "layers" in raw:
                raise ValueError("只有并行环节可以包含子片段")
            step = _compile_parallel(raw, native or {}) if raw.get("type") == "parallel" else _compile_step(raw, native)
            count += len(layers_of(step))
            if count > MAX_STEPS:
                raise ValueError("含并行内容在内最多 60 个环节")
            steps.append(step)
        except ValueError as exc:
            raise ValueError(f"第 {index} 步 · {exc}") from exc
    total = round(sum(s["estimated_sec"] for s in steps), 2)
    if total > MAX_SECONDS:
        raise ValueError("预计演出时长超过 60 分钟，请分段编排")
    fallback = [static_step(s) for s in steps]
    static_total = round(sum(s["estimated_sec"] for s in fallback), 2)
    if static_total > MAX_SECONDS:
        raise ValueError("静态演出时长超过 60 分钟，请分段编排")
    # A clearance fallback can also start midway through a performance.
    # Budget a normal prefix plus the static suffix at each possible switch.
    prefix, suffix, longest = 0.0, static_total, max(total, static_total)
    for step, alternative in zip(steps, fallback):
        if has_motion(step):
            longest = max(longest, prefix + suffix)
        prefix += step["estimated_sec"]
        suffix -= alternative["estimated_sec"]
    return {
        "name": title, "theme": safe_text(theme, "节目主题", 40) or "custom",
        "description": safe_text(description, "节目说明", 400), "items": steps,
        "duration_sec": total, "has_motion": any(map(has_motion, steps)),
        "has_wait": any(s["type"] == "wait" for s in steps),
        "static_items": fallback if steps != fallback else [], "static_duration_sec": static_total,
        "fallback_duration_sec": round(longest, 2),
        "diagnostics": diagnose(steps, fallback),
    }


def diagnose(steps: list[dict[str, Any]], fallback: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Editorial advice only. These checks never grant approval or a motion permit."""
    findings = []
    for i, (cue, backup) in enumerate(zip(steps, fallback), 1):
        def advise(code: str, text: str) -> None:
            findings.append({"step_number": i, "code": code, "message": text})

        previous = steps[i - 2] if i > 1 else {}
        confirmed = previous.get("type") == "wait" and previous.get("wait_mode") == "required"
        if cue["type"] == "countdown_photo" and not (confirmed and previous.get("wait_role") == "photo"):
            advise("PHOTO_READY", "合影前可加入摄影师确认，留出构图和停稳时间。")
        if (has_motion(cue) and (i == 1 or not has_motion(previous))
                and not (confirmed and previous.get("wait_role") == "safety")):
            advise("STAGE_READY", "动作前可加入监护确认，核对两米净空和现场站位。")
        if cue["type"] == "wait":
            continue
        parts = layers_of(backup)
        text = " ".join(p.get("text") or p.get("prompt_text", "") for p in parts)
        if re.search(r"跳(?:一支|一段)?舞|献舞|舞蹈|快闪|太极|鞠躬|比心|挥手", text):
            advise("STATIC_LINE", "静态版台词仍提到动作，请核对并填写备用词。")
        if has_motion(cue) and not text.strip() and cue["type"] != "countdown_photo":
            advise("STATIC_SILENCE", "静态替代只有画面，可加一句互动台词。")
        if backup["estimated_sec"] >= 8 and not text.strip() and cue["type"] != "countdown_photo":
            advise("LONG_HOLD", "静态版连续静默至少 8 秒，请核对画面停留或安排接话。")
    return findings


def compile_record(record: dict[str, Any]) -> dict[str, Any]:
    # Preserve local edits and the static fallback if a resource was withdrawn.
    # Only saved, previously compiled records may supply this display metadata.
    native = {}
    for step in record["items"] if isinstance(record["items"], list) else []:
        if not isinstance(step, dict):
            continue
        for layer in step["layers"] if isinstance(step.get("layers"), list) else [step]:
            key = layer.get("gesture_id") if isinstance(layer, dict) else None
            match = NATIVE_KEY.fullmatch(key) if isinstance(key, str) else None
            if match:
                native[key] = dict(kind=match[1], name=layer.get("motion_label"),
                                   seconds=number(layer.get("motion_sec"), 0.000001, 65, "动作时长"))
            elif isinstance(key, str) and WORK_KEY.fullmatch(key):
                native[key] = dict(kind="dance", name=layer.get("motion_label"),
                                   seconds=number(layer.get("motion_sec"), 0.001, 65, "作品时长"))
    plan = compile_plan(record["name"], record["items"], record["theme"], record["description"], native=native)
    return {**{k: v for k, v in record.items() if k != "items_json"}, **plan}


def static_step(item: dict[str, Any]) -> dict[str, Any]:
    """Compile a separate, physically inert cue, including its actual fallback timing."""
    if item["type"] == "parallel":
        layers = []
        for layer in item["layers"]:
            # A motion-only layer shouldn't overwrite another layer's screen.
            if layer.get("gesture_id") and not any(layer.get(k) for k in ("asset_id", "expression_id", "text")):
                if layer.get("static_text"):
                    layers.append(_compile_step({"type": "speech", "label": layer["label"],
                                                 "text": layer["static_text"], "lang": layer.get("lang", "zh"),
                                                 "speech_delay_sec": layer.get("motion_delay_sec", 0)}))
                continue
            layers.append(static_step(layer))
        if not layers:
            return _compile_step({"type": "expression", "label": item["label"], "expression_id": "smile"})
        if len(layers) == 1:
            return {**layers[0], "label": item["label"]}
        return _parallel(item["label"], layers)
    if not item.get("gesture_id") and not item.get("static_text"):
        return item
    raw = {**item, "gesture_id": ""}
    # A static substitute has no motion acknowledgement. Keep the configured
    # lag relative to cue start for direct followers, and retain speech links.
    raw.pop("motion_trigger", None)
    for key in ("screen_trigger", "speech_trigger"):
        if raw.get(key) == "motion_end":
            raw.pop(key)
    if raw["type"] in ("dance", "gesture"):
        raw.update(type="scene", expression_id="celebrate" if item["type"] == "dance" else "smile")
    if raw["type"] != "countdown_photo":
        if raw.get("static_text"):
            raw["text"] = raw.pop("static_text")
        if not raw.get("text") and not raw.get("asset_id") and not raw.get("expression_id"):
            raw["expression_id"] = "smile"
    result = _compile_step(raw)
    if result.get("gesture_id"):
        raise ValueError("静态节目不能包含肢体动作")
    return result
