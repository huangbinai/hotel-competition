"""ASR proper-noun normalization, non-4-lang noise rejection, and stray fragment filtering."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Iterable


# Allowed scripts: zh (CJK), en (ASCII Latin + common hotel accented loanwords), ja (Kana), ko (Hangul).
_DISALLOWED_SCRIPT_RE = re.compile(
    r"["
    r"\u0400-\u04ff"  # Cyrillic
    r"\u0590-\u05ff"  # Hebrew
    r"\u0600-\u06ff"  # Arabic
    r"\u0900-\u097f"  # Devanagari
    r"\u0e00-\u0e7f"  # Thai
    r"\u1000-\u109f"  # Myanmar
    r"\u0370-\u03ff"  # Greek
    r"¡¿"
    r"]"
)
_ACCENTED_LATIN_RE = re.compile(r"[\u00c0-\u024f\u1e00-\u1eff]")
_ALLOWED_ACCENTED_WORDS = frozenset({"café", "cafe", "entrée", "entree", "résumé", "resume", "naïve", "touché"})
_ACCENTED_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")
_PUNCT_ONLY_RE = re.compile(
    r"^[\s.。!！?？,，、;；:：…·\-—~～()（）\[\]【】\"'“”‘’/\\|_*#@]+$"
)
_FOREIGN_FILLER_RE = re.compile(
    r"^\s*[!！¡¿]*\s*(?:chau|chao|ciao|hola|gracias|por\s+favor|merci|bonjour|salut|danke|bitte|privet|spasibo)\s*[!！.。?？]*\s*$",
    re.IGNORECASE,
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# Curated Mandarin syllable table covering hotel 1F POIs, info-only aliases, landmarks, and homophones.
_SYLLABLE_GROUPS: dict[str, str] = {
    "ba": "吧八巴把罢霸爸芭",
    "ban": "办半伴扮版板班般",
    "bao": "包保宝报抱爆鲍",
    "bei": "北背备贝杯倍被",
    "ben": "本奔笨",
    "bi": "比必币闭毕避壁笔",
    "bian": "边便变遍编辩辨",
    "bin": "宾滨彬缤斌濒",
    "bing": "冰兵丙饼并病柄",
    "bo": "博波拨播伯泊勃",
    "bu": "不步部布补捕",
    "can": "餐参残惨灿",
    "cao": "草操槽曹",
    "ce": "厕策测侧册",
    "ceng": "层曾蹭",
    "cha": "茶查差插叉",
    "chan": "产禅阐",
    "chang": "常场长厂唱肠尝",
    "chao": "潮朝超抄炒",
    "che": "车彻撤",
    "chen": "陈尘晨沉趁",
    "cheng": "城成诚程承呈乘",
    "chi": "池迟持吃尺齿",
    "chong": "充冲重崇虫",
    "chu": "处出初除厨储楚触",
    "chuan": "船传穿川串",
    "chuang": "创床窗闯",
    "chui": "吹垂",
    "chun": "春纯唇",
    "ci": "词次此磁辞瓷",
    "cong": "从匆聪丛",
    "cun": "存村寸",
    "da": "大打搭达答",
    "dai": "带代待袋戴",
    "dan": "但单担淡蛋弹",
    "dang": "荡档当党挡",
    "dao": "道到倒导岛盗稻",
    "de": "的得德",
    "deng": "等登灯邓",
    "di": "迪笛地低底帝弟第递",
    "dian": "点典碘店殿垫电靛奠",
    "ding": "定订顶丁盯",
    "dong": "东动冬懂洞栋",
    "dou": "都斗豆逗",
    "du": "度渡独读毒堵",
    "duan": "段短断端",
    "dui": "对队堆兑",
    "dun": "顿盾蹲",
    "duo": "多朵躲",
    "er": "二儿尔耳",
    "fa": "发法罚乏",
    "fan": "范饭犯返泛繁翻凡烦",
    "fang": "房方放防访仿",
    "fei": "啡飞非菲肥费废肺",
    "fen": "分份粉奋",
    "feng": "风丰峰封凤奉",
    "fu": "服福付附富副府父妇复负",
    "gai": "该改概盖",
    "gan": "感干敢赶甘",
    "gang": "刚钢港岗",
    "gao": "高告糕稿",
    "ge": "个各格歌哥阁",
    "geng": "更耕",
    "gong": "公工功攻供宫恭共",
    "gou": "够购沟构",
    "gu": "古故顾固鼓骨谷股",
    "gua": "挂瓜刮",
    "guan": "馆官观关冠管惯贯灌",
    "guang": "光广逛",
    "gui": "归规贵桂柜轨鬼",
    "guo": "国过果锅郭",
    "hai": "海还害",
    "han": "汉含寒喊",
    "hang": "杭航",
    "hao": "好号毫豪",
    "he": "河和合何核禾盒荷喝贺赫",
    "hei": "黑",
    "hen": "很恨狠",
    "heng": "横衡恒",
    "hong": "红宏洪虹鸿",
    "hou": "后候厚猴",
    "hu": "湖胡狐壶呼乎户护互虎",
    "hua": "花华滑划画化话",
    "huai": "怀坏",
    "huan": "欢换环缓",
    "huang": "黄皇荒慌",
    "hui": "会汇惠慧回灰挥辉毁悔",
    "hun": "婚混魂",
    "huo": "活火伙或货获",
    "ji": "机基积鸡激击及急级极集吉即记计季寄继技济纪际剂",
    "jia": "嘉家加佳假甲价架驾嫁",
    "jian": "间监坚尖肩兼简减检剪见建件健剑键渐涧",
    "jiang": "江讲奖将降酱姜",
    "jiao": "交教较叫角脚",
    "jie": "街结节接揭借界介届解戒",
    "jin": "进近今金尽紧仅锦",
    "jing": "景京经精惊井净静敬镜竞",
    "jiu": "九久酒就旧救究",
    "ju": "聚局具居举巨距句剧拒",
    "juan": "卷捐",
    "jue": "觉决绝",
    "jun": "军均菌君",
    "ka": "咖卡喀",
    "kai": "开凯",
    "kan": "看刊勘",
    "kang": "康抗",
    "kao": "考靠烤",
    "ke": "科可客克刻课",
    "ken": "肯",
    "kong": "空控恐",
    "kou": "口扣叩",
    "ku": "库苦哭裤",
    "kuai": "快块",
    "kuan": "宽款",
    "kuang": "况矿框",
    "kui": "亏愧",
    "kun": "困昆",
    "kuo": "扩阔",
    "la": "拉啦辣",
    "lai": "来赖莱",
    "lan": "揽蓝兰篮懒烂览",
    "lang": "廊朗浪狼",
    "lao": "老劳",
    "le": "乐了",
    "lei": "雷累类泪",
    "leng": "冷",
    "li": "李理里礼力丽立利历励例离梨璃",
    "lian": "连联练脸链",
    "liang": "两亮凉量粮",
    "liao": "了料聊疗",
    "lie": "列烈",
    "lin": "林临邻琳淋",
    "ling": "灵零菱凌铃龄领令",
    "liu": "六流留刘柳",
    "long": "龙隆笼",
    "lou": "楼漏露",
    "lu": "路录陆卢鲁",
    "luan": "乱",
    "lv": "旅绿履律率",
    "ma": "马吗妈码麻",
    "mai": "买卖迈麦",
    "man": "满慢漫曼",
    "mang": "忙盲",
    "mao": "毛猫帽貌贸",
    "me": "么",
    "mei": "梅眉媒煤每美妹魅没",
    "men": "门们闷",
    "meng": "梦猛盟蒙",
    "mi": "米密秘迷蜜",
    "mian": "面免棉眠",
    "miao": "庙妙秒描",
    "min": "民敏",
    "ming": "明名鸣命",
    "mo": "模磨末莫",
    "mou": "某谋",
    "mu": "母目木幕暮慕墓牧",
    "na": "那哪拿纳",
    "nai": "奶耐奈",
    "nan": "南难男",
    "nao": "脑闹",
    "ne": "呢",
    "nei": "内",
    "neng": "能",
    "ni": "你泥拟",
    "nian": "年念",
    "niao": "鸟尿",
    "nin": "您",
    "ning": "宁凝",
    "nong": "农浓弄",
    "nu": "努怒",
    "nv": "女",
    "nuan": "暖",
    "ou": "欧偶",
    "pa": "怕爬帕",
    "pai": "拍排牌派",
    "pan": "盘判盼攀",
    "pang": "旁胖",
    "pao": "跑泡炮",
    "pei": "陪配佩赔",
    "pen": "盆喷",
    "peng": "朋鹏碰棚",
    "pi": "批皮疲脾",
    "pian": "片偏篇",
    "piao": "票漂飘",
    "pin": "品拼贫频",
    "ping": "瓶平评坪屏凭苹",
    "po": "破坡泊婆",
    "pu": "普铺朴浦",
    "qi": "七起其期奇齐气企器汽启",
    "qian": "前钱潜千迁签铅浅欠",
    "qiang": "强墙抢腔",
    "qiao": "桥巧敲",
    "qie": "切且",
    "qin": "亲秦勤琴",
    "qing": "请清轻青情晴庆",
    "qiong": "穷",
    "qiu": "秋球求",
    "qu": "区曲驱趋取去趣",
    "quan": "全泉权拳劝券",
    "que": "确缺却",
    "qun": "群",
    "ran": "然染燃",
    "rang": "让",
    "rao": "绕扰",
    "re": "热",
    "ren": "人认任忍仁",
    "ri": "日",
    "rong": "容荣融",
    "rou": "肉柔",
    "ru": "入如儒乳辱",
    "ruan": "软",
    "rui": "瑞锐",
    "run": "润",
    "ruo": "若弱",
    "sa": "撒萨",
    "san": "三散伞",
    "sao": "扫",
    "se": "色",
    "sen": "森",
    "sha": "沙杀纱",
    "shan": "山衫删闪扇善",
    "shang": "上商伤赏",
    "shao": "少烧绍稍",
    "she": "设社涉射舍舌",
    "shen": "深身神审申什伸",
    "sheng": "生声升胜省圣盛剩",
    "shi": "史石时十食实识室市事试势视世式适示是",
    "shou": "手首守受售授瘦寿兽收",
    "shu": "书树数熟舒属术述束",
    "shua": "刷耍",
    "shuang": "双爽",
    "shui": "水谁睡税",
    "shun": "顺瞬",
    "shuo": "说硕",
    "si": "四寺思丝司私斯死似",
    "song": "送松宋",
    "sou": "搜",
    "su": "素速宿苏诉塑",
    "suan": "算酸",
    "sui": "随岁碎",
    "sun": "损孙",
    "suo": "所锁索",
    "ta": "他她它塔踏",
    "tai": "台抬太态泰胎",
    "tan": "谈探叹碳炭摊",
    "tang": "堂糖唐塘躺烫趟",
    "tao": "桃逃套讨",
    "te": "特",
    "teng": "疼腾",
    "ti": "梯体提题替剃踢啼",
    "tian": "天田甜填添",
    "tiao": "条跳调挑",
    "tie": "铁贴",
    "ting": "厅听停庭亭挺",
    "tong": "同通统痛铜童",
    "tou": "头投透偷",
    "tu": "图土突途涂吐",
    "tuan": "团",
    "tui": "退推腿",
    "tun": "吞",
    "tuo": "脱托拖",
    "wa": "哇挖瓦",
    "wai": "外歪",
    "wan": "湾弯玩完晚碗万",
    "wang": "往网王望忘",
    "wei": "位未味喂卫为微维韦伟伪尾",
    "wen": "文闻纹蚊温稳问",
    "weng": "翁",
    "wo": "我握卧窝",
    "wu": "乌无吴五武舞物务误悟雾",
    "xi": "洗喜西系细吸息希稀习席袭夕嬉",
    "xia": "下夏吓峡",
    "xian": "显现仙先鲜闲贤咸险限线县献宪",
    "xiang": "湘香乡相箱想向象像项",
    "xiao": "小笑校效消销晓",
    "xie": "写谢鞋些协斜携",
    "xin": "新心欣薪辛信",
    "xing": "行星醒兴形型幸性姓",
    "xiong": "兄胸雄",
    "xiu": "修休羞秀袖绣",
    "xu": "需许续序须虚徐",
    "xuan": "选宣悬旋",
    "xue": "学雪血",
    "xun": "寻巡询训迅讯",
    "ya": "亚牙压雅押鸭呀",
    "yan": "宴艳演严言研延沿岩盐眼验烟",
    "yang": "样阳洋养央扬羊",
    "yao": "曜药要耀邀摇遥腰",
    "ye": "也夜业叶野爷",
    "yi": "遗一仪医依衣移宜艺易意议义益亿异以已",
    "yin": "殷银阴音因引印饮隐",
    "ying": "迎盈营赢荧蝇萤萦英樱鹰婴应映硬影",
    "yong": "用永拥勇泳",
    "you": "幽优悠游由油邮友有又右幼诱",
    "yu": "与于鱼余雨语预玉育遇域",
    "yuan": "原元源园员圆远院愿缘",
    "yue": "月越岳悦阅跃",
    "yun": "云芸运韵晕允",
    "za": "杂砸",
    "zai": "在再载灾",
    "zan": "暂赞咱",
    "zao": "早澡枣造燥",
    "ze": "责则泽择",
    "zen": "怎",
    "zeng": "增赠",
    "zha": "扎炸",
    "zhan": "站战占暂赞展",
    "zhang": "张章长涨掌帐",
    "zhao": "找招照着赵",
    "zhe": "这者着浙折",
    "zhen": "镇真针珍振震阵",
    "zheng": "正整政证争征",
    "zhi": "址只织之知枝支肢脂值职直植执止纸指至志致质治智置",
    "zhong": "中忠钟终种重众",
    "zhou": "洲州舟周昼皱",
    "zhu": "助住注驻柱筑主煮祝猪朱珠株诸",
    "zhua": "抓",
    "zhuan": "专转传砖赚",
    "zhuang": "装壮状撞",
    "zhui": "追",
    "zhun": "准",
    "zhuo": "桌捉",
    "zi": "自字子紫籽资姿滋兹",
    "zong": "总棕宗综纵",
    "zou": "走奏",
    "zu": "组租足族祖阻",
    "zui": "槜醉最嘴罪",
    "zun": "尊遵",
    "zuo": "做作座坐左昨",
}

_CHAR_PINYIN: dict[str, str] = {}
for _syl, _chars in _SYLLABLE_GROUPS.items():
    for _ch in _chars:
        _CHAR_PINYIN.setdefault(_ch, _syl)


def _to_syllables(text: str) -> tuple[str, ...] | None:
    if not text:
        return None
    syls: list[str] = []
    for ch in text:
        syl = _CHAR_PINYIN.get(ch)
        if syl is None:
            return None
        syls.append(syl)
    return tuple(syls)


# Strictly collision-tested canonical POI/landmark tokens for scoped stutter dedup.
_STUTTER_CANONICAL_TOKENS: tuple[str, ...] = tuple(
    sorted(
        {
            "迎宾原点",
            "迎宾点",
            "迎宾位",
            "自助入住机",
            "入住机",
            "洗手间",
            "卫生间",
            "电梯口",
            "行李寄存处",
            "行李寄存",
            "全日餐厅",
            "早餐厅",
            "西餐厅",
            "嘉咖啡",
            "云禾中餐厅",
            "四季国际宴会厅",
            "四季宴会厅",
            "宴会厅",
            "前台",
            "总台",
            "槜李湖",
            "南湖景区",
            "南湖天地",
            "月河历史街区",
            "子城遗址",
            "圣母显灵堂",
            "瓶山公园",
            "文生修道院",
            "湘家荡",
            "梅花洲",
            "西塘",
            "乌镇",
            "雷迪森",
            "嘉兴博物馆",
            "嘉兴南站",
        },
        key=len,
        reverse=True,
    )
)

_STUTTER_PATTERNS: list[tuple[re.Pattern[str], str]] = []
for _tok in _STUTTER_CANONICAL_TOKENS:
    if len(_tok) >= 2:
        _STUTTER_PATTERNS.append(
            (re.compile(re.escape(_tok[0]) + r"{2,}" + re.escape(_tok[1:])), _tok)
        )
        _STUTTER_PATTERNS.append(
            (re.compile(re.escape(_tok[:-1]) + re.escape(_tok[-1]) + r"{2,}"), _tok)
        )

# Strictly bounded phonetic table (minimum length >= 3, collision-tested, NEVER touches info_only terms).
_PHONETIC_CANONICAL_SEEDS: tuple[str, ...] = (
    "迎宾原点",
    "迎宾点",
    "迎宾位",
    "自助入住机",
    "入住机",
    "洗手间",
    "卫生间",
    "电梯口",
    "行李寄存处",
    "行李寄存",
    "全日餐厅",
    "早餐厅",
    "嘉咖啡",
    "四季国际宴会厅",
    "四季宴会厅",
    "宴会厅",
    "槜李湖",
    "南湖景区",
    "南湖天地",
    "月河历史街区",
    "子城遗址",
    "圣母显灵堂",
    "瓶山公园",
    "文生修道院",
    "湘家荡",
    "梅花洲",
    "西塘古镇",
    "乌镇景区",
    "雷迪森",
    "嘉兴南站",
    "嘉兴博物馆",
)

_PHONETIC_CANONICAL_MAP: dict[tuple[str, ...], str] = {}
for _seed in _PHONETIC_CANONICAL_SEEDS:
    _syl = _to_syllables(_seed)
    if _syl is not None and len(_syl) >= 3:
        _PHONETIC_CANONICAL_MAP[_syl] = _seed

# Explicit in/ing variants for 迎宾* (matches Southern Chinese / live ASR confusion like "殷冰点").
for _yin in ("yin", "ying"):
    for _bin in ("bin", "bing"):
        _PHONETIC_CANONICAL_MAP[(_yin, _bin, "dian")] = "迎宾点"
        _PHONETIC_CANONICAL_MAP[(_yin, _bin, "yuan", "dian")] = "迎宾原点"
        _PHONETIC_CANONICAL_MAP[(_yin, _bin, "wei")] = "迎宾位"
_PHONETIC_CANONICAL_MAP[("sheng", "mu", "xian", "lin", "tang")] = "圣母显灵堂"

_PHONETIC_LENGTHS: tuple[int, ...] = tuple(
    sorted({len(k) for k in _PHONETIC_CANONICAL_MAP}, reverse=True)
)

# Guard against accidental 2-char phonetic collisions in resolve_phonetic_poi_alias.
_SAFE_2CHAR_PHONETIC_SYLS: frozenset[tuple[str, str]] = frozenset(
    {
        ("qian", "tai"),
        ("zong", "tai"),
        ("dian", "ti"),
        ("ce", "suo"),
        ("cun", "bao"),
        ("shang", "lou"),
        ("can", "ting"),
    }
)


def _expand_alias_syllable_variants(syls: tuple[str, ...]) -> list[tuple[str, ...]]:
    """Return exact syllable tuple plus controlled yin/ying+bin/bing variants for welcome_origin."""
    variants = [syls]
    if len(syls) >= 2 and syls[0] in ("yin", "ying") and syls[1] in ("bin", "bing"):
        tail = syls[2:]
        for y in ("yin", "ying"):
            for b in ("bin", "bing"):
                cand = (y, b) + tail
                if cand not in variants:
                    variants.append(cand)
    return variants


def _matches_literal_alias(text_lower: str, alias: str) -> bool:
    token = alias.strip().lower()
    if not token:
        return False
    if token.isascii() and token.replace("-", "").replace(" ", "").isalnum():
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", re.IGNORECASE)
        return bool(pattern.search(text_lower))
    return token in text_lower


def _run_contains_syllables(run_syls: list[str | None], target: tuple[str, ...]) -> bool:
    tlen = len(target)
    if tlen == 0 or len(run_syls) < tlen:
        return False
    for idx in range(len(run_syls) - tlen + 1):
        if tuple(run_syls[idx : idx + tlen]) == target:
            return True
    return False


_ZH_DIGITS = "零一二三四五六七八九"


def _int_to_zh(num: int) -> str:
    if num == 0:
        return "零"
    if 1 <= num <= 9:
        return _ZH_DIGITS[num]
    if 10 <= num <= 19:
        return "十" if num == 10 else f"十{_ZH_DIGITS[num % 10]}"
    if 20 <= num <= 99:
        tens, ones = divmod(num, 10)
        return f"{_ZH_DIGITS[tens]}十" if ones == 0 else f"{_ZH_DIGITS[tens]}十{_ZH_DIGITS[ones]}"
    return "".join(_ZH_DIGITS[int(ch)] for ch in str(num))


def _digits_to_chinese_for_phonetic(text: str) -> str:
    out = re.sub(r"(\d+)\s*[fF](?![A-Za-z])", lambda m: f"{_int_to_zh(int(m.group(1)))}楼", text)
    out = re.sub(r"\d+", lambda m: _int_to_zh(int(m.group(0))), out)
    return re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", out)


def resolve_phonetic_poi_alias(
    text: str,
    alias_to_poi: list[tuple[str, str]],
    *,
    info_only_aliases: Iterable[str] = (),
) -> set[str]:
    """Phonetic POI fallback for FastChannel guide/inquiry matching.

    Checks `info_only_aliases` FIRST (both literal and phonetic) so non-1F / info-only
    venues (e.g. "忠餐厅", "云禾", "南湖厅", "打趟吧", "2楼会义室") never bypass guardrails.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return set()
    text_lower = cleaned.lower()

    info_list = [a.strip() for a in info_only_aliases if isinstance(a, str) and a.strip()]
    for alias in info_list:
        if _matches_literal_alias(text_lower, alias):
            return set()

    phonetic_text = _digits_to_chinese_for_phonetic(cleaned)
    cjk_runs: list[tuple[str, list[str | None]]] = [
        (m.group(0), [_CHAR_PINYIN.get(ch) for ch in m.group(0)])
        for m in _CJK_RUN_RE.finditer(phonetic_text)
    ]
    if not cjk_runs:
        return set()

    for alias in info_list:
        norm_alias = _digits_to_chinese_for_phonetic(alias)
        if not _CJK_RUN_RE.fullmatch(norm_alias) or len(norm_alias) < 2:
            continue
        alias_syls = _to_syllables(norm_alias)
        if alias_syls is None:
            continue
        for _run_txt, run_syls in cjk_runs:
            if _run_contains_syllables(run_syls, alias_syls):
                return set()

    matched: set[str] = set()
    for alias, poi_id in alias_to_poi:
        clean_alias = alias.strip()
        if not clean_alias or not _CJK_RUN_RE.fullmatch(clean_alias):
            continue
        alias_syls = _to_syllables(clean_alias)
        if alias_syls is None:
            continue
        if len(alias_syls) == 2 and alias_syls not in _SAFE_2CHAR_PHONETIC_SYLS:
            continue
        if len(alias_syls) < 2:
            continue
        candidates = _expand_alias_syllable_variants(alias_syls)
        for _run_txt, run_syls in cjk_runs:
            if any(_run_contains_syllables(run_syls, cand) for cand in candidates):
                # Extra guard for ("qian", "tai") followed immediately by "词" ("潜台词").
                if alias_syls == ("qian", "tai") and "潜台词" in cleaned:
                    continue
                matched.add(poi_id)
                break

    if "luggage" in matched and "front_desk" in matched:
        matched.discard("front_desk")
    if "restaurant" in matched and "elevator" in matched:
        matched.discard("elevator")
    return matched


class AsrCorrector:
    """Replaces known hotel/local ASR homophone errors using longer matches first."""

    def __init__(self, replacements: list[tuple[str, str]] | None = None) -> None:
        pairs = list(replacements or [])
        pairs.sort(key=lambda item: len(item[0]), reverse=True)
        self._pairs = pairs

    @classmethod
    def from_file(cls, path: Path | str) -> "AsrCorrector":
        target = Path(path)
        if not target.is_file():
            return cls([])
        data = json.loads(target.read_text(encoding="utf-8"))
        pairs: list[tuple[str, str]] = []
        if isinstance(data, dict):
            for canonical, variants in data.items():
                if not isinstance(canonical, str) or not isinstance(variants, list):
                    continue
                for wrong in variants:
                    if isinstance(wrong, str) and wrong.strip() and wrong != canonical:
                        pairs.append((wrong.strip(), canonical))
        return cls(pairs)

    def _normalize_phonetic_runs(self, text: str) -> str:
        if not text:
            return text

        def _replace_run(match: re.Match[str]) -> str:
            run = match.group(0)
            if len(run) < 3:
                return run
            syls = [_CHAR_PINYIN.get(ch) for ch in run]
            out_parts: list[str] = []
            idx = 0
            n = len(run)
            while idx < n:
                replaced = False
                for length in _PHONETIC_LENGTHS:
                    if idx + length > n:
                        continue
                    window_syls = syls[idx : idx + length]
                    if any(s is None for s in window_syls):
                        continue
                    canonical = _PHONETIC_CANONICAL_MAP.get(tuple(window_syls))  # type: ignore[arg-type]
                    if canonical is not None:
                        out_parts.append(canonical)
                        idx += length
                        replaced = True
                        break
                if not replaced:
                    out_parts.append(run[idx])
                    idx += 1
            return "".join(out_parts)

        return _CJK_RUN_RE.sub(_replace_run, text)

    def normalize(self, text: str) -> str:
        out = (text or "").strip()
        if not out:
            return out
        for wrong, canonical in self._pairs:
            if wrong in out:
                out = out.replace(wrong, canonical)
        for pat, canonical in _STUTTER_PATTERNS:
            out = pat.sub(canonical, out)
        out = self._normalize_phonetic_runs(out)
        return out


def compile_patterns(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in patterns if p]


def is_spurious_asr_fragment(
    text: str,
    patterns: Iterable[re.Pattern[str]] = (),
) -> bool:
    """Reject empty/punctuation-only input, non-4-lang scripts, stray accented hallucinations, and noise fillers.

    Pure non-consuming check safe to invoke BEFORE `on_asr_final` and BEFORE `DialogueEngine`.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if _PUNCT_ONLY_RE.fullmatch(cleaned):
        return True
    if _FOREIGN_FILLER_RE.fullmatch(cleaned):
        return True
    if _DISALLOWED_SCRIPT_RE.search(cleaned):
        return True
    if _ACCENTED_LATIN_RE.search(cleaned):
        # Allow accented characters ONLY when every accented token is an allowlisted English loanword.
        accented_tokens = [
            m.group(0).lower()
            for m in _ACCENTED_WORD_RE.finditer(cleaned)
            if _ACCENTED_LATIN_RE.search(m.group(0))
        ]
        if any(tok not in _ALLOWED_ACCENTED_WORDS for tok in accented_tokens):
            return True
    if any(pat.search(cleaned) for pat in patterns):
        return True
    return False


def is_noise_fragment(text: str, patterns: Iterable[re.Pattern[str]]) -> bool:
    return is_spurious_asr_fragment(text, patterns)
