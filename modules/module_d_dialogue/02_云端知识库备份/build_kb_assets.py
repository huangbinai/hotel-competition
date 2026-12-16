#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
嘉兴南湖雷迪森酒店 · 灵心 LinkSoul 云端知识库一键构建与校验脚本
角色 D（对话交互与知识库）

功能：
1. 生成严格兼容 LinkSoul 官方双列模板（Question | Answer）的中/英/日/韩 FAQ .xlsx 与 .csv 文件
2. 生成 UTF-8（无 BOM）ASR 热词表（单行一词、严格 ≤10 字、自动去重校验）
3. 生成 ASR 生僻词/同音误识别纠错映射表（JSON）
4. 生成 120 条验收评测集（JSON + CSV），用于测量应答准确率 ≥90% 与关键场景覆盖率
5. 自动执行格式、重复项、口播长度、热词规范等全面质检

后续维护：
- 当酒店方确认《酒店待确认口径清单.md》中的条目后，仅需修改下方 CONFIG 常量并重新运行本脚本即可全量同步更新。
"""

import csv
import json
import os
import zipfile
from xml.sax.saxutils import escape
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ==============================================================================
# 可配置口径区（待酒店最终确认后修改此处并重新运行本脚本，即可同步全量文件）
# ==============================================================================
CONFIG = {
    # 冲突项1：早餐延长时间（默认以 FAQ 最新面向宾客口径为主，确认后可改）
    "breakfast_weekday_cn": "周一至周五07:00-10:00",
    "breakfast_weekend_cn": "周末及节假日延长至07:00-10:30",
    "breakfast_en": "07:00–10:00 Monday to Friday, and extended to 07:00–10:30 on weekends and public holidays",
    "breakfast_ja": "月曜〜金曜は7:00〜10:00、土日祝日は7:00〜10:30まで延長営業しております",
    "breakfast_ko": "월요일~금요일 07:00~10:00이며, 주말 및 공휴일은 07:00~10:30까지 연장 운영합니다",
    # 待补全项（酒店确认后替换占位说明）
    "ota_incentive_cn": "现场出示好评截图即可在前台领取酒店为您准备的专属好评小礼遇（具体礼品以当日大堂公告为准）",
    "ota_incentive_en": "Show your review screenshot at the front desk to receive a complimentary hotel thank-you gift (subject to daily lobby availability)",
    "ota_incentive_ja": "フロントにてレビュー画面をご提示いただくと、ささやかなお礼の品をご用意しております（内容は当日フロントにてご確認ください）",
    "ota_incentive_ko": "프런트 데스크에 리뷰 화면을 보여 주시면 호텔에서 준비한 소정의 감사 선물을 드립니다 (세부 혜택은 당일 로비 안내 기준)",
}


# ==============================================================================
# 轻量零依赖标准 OOXML (.xlsx) 生成器（兼容 LinkSoul / Excel / WPS / openpyxl）
# ==============================================================================
def write_xlsx(filepath, rows, sheet_name="Sheet1", col_widths=(46, 88)):
    """生成标准双列/多列 .xlsx 文件，rows 第一行为表头。"""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)

    # 1. 构建共享字符串表
    shared_strings = []
    str_to_idx = {}
    for row in rows:
        for cell in row:
            val = "" if cell is None else str(cell)
            if val not in str_to_idx:
                str_to_idx[val] = len(shared_strings)
                shared_strings.append(val)

    total_str_count = sum(len(r) for r in rows)
    num_cols = max(len(r) for r in rows) if rows else 2
    last_col_letter = chr(ord("A") + num_cols - 1)
    dimension_ref = f"A1:{last_col_letter}{len(rows)}"

    # [Content_Types].xml
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""

    # _rels/.rels
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

    # xl/workbook.xml
    workbook_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>"""

    # xl/_rels/workbook.xml.rels
    workbook_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>
</Relationships>"""

    # xl/styles.xml (style 0: default, style 1: header bold+fill, style 2: wrapped body)
    styles_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <fonts count="2">
    <font><sz val="11"/><name val="Microsoft YaHei"/></font>
    <font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>
  </fonts>
  <fills count="3">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF1F4E79"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border>
      <left style="thin"><color rgb="FFD9D9D9"/></left>
      <right style="thin"><color rgb="FFD9D9D9"/></right>
      <top style="thin"><color rgb="FFD9D9D9"/></top>
      <bottom style="thin"><color rgb="FFD9D9D9"/></bottom>
    </border>
  </borders>
  <cellStyleXfs count="1">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>
  </cellStyleXfs>
  <cellXfs count="3">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="center" wrapText="1"/>
    </xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1" applyAlignment="1">
      <alignment horizontal="left" vertical="center" wrapText="1"/>
    </xf>
  </cellXfs>
</styleSheet>"""

    # xl/sharedStrings.xml
    si_parts = []
    for s in shared_strings:
        escaped = escape(s)
        preserve = ' xml:space="preserve"' if (s != s.strip() or "\n" in s) else ""
        si_parts.append(f"<si><t{preserve}>{escaped}</t></si>")
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{total_str_count}" uniqueCount="{len(shared_strings)}">'
        + "".join(si_parts)
        + "</sst>"
    )

    # xl/worksheets/sheet1.xml
    cols_xml = "".join(
        f'<col min="{i+1}" max="{i+1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(col_widths[:num_cols])
    )
    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        style_id = "1" if r_idx == 1 else "2"
        cells_xml = []
        for c_idx, cell in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            s_idx = str_to_idx["" if cell is None else str(cell)]
            cells_xml.append(
                f'<c r="{col_letter}{r_idx}" s="{style_id}" t="s"><v>{s_idx}</v></c>'
            )
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="{dimension_ref}"/>'
        "<sheetViews><sheetView tabSelected=\"1\" workbookViewId=\"0\">"
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews>"
        f"<cols>{cols_xml}</cols>"
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )

    with zipfile.ZipFile(filepath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        z.writestr("_rels/.rels", root_rels.encode("utf-8"))
        z.writestr("xl/workbook.xml", workbook_xml.encode("utf-8"))
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels.encode("utf-8"))
        z.writestr("xl/styles.xml", styles_xml.encode("utf-8"))
        z.writestr("xl/sharedStrings.xml", shared_xml.encode("utf-8"))
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))


def write_csv(filepath, rows):
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    with open(filepath, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerows(rows)


# ==============================================================================
# 1. 中文高频 FAQ 直出库（严格基于官方 3 份资料清洗 + 融合 + 场景补全）
# ==============================================================================
FAQ_ZH = [
    # --- A. 迎宾身份与酒店概况 ---
    (
        "你好，你是谁？你能帮我做什么？",
        "您好，欢迎光临嘉兴南湖雷迪森酒店！我是酒店大堂的智能迎宾助手，可以为您介绍酒店设施和餐饮、推荐嘉兴周边景点和游玩路线、引导您前往自助入住机或大堂各区域，也支持中英日韩多语言交流，请问有什么可以帮您？",
    ),
    (
        "你们酒店叫什么名字？具体地址在哪里？",
        "本酒店是嘉兴南湖雷迪森酒店，位于嘉兴市南湖区亚太路906号，地处嘉兴科技城核心板块，共22层，2026年1月正式启幕，是浙江雷迪森酒店集团运营管理的高端综合性商务酒店。",
    ),
    (
        "酒店一共有多少间客房？有哪些房型？",
        "酒店共有225间高端客房，集中在14至22层高层区域，单房面积40平方米起并配全景落地窗。包含标准间125间、大床房82间、亲子房8间、套房9间和无障碍房1间，涵盖兴悦雅致、嘉悅雅宸、嘉悅雅尊大床房、嘉悅雅轩亲子房、嘉禾雅玺行政套房及嘉禾亲子三间套等房型。",
    ),
    (
        "酒店房间里有哪些智能设备和配置？",
        "酒店全屋搭载智能客控系统，可语音控制灯光、窗帘和空调；配备步入式卫生间与独立浴缸、65英寸支持投屏的高清电视、高速全屋网络、迷你吧咖啡茶水、双层遮光窗帘、私人保险柜及降噪隔音设计，亲子房还专属配有儿童洗漱用品。",
    ),
    # --- B. 入住、退房与证件政策（原官方 FAQ 清洗版） ---
    (
        "未成年人可以单独入住吗？",
        "您好，根据公安住宿规定，未成年人不可单独入住酒店，必须有监护人陪同登记入住，感谢您的理解与配合。",
    ),
    (
        "一张身份证可以开两间房吗？",
        "不可以的。公安系统要求一人一证、实名实登，每一位入住宾客都需要出示本人有效身份证件登记，一间房至少一位实名登记，两间房需要对应登记有效证件。",
    ),
    (
        "预订填写的入住人姓名可以更改吗？",
        "可以的。未入住前可联系预订平台或酒店前台修改入住人信息，到店后须由修改后的本人持有效证件办理入住，不可冒用他人信息。",
    ),
    (
        "我线上订房忘记填特殊备注，到店还能安排吗？",
        "可以的。您到店后可随时告知前台您的偏好，我们会结合当日房态，优先为您安排高楼层、安静房型或不靠电梯等需求。",
    ),
    (
        "港澳通行证、台湾通行证、护照可以办理入住吗？",
        "可以的。酒店具备外宾及港澳台接待资质，支持有效期内的护照、港澳台居民通行证和回乡证办理登记入住。",
    ),
    (
        "入住需要人脸识别吗？可以多人同住只拍一个人吗？",
        "根据公安住宿管理要求，所有入住人员均需完成实名登记和人脸识别，不可多人同住仅登记一人，麻烦您配合办理。",
    ),
    (
        "怎么使用自助入住机办理入住？你能帮我办入住和收款吗？",
        "我可以带您前往大堂自助入住机并一步步引导您操作，流程是先放置身份证、再完成人脸核验、最后领取房卡。需要说明的是，实名核验和费用结算均由自助设备或前台工作人员完成，机器人只负责流程引导，如遇异常我会立即通知前台协助您。",
    ),
    (
        "凌晨到店算当天入住还是前一天？退房是几点？",
        "凌晨00:00至06:00到店，统一按前一天订单入住，次日中午12:00正常退房；如需凌晨特惠半日房，可咨询前台当日是否有空余房源。",
    ),
    (
        "退房后可以在酒店大堂久坐休息吗？",
        "可以的。退房后您可免费在大堂和大堂吧公共区域休息等候，如需饮水、纸巾等基础用品，可随时联系前台。",
    ),
    (
        "可以无接触办理入住、退房吗？",
        "支持基础无接触服务，您可线上确认订单，退房时在前台快速扫码办理，高效便捷。",
    ),
    (
        "续住怎么收费？还需要重新刷押金吗？",
        "续住房价以当日实时售价为准，前台可为您核算总价；若原押金未到期且无额外消费，无需重复刷卡，直接顺延即可。",
    ),
    (
        "临时需要钟点房，有时间段限制吗？",
        "酒店提供钟点房服务，具体可用时段和价格以当日房态为准，详询前台工作人员。",
    ),
    # --- C. 客房设施与服务（原官方 FAQ 清洗版） ---
    (
        "房间有一次性洗漱用品吗？",
        "客房标配免费一次性洗漱用品，包括牙具、梳子、浴帽、剃须套装和拖鞋等，如需增补可随时致电前台。",
    ),
    (
        "房间有热水吗？24小时供应吗？",
        "酒店全屋24小时供应恒温热水，水压稳定，全天候保障您的洗漱用水需求。",
    ),
    (
        "房间窗户可以打开通风吗？",
        "为保障宾客安全，客房采用限位开窗设计，可小幅通风，无法完全敞开，兼顾通风与安全。",
    ),
    (
        "房间有遮光窗帘吗？睡眠光线好不好？",
        "所有客房均配备纱帘加厚遮光双层窗帘，遮光效果良好，白天也能营造安静昏暗的休息环境。",
    ),
    (
        "房间有保险柜吗？贵重物品可以存放吗？",
        "客房内配有免费私人保险柜，方便存放手机、电脑和首饰等贵重物品；您也可交由前台贵重物品寄存处保管。",
    ),
    (
        "房间蚊虫多吗？酒店有消杀吗？",
        "酒店定期对客房和公共区域进行蚊虫消杀与清洁消毒。如入住后发现蚊虫，请随时联系前台，我们会立即安排处理并提供驱蚊用品。",
    ),
    (
        "高楼层会不会电梯吵、设备吵？",
        "酒店客房远离设备机房与电梯井，全屋采用降噪隔音设计；如果您对声音特别敏感，前台可优先为您安排安静楼层和远离电梯的房间。",
    ),
    (
        "有没有安静房、远离楼道的房型？",
        "有的。预订或到店时备注需要安静房型，前台会优先为您安排远离电梯、楼道或走廊尽头的安静房源。",
    ),
    (
        "房间电视可以投屏、看会员影视吗？",
        "客房65英寸高清电视支持手机投屏，自带基础影视频道，如需观看会员影视可自行登录您的个人账号。",
    ),
    (
        "可以临时借用充电器、数据线、雨伞、轮椅等吗？",
        "可以的。前台提供充电器、数据线、雨伞和轮椅等便民物品，支付押金借用、退房归还即可退回押金。",
    ),
    (
        "酒店有雨伞借用服务吗？",
        "有的。雨天可免费借用酒店雨伞，在前台支付押金登记借用，退房归还时即退回押金。",
    ),
    (
        "酒店房间每日都会打扫吗？可以免打扫或加扫吗？",
        "住店期间客房每日定时打扫、更换布草并补充用品；您也可以自由选择免打扫或延迟打扫，如需中途加扫或增补物品，随时致电前台即可安排。",
    ),
    (
        "可以提供儿童牙刷、儿童拖鞋、床围、婴儿床吗？",
        "酒店免费提供儿童专用牙具和儿童拖鞋，致电前台即可申领；床围和婴儿床可按需调配，数量有限，先到先得。",
    ),
    # --- D. 餐饮、营业时间与饮食政策（融合两份文档，统一口径） ---
    (
        "酒店自助早餐在哪里吃？几点到几点？周末会延长吗？",
        f"您好，自助早餐位于13楼“嘉”咖啡西餐厅，{CONFIG['breakfast_weekday_cn']}，{CONFIG['breakfast_weekend_cn']}，节假日无休，具体安排以当日餐厅公告为准。餐品涵盖中西美食和嘉兴本地特色面档。",
    ),
    (
        "环球美食自助晚餐在哪里用餐？什么时间开放？",
        "环球美食自助晚餐位于13楼“嘉”咖啡西餐厅，每周五、周六晚17:30至20:30开餐，提供海鲜刺身、铁板烧烤、小火锅、本地小吃和精致甜品等百余款美食。",
    ),
    (
        "小孩身高多少免早餐？自助餐儿童怎么收费？",
        "酒店自助早餐和自助餐均按儿童身高收费：1.2米以下免费，1.2至1.5米半价，1.5米以上按全价收费，具体价格可咨询前台或餐厅。",
    ),
    (
        "早餐可以打包带走吗？可以换时段或延迟吃吗？",
        "自助早餐仅限在13楼西餐厅堂食，不支持整体打包；请在早餐营业时间内用餐，临近闭餐时段会逐步收餐。",
    ),
    (
        "中餐厅在哪里？营业时间是几点？中午晚上都开吗？",
        "“云禾”中餐厅位于酒店12楼，午餐营业时间为11:00至14:00，晚餐营业时间为17:00至21:00，午晚及节假日均正常营业，主打嘉兴本地家常菜、新派杭帮菜、精品粤菜、海鲜和特色果木烤鸭。",
    ),
    (
        "大堂吧在哪里？营业时间是几点？",
        "“曜”大堂吧位于酒店1楼大堂区域，营业时间为10:00至20:00，提供精品咖啡、茗茶、功夫茶表演、新鲜烘焙茶点和轻奢餐食。",
    ),
    (
        "酒店下午茶几点开始、几点结束？需要预约吗？",
        "1楼“曜”大堂吧下午茶供应时间为14:00至16:00，需提前一天预约；常规咖啡、饮品和甜品到店即可点单，多人聚会建议提前告知前台预留座位。",
    ),
    (
        "客房送餐服务营业时间是几点？深夜可以送餐吗？",
        "酒店客房送餐服务时间为11:00至20:00，需加收10%服务费。深夜暂不提供客房送餐，如需饮用水或基础零食，可致电前台安排配送。",
    ),
    (
        "不吃牛羊肉、不吃辣或食物过敏可以单独备餐吗？",
        "可以的。请提前告知前台或餐厅工作人员您的忌口或过敏食材，我们会优先为您搭配清淡、无辣或避开对应过敏原的餐品。",
    ),
    (
        "酒店可以提供素食餐或减脂餐吗？",
        "可以的。自助早餐配有丰富的素食、粗粮和轻食菜品；正餐如需纯素食套餐或减脂餐，可提前预约定制。",
    ),
    (
        "可以自带酒水、食材在包厢用餐吗？",
        "酒店包厢可适度自带酒水，不收开瓶费；但为保障食品安全，禁止携带外来熟食和半成品食材入店食用，其他特殊食材需求请提前与餐厅沟通。",
    ),
    # --- E. 交通、停车、洗衣与便民服务 ---
    (
        "酒店离嘉兴南站、嘉兴站有多远？打车要多久？",
        "酒店距嘉兴南站约7.5公里，车程约20分钟；距嘉兴站约10公里，车程约25分钟。去南湖景区和月河历史街区车程也都在20至25分钟左右。",
    ),
    (
        "酒店停车收费吗？可以多次进出吗？有新能源充电桩吗？",
        "酒店配有大型地下免费停车场，并设有新能源专用充电车位。入住期间在前台领取停车券，退房当日有效期内可免费不限次数进出，外地车牌也能正常免费停放。",
    ),
    (
        "外地车牌可以正常停车、入住吗？",
        "完全可以，酒店无外地车牌限制，所有合规车辆均可正常入住并免费停放于地下停车场。",
    ),
    (
        "酒店附近有共享单车、公交站吗？",
        "酒店门口周边设有共享单车停放点，附近也临近公交站点，短途出行和周边游玩都很方便。",
    ),
    (
        "酒店有没有健身房？在几楼？开放时间是几点？",
        "酒店健身房位于13楼，每日06:00至22:00开放，全年无休，对住店客人免费开放，无需预约即可刷卡使用。",
    ),
    (
        "酒店有没有自助洗衣房？可以烘干和熨衣服吗？",
        "有的。酒店18楼设有自助洗衣房，开放时间为08:00至22:00，配齐洗衣机、烘干机、熨烫机、熨斗、熨衣板及洗涤用品，方便您自助洗护衣物。",
    ),
    (
        "酒店有儿童乐园或游泳嬉水的地方吗？",
        "有的。13楼设有室内儿童乐园，开放时间为10:00至20:00；1楼还设有夏季限定户外儿童嬉水池，7至9月每日16:00至20:00开放。",
    ),
    (
        "酒店可以打印、复印资料吗？",
        "可以的。酒店前台提供简易打印和复印服务，具体收费标准可咨询前台工作人员。",
    ),
    (
        "酒店可以代收快递、外卖吗？外卖能直接送上房间吗？",
        "前台可免费为住店宾客代收快递和外卖。为保障客房安全，外卖统一送至前台，小件外卖会由送物机器人帮您配送至房间，大件或快递会通知您到前台领取，下单时请写明姓名、房号和联系电话。",
    ),
    # --- F. 会议、婚宴、开票与安全 ---
    (
        "酒店有哪些会议室和宴会厅？面积多大？",
        "酒店拥有约3000平方米专业会宴空间及1200平方米户外草坪：1楼有750平方米四季国际宴会厅（可分A厅450平、B厅150平、C厅150平）、年代厅180平和禾城会客厅50平；2楼有菱舟会客厅50平、中兴厅105平、科创厅105平（两厅可连通）、集贤厅105平、科圣厅105平和智慧厅120平；13楼有南湖厅160平（可分两个80平厅）。",
    ),
    (
        "酒店户外草坪在哪里？多大面积？",
        "酒店户外草坪位于1楼，面积达1200平方米，适合举办浪漫户外婚宴仪式、新品发布会、公司派对、草坪BBQ和大型酒会。",
    ),
    (
        "会议室可以短租半天或按小时租吗？提供茶水茶歇吗？",
        "支持小时租、半天租和日租。常规会议免费提供饮用水和纸笔，也可以按需定制中式茶歇、西式甜品、水果和饮品服务，可联系销售定制方案。",
    ),
    (
        "婚宴可以自带婚庆、婚纱、布置团队吗？",
        "可以的。酒店不强制绑定合作婚庆团队，宾客可自带婚庆布置和婚纱摄影团队，酒店会提供基础场地配套支持。",
    ),
    (
        "企业团建可以提供住宿加餐饮加会议一站式套餐吗？",
        "支持的。酒店可定制包含团队住房、团餐、会议场地和简易活动布置的一站式团建套餐，您可前往前台，我们会安排专属销售经理一对一为您对接。",
    ),
    (
        "酒店前台是24小时营业吗？深夜到店有人接待吗？",
        "酒店前台和安保岗位均为24小时全天候在岗，无论深夜或凌晨几点到店，都可正常办理入住、退房、续费、咨询和借物等全部业务。",
    ),
    (
        "酒店消防安保到位吗？遇到骚扰或陌生人敲门怎么办？",
        "酒店全域覆盖监控与消防设施，安保人员24小时巡逻值守。如遇陌生人敲门或骚扰，请千万不要开门，立即拨打前台内线电话，安保人员会第一时间上门核查处理。",
    ),
    (
        "酒店楼道、房间或公共区域可以吸烟吗？",
        "本酒店实行全域无烟管理，客房、楼道、大堂等所有室内公共区域均禁止吸烟，违规吸烟将收取清洁违约金，感谢您的理解与配合。",
    ),
    (
        "酒店可以开增值税专用发票吗？线上订房怎么开票？",
        "酒店支持开具增值税普通发票和专用发票，常规项目为住宿费、餐饮费或会务服务费。线上平台付款订单的开票规则以对应预订平台为准，部分支持酒店线下补开，可到前台核实办理。",
    ),
    (
        "身体不舒服、突发不适，酒店可以提供帮助吗？",
        "请别担心，酒店前台常备基础应急便民药品、体温计和创可贴等物资；如果身体不适较为严重，我们会立即协助您拨打120急救电话并配合联系就医。",
    ),
    # --- G. 全楼层点位与包厢精确索引（修复遗漏与12/13楼包厢拆分） ---
    (
        "酒店各营业点位和设施分别在几楼？",
        "为您整理酒店楼层分布：1楼是前台大堂、曜大堂吧、四季国际宴会厅、年代厅、禾城会客厅，以及户外草坪和夏季儿童嬉水池；2楼是菱舟会客厅、中兴厅、集贤厅、科创厅、科圣厅、智慧厅；12楼是云禾中餐厅、禾小馆平价海鲜餐厅以及1至3号和5至11号共10间包厢；13楼是嘉咖啡西餐厅、南湖厅、健身房、儿童乐园以及12号由拳和13号禾兴两间云顶包厢；14至22楼是客房，18楼配有自助洗衣房。",
    ),
    (
        "酒店一共有几个中餐包厢？分别在几楼？",
        "酒店共有12间中餐包厢：其中10间在12楼云禾中餐厅（1号烟雨画楼、2号湖心揽月、3号月河枕水、5号梅湾寻幽、6号范蠡湖光、7号三塔流韵、8号盐官潮鸣、9号乌镇听橹、10号西塘廊影、11号菱洲映月，不含4号），另外2间云顶包厢在13楼（12号由拳包厢、13号禾兴包厢）。",
    ),
    ("曜大堂吧在哪里？", "曜大堂吧位于酒店1楼大堂区域，营业时间为10:00至20:00。"),
    ("四季国际宴会厅在哪里？", "四季国际宴会厅位于酒店1楼，面积750平方米。"),
    ("年代厅在哪里？", "年代厅位于酒店1楼，面积180平方米。"),
    ("禾城会客厅在哪里？", "禾城会客厅位于酒店1楼，面积50平方米。"),
    ("菱舟会客厅在哪里？菱舟厅在哪里？", "菱舟会客厅（菱舟厅）位于酒店2楼，面积50平方米。"),
    ("中兴厅在哪里？", "中兴厅位于酒店2楼，面积105平方米，可与科创厅连通使用。"),
    ("集贤厅在哪里？", "集贤厅位于酒店2楼，面积105平方米。"),
    ("科创厅在哪里？", "科创厅位于酒店2楼，面积105平方米，可与中兴厅连通使用。"),
    ("科圣厅在哪里？", "科圣厅位于酒店2楼，面积105平方米。"),
    ("智慧厅在哪里？", "智慧厅位于酒店2楼，面积120平方米。"),
    ("南湖厅在哪里？", "南湖厅位于酒店13楼，面积160平方米，可拆分为南湖厅1和南湖厅2。"),
    ("云禾中餐厅在哪里？", "云禾中餐厅位于酒店12楼，午餐11:00-14:00，晚餐17:00-21:00。"),
    ("禾小馆平价海鲜餐厅在哪里？禾小馆在哪里？", "禾小馆平价海鲜餐厅位于酒店12楼。"),
    ("嘉咖啡西餐厅在哪里？", "“嘉”咖啡西餐厅位于酒店13楼，提供自助早餐以及周五、周六环球美食自助晚餐。"),
    ("1号包厢烟雨画楼在哪里？VIP1包厢在哪里？", "1号烟雨画楼包厢（VIP1）位于酒店12楼云禾中餐厅。"),
    ("2号包厢湖心揽月在哪里？VIP2包厢在哪里？", "2号湖心揽月包厢（VIP2）位于酒店12楼云禾中餐厅。"),
    ("3号包厢月河枕水在哪里？VIP3包厢在哪里？", "3号月河枕水包厢（VIP3）位于酒店12楼云禾中餐厅。"),
    ("5号包厢梅湾寻幽在哪里？VIP5包厢在哪里？", "5号梅湾寻幽包厢（VIP5）位于酒店12楼云禾中餐厅。"),
    ("6号包厢范蠡湖光在哪里？VIP6包厢在哪里？", "6号范蠡湖光包厢（VIP6）位于酒店12楼云禾中餐厅。"),
    ("7号包厢三塔流韵在哪里？VIP7包厢在哪里？", "7号三塔流韵包厢（VIP7）位于酒店12楼云禾中餐厅。"),
    ("8号包厢盐官潮鸣在哪里？VIP8包厢在哪里？", "8号盐官潮鸣包厢（VIP8）位于酒店12楼云禾中餐厅。"),
    ("9号包厢乌镇听橹在哪里？VIP9包厢在哪里？", "9号乌镇听橹包厢（VIP9）位于酒店12楼云禾中餐厅。"),
    ("10号包厢西塘廊影在哪里？VIP10包厢在哪里？", "10号西塘廊影包厢（VIP10）位于酒店12楼云禾中餐厅。"),
    ("11号包厢菱洲映月在哪里？VIP11包厢在哪里？", "11号菱洲映月包厢（VIP11）位于酒店12楼云禾中餐厅。"),
    ("云顶包厢在哪里？", "云顶包厢位于酒店13楼，包含12号由拳包厢和13号禾兴包厢。"),
    ("12号由拳包厢在哪里？VIP12包厢在哪里？", "12号由拳包厢（VIP12）位于酒店13楼云顶包厢区域。"),
    ("13号禾兴包厢在哪里？VIP13包厢在哪里？", "13号禾兴包厢（VIP13）位于酒店13楼云顶包厢区域。"),
    # --- H. 嘉兴周边景点与路线高频问答（来自周边景点游玩全攻略） ---
    (
        "酒店附近有什么适合饭后散步、最近的地方吗？",
        "推荐酒店附近的槜李湖中央公园，距离仅约1.9公里、车程8分钟。那里湖面开阔、步道平整、人少清幽，非常适合傍晚散步、夜跑和看日落，免费开放无需预约，逛1小时左右很舒服。",
    ),
    (
        "南湖景区怎么去？要门票吗？附近有什么逛吃的？",
        "南湖景区距酒店约6.5公里、车程20分钟，建议游玩3到4小时。景区免费入园，乘船登湖心岛看烟雨楼和红船旧址需单独购票；紧邻的南湖天地是网红滨水商圈，逛完可以直接吃饭、喝茶和拍照打卡。",
    ),
    (
        "嘉兴博物馆离酒店多远？需要门票吗？周一开门吗？",
        "嘉兴博物馆距酒店约8公里、车程20分钟，建议游览2到2.5小时。凭身份证免费入馆，可了解7000年马家浜文化、吴越历史与南湖红色文脉。注意博物馆周一闭馆（法定节假日除外），很适合与南湖景区安排一日联游。",
    ),
    (
        "晚上想去逛街吃嘉兴本地小吃，推荐去哪里？",
        "非常推荐去月河历史街区！距酒店约8公里、车程20分钟，全天免费开放。它是嘉兴原生态运河古街，晚上红灯笼亮起特别美，还能打卡嘉兴粽子、文虎酱鸭和海棠糕等本地小吃，建议逛2到3小时，也可以顺路打卡文生修道院和运河文化公园。",
    ),
    (
        "子城遗址公园值得去吗？离酒店多远？",
        "很值得去！子城遗址公园距酒店约7公里、车程20分钟，免费开放，建议玩1.5到2小时。它是嘉兴建城近两千年的城市原点，保留了古城谯楼、城墙遗址和古木园林，非常适合古风拍照和人文漫步。",
    ),
    (
        "嘉兴天主堂（圣母显灵堂）可以进去参观吗？几点去拍照好看？",
        "圣母显灵堂（嘉兴天主堂）距酒店约7.5公里、车程20分钟，是哥特式红砖双塔网红建筑。目前教堂内部暂不对外开放，外部建筑和广场可免费参观拍照，傍晚亮灯后氛围感最好，建议和附近的子城遗址、瓶山公园串联打卡。",
    ),
    (
        "瓶山公园有什么特色？远不远？",
        "瓶山公园距酒店约7.8公里、车程20分钟，免费开放，逛1小时左右即可。它是老嘉兴城中心的古典园林，人少清幽、古木参天，紧邻天主堂和子城遗址公园，非常适合半日串联慢游。",
    ),
    (
        "文生修道院和运河文化公园怎么样？适合拍照吗？",
        "非常适合文艺拍照和慢游！距酒店约8.5公里、车程24分钟，免费开放，建议玩1到1.5小时。百年复古建筑配香樟古树和京杭大运河步道，人少不商业化，出片率很高，可以和月河历史街区搭配游玩。",
    ),
    (
        "带小孩亲子出游，酒店周边推荐去哪里玩？",
        "带小朋友首推湘家荡旅游度假区，距酒店约11公里、车程20分钟，有网红月亮湾沙滩、环湖骑行绿道和露营草坪，免费入园（沙滩和小火车另收费），周边还有农家土菜馆，玩3到4小时很充实。喜欢室内文化研学也可以去嘉兴博物馆，酒店13楼也有儿童乐园哦。",
    ),
    (
        "梅花洲景区好玩吗？离酒店远吗？",
        "梅花洲距酒店约12.7公里、车程26分钟，需购票入园，建议玩2到3小时。它因河道呈五瓣梅花得名，商业化低，有千年古银杏、石佛寺和古桥老街，春天看花、秋天看银杏都很美，适合田园慢游。",
    ),
    (
        "从酒店去西塘古镇或乌镇远吗？怎么选？",
        "两个古镇都很适合一日游：西塘古镇距酒店约38公里、车程50分钟，主打千米烟雨长廊和梦幻水乡夜景，适合半天到全天；乌镇距酒店约44公里、车程60分钟，分原生态的东栅和夜景震撼的西栅，摇橹船体验极佳，建议安排全天。看您更偏好轻松闲逛还是深度体验哦。",
    ),
    (
        "在嘉兴只有半天时间，怎么安排游玩路线？",
        "半天时间为您推荐两条经典线：喜欢历史古建打卡可选【人文古城半日线】，串联子城遗址公园、圣母显灵堂和瓶山公园；如果偏爱傍晚看夜景吃小吃，可选【运河夜景休闲线】，先逛文生修道院运河公园，再去月河历史街区吃美食赏夜色。",
    ),
    (
        "在嘉兴玩一整天，有什么推荐路线？",
        "一整天为您推荐两条路线：第一次来嘉兴推荐【文博南湖一日线】，上午逛嘉兴博物馆（周一闭馆），下午游南湖景区登湖心岛，傍晚在南湖天地吃饭打卡；如果向往经典江南水乡，可以直接安排【西塘或乌镇全天深度游】。",
    ),
    (
        "嘉兴有什么必吃的本地特色美食？",
        "来嘉兴强烈推荐品尝嘉兴粽子、文虎酱鸭和海棠糕，在月河历史街区可以一站式打卡；想吃地道水乡农家菜可以去湘家荡周边；在酒店内12楼云禾中餐厅也能品尝到正宗嘉兴本地家常菜、新派杭帮菜，13楼早餐还有嘉兴特色面档哦。",
    ),
    # --- I. 大堂导览、OTA 好评与服务礼仪高频问答 ---
    (
        "前台在哪里？你能带我去前台吗？",
        "酒店前台就在1楼大堂核心区域，24小时为您服务。如果您需要，我现在就可以带您过去，请跟我来！",
    ),
    (
        "自助入住机在哪里？能带我去吗？",
        "自助入住机位于1楼大堂区域，我可以马上带您过去，并为您语音讲解放身份证、人脸核验和取房卡的每一步操作，请跟我来！",
    ),
    (
        "电梯口在哪里？洗手间和行李寄存处在哪里？",
        "大堂电梯口、公共洗手间和行李寄存处均位于1楼大堂区域，您告诉我具体想去哪一处，我现在就能带您过去！",
    ),
    (
        "你们酒店有什么好评活动或评价激励吗？",
        f"感谢您对嘉兴南湖雷迪森酒店的认可！如果您对本次入住和服务满意，欢迎在您的预订平台为我们点亮五星好评并分享图文体验，{CONFIG['ota_incentive_cn']}。大屏上也为您展示了便捷入口哦。",
    ),
    (
        "谢谢你的帮忙，再见！",
        f"不客气，很高兴能为您服务！如果您觉得今天的接待和入住体验还不错，欢迎在预订平台为我们留下五星好评，{CONFIG['ota_incentive_cn']}。祝您在嘉兴南湖雷迪森酒店度过愉快的时光！",
    ),
]


# ==============================================================================
# 2. 英文高频 FAQ（加分 P3 · English）
# ==============================================================================
FAQ_EN = [
    (
        "Hello! Who are you and how can you help me?",
        "Hello and welcome to Landison Hotel Jiaxing Nanhu! I am the lobby smart concierge robot. I can introduce hotel facilities and dining, recommend Jiaxing attractions and itineraries, guide you to the front desk or self-check-in kiosk, and assist in Chinese, English, Japanese, and Korean. How may I help you today?",
    ),
    (
        "What is the hotel address and overview?",
        "Landison Hotel Jiaxing Nanhu is located at No. 906 Yatai Road, Nanhu District, Jiaxing (Jiaxing Science and Technology City CBD). Opened in January 2026, this 22-story upscale business and leisure hotel is managed by Zhejiang Landison Hotel Group.",
    ),
    (
        "Can foreign guests check in with a passport?",
        "Yes! Our hotel is authorized to welcome international guests as well as guests from Hong Kong, Macau, and Taiwan. Please present a valid passport or travel permit at check-in. Every staying guest must register with their own valid ID and complete facial verification per local regulations.",
    ),
    (
        "How do I use the self-check-in kiosk?",
        "I can guide you directly to the self-check-in kiosk in the 1st-floor lobby and walk you through each step: scanning your ID, completing facial verification, and collecting your room card. Please note that identity verification and payment are handled securely by the kiosk or front desk staff.",
    ),
    (
        "Can minors check in alone? Can one ID book two rooms?",
        "Under local public security regulations, minors cannot check in alone and must be accompanied by a guardian. Also, each room requires at least one guest's own valid ID, so one ID cannot be used to register two separate rooms.",
    ),
    (
        "If I arrive after midnight, how is my stay counted?",
        "Arrivals between 00:00 and 06:00 are counted under the previous night's booking with standard check-out at 12:00 noon the next day. For half-day early-morning room availability, please check with our 24-hour front desk.",
    ),
    (
        "Is the front desk open 24 hours?",
        "Yes, both our front desk and security team operate 24/7, so you can check in, check out, extend your stay, or request assistance at any hour.",
    ),
    (
        "Where is breakfast served and what are the hours?",
        f"Buffet breakfast is served at Jia Cafe Western Restaurant on the 13th floor, {CONFIG['breakfast_en']}. It features Chinese and Western dishes as well as local Jiaxing noodles. Children under 1.2m eat free, 1.2–1.5m are half price, and over 1.5m are full price.",
    ),
    (
        "Is there a buffet dinner at the hotel?",
        "Yes! Our International Buffet Dinner is held at Jia Cafe on the 13th floor every Friday and Saturday from 17:30 to 20:30, featuring seafood sashimi, grill, hot pot, international dishes, local snacks, and desserts.",
    ),
    (
        "Where is the Chinese restaurant and when is it open?",
        "Yunhe Chinese Restaurant is on the 12th floor, open for lunch from 11:00 to 14:00 and dinner from 17:00 to 21:00 daily. It serves Jiaxing local specialties, Hangzhou cuisine, Cantonese dishes, seafood, and wood-fired roast duck, with 10 private rooms on the 12th floor and 2 Cloud-Top private rooms on the 13th floor.",
    ),
    (
        "Where is the lobby lounge and what are the afternoon tea hours?",
        "Yao Lobby Lounge is on the 1st floor, open daily from 10:00 to 20:00 for coffee, tea, and pastries. Afternoon tea is served from 14:00 to 16:00 and requires reservation one day in advance.",
    ),
    (
        "Do you offer room service?",
        "Yes, in-room dining is available from 11:00 to 20:00 with a 10% service charge. Late-night room service is not available, though the front desk can deliver bottled water or basic snacks upon request.",
    ),
    (
        "Can the restaurant accommodate vegetarian meals or food allergies?",
        "Certainly. Our breakfast buffet includes vegetarian and light options, and for lunch or dinner we can prepare customized vegetarian, low-fat, or allergen-free meals if you inform the front desk or restaurant in advance.",
    ),
    (
        "What types of guest rooms do you have and what smart features are included?",
        "We have 225 rooms on floors 14 to 22, starting from 40 square meters with panoramic floor-to-ceiling windows. Rooms include voice-controlled smart lighting, curtains, and AC, a walk-in bathroom with separate bathtub, 65-inch casting-enabled TV, high-speed Wi-Fi, minibar coffee and tea, blackout curtains, and a personal safe.",
    ),
    (
        "Where is the gym and what are its opening hours?",
        "The fitness center is on the 13th floor, open daily from 06:00 to 22:00. It is complimentary for all in-house guests with no reservation required.",
    ),
    (
        "Is there a self-service laundry room?",
        "Yes, our self-service laundry room is on the 18th floor, open from 08:00 to 22:00, equipped with washers, dryers, irons, ironing boards, and detergent.",
    ),
    (
        "Do you have facilities for kids?",
        "Yes! We have an indoor Kids' Playroom on the 13th floor (10:00–20:00) and a seasonal outdoor Kids' Splash Pool on the 1st floor (July–September, 16:00–20:00). Free kids' toothbrushes and slippers are available from the front desk, and cribs or bed rails can be arranged upon request.",
    ),
    (
        "Is parking free? Do you have EV chargers?",
        "Yes, we offer a large complimentary underground parking garage with dedicated EV charging spaces. Ask the front desk for a parking voucher to enjoy unlimited free entry and exit during your stay.",
    ),
    (
        "How far is the hotel from Jiaxing South Railway Station and Jiaxing Station?",
        "Jiaxing South High-Speed Railway Station is about 7.5 km away (around 20 minutes by car), and Jiaxing Railway Station is about 10 km away (around 25 minutes by car).",
    ),
    (
        "Can I receive food delivery or packages at the hotel?",
        "Yes, the front desk receives packages and food deliveries free of charge. For guest safety, food deliveries are left at the front desk and small orders can be delivered to your room by our delivery robot.",
    ),
    (
        "Can I borrow a charger, umbrella, or wheelchair?",
        "Yes, chargers, cables, umbrellas, and wheelchairs are available to borrow from the front desk with a refundable deposit.",
    ),
    (
        "Is smoking allowed in the hotel?",
        "No, Landison Hotel Jiaxing Nanhu is a 100% smoke-free hotel. Smoking is prohibited in all guest rooms, corridors, lobby, and public areas, and a cleaning fee applies for violations.",
    ),
    (
        "Which floors are the hotel facilities located on?",
        "Floor 1: Front Desk, Yao Lobby Lounge, Four Seasons Grand Ballroom, Niandai Hall, Hecheng Salon, outdoor lawn, and summer splash pool. Floor 2: Six meeting rooms (Lingzhou, Zhongxing, Jixian, Kechuang, Kesheng, Zhihui). Floor 12: Yunhe Chinese Restaurant, Hexiaoguan Seafood, and Private Rooms 1–3 & 5–11. Floor 13: Jia Cafe, Nanhu Hall, Gym, Kids' Playroom, and Cloud-Top Rooms 12 & 13. Floors 14–22: Guest Rooms (Laundry on Floor 18).",
    ),
    (
        "What are the must-visit attractions near the hotel in Jiaxing?",
        "Nearby highlights include Zuili Lake Central Park (8 min drive, ideal for sunset walks), Nanhu Scenic Area & Nanhu Tiandi (20 min, iconic lake and waterfront dining), Yuehe Historic Street (20 min, best for evening strolls and local snacks), and Jiaxing Museum (20 min, closed Mondays). For full-day water town trips, Xitang is 50 minutes away and Wuzhen is 60 minutes away.",
    ),
    (
        "What do you recommend for a half-day or evening trip?",
        "For an evening outing, we highly recommend Yuehe Historic Street (20 min drive, free entry), famous for glowing red lanterns along the Grand Canal and local delicacies like Jiaxing Zongzi and roasted duck. For a daytime half-day cultural loop, visit Zicheng Ruins Park, the Gothic Catholic Church (exterior), and Pingshan Park.",
    ),
    (
        "Should I visit Xitang or Wuzhen Water Town?",
        "Both are iconic Jiangnan water towns! Xitang is about 50 minutes away (38 km), famous for its kilometer-long covered riverside corridors and dreamy night views, great for half a day or a full day. Wuzhen is about 60 minutes away (44 km), offering traditional local life in East Scenic Zone and stunning illuminated canals with wooden boat rides in West Scenic Zone for a full-day trip.",
    ),
    (
        "Where is good for family outings with kids?",
        "Xiangjiadang Tourist Resort (20 min drive) is a top family pick with Moon Bay Beach, lakeside cycling paths, camping lawns, and farmhouse cuisine. Jiaxing Museum (20 min, closed Mondays) is also wonderful for family cultural exploration.",
    ),
    (
        "Can you show me the way to the front desk, elevators, or restroom?",
        "Of course! Please let me know whether you would like to go to the front desk, self-check-in kiosk, elevators, restroom, luggage storage, or banquet hall, and I will gladly lead the way.",
    ),
    (
        "Thank you for your help!",
        f"You're very welcome! If you enjoyed our service today, we would truly appreciate a 5-star review on your booking platform. {CONFIG['ota_incentive_en']}. Have a wonderful stay at Landison Hotel Jiaxing Nanhu!",
    ),
]


# ==============================================================================
# 3. 日文高频 FAQ（加分 P3 · 日本語）
# ==============================================================================
FAQ_JA = [
    (
        "こんにちは、あなたは何ができますか？",
        "いらっしゃいませ！嘉興南湖レディソンホテルへようこそ。私はロビー案内ロボットです。館内施設やレストランのご案内、嘉興周辺の観光スポット・モデルコースのご提案、フロントやセルフチェックイン機への道案内まで、日本語・英語・韓国語・中国語で承ります。何かお手伝いできることはございますか？",
    ),
    (
        "ホテルの住所と概要を教えてください。",
        "当ホテルは「嘉興南湖レディソンホテル（嘉兴南湖雷迪森酒店）」で、嘉興市南湖区亜太路906号（嘉興科技城エリア）に位置しております。2026年1月に開業した地上22階建ての高級ビジネス＆リゾートホテルです。",
    ),
    (
        "パスポートでチェックインできますか？",
        "はい、当ホテルは海外のお客様のご宿泊に対応しております。有効なパスポートをご提示ください。なお、現地の規定により、ご宿泊される全員様の身分証登録と顔認証が必要となります。",
    ),
    (
        "セルフチェックイン機はどうやって使いますか？",
        "1階ロビーのセルフチェックイン機までご案内し、身分証の読み取り、顔認証、ルームキーの受け取りまで順番にご説明いたします。なお、本人確認とお支払いは専用端末またはフロントスタッフが行いますのでご安心ください。",
    ),
    (
        "フロントは24時間対応ですか？深夜チェックインは可能ですか？",
        "はい、フロントおよび警備スタッフは24時間常駐しておりますので、深夜・早朝のご到着でも通常通りチェックインいただけます。なお、午前0時〜6時のご到着は前日宿泊扱いとなり、翌日正午12時チェックアウトとなります。",
    ),
    (
        "朝食会場はどこですか？何時から何時までですか？",
        f"朝食ビュッフェは13階の「嘉（ジア）」カフェ西洋レストランにてご用意しております。{CONFIG['breakfast_ja']}。和洋中の料理に加え、嘉興名物の麺コーナーもございます。お子様は身長1.2m未満無料、1.2〜1.5mは半額です。",
    ),
    (
        "ディナービュッフェはありますか？",
        "はい、13階「嘉」カフェにて毎週金曜・土曜の17:30〜20:30にインターナショナル・ディナービュッフェを開催しております。シーフード、鉄板焼き、ミニ火鍋、地元グルメ、デザートなど100種類以上をお楽しみいただけます。",
    ),
    (
        "中華レストランはどこにありますか？営業時間は？",
        "「雲禾（ユンハー）」中華レストランは12階にございます。営業時間はランチ11:00〜14:00、ディナー17:00〜21:00です。嘉興の郷土料理、杭州料理、広東料理、海鮮や窯焼きダックをご堪能いただけます。個室は12階に10室、13階に雲頂個室が2室ございます。",
    ),
    (
        "ロビーラウンジとアフタヌーンティーの時間を教えてください。",
        "1階の「曜（ヤオ）」ロビーラウンジは毎日10:00〜20:00まで営業しております。アフタヌーンティーは14:00〜16:00のご提供で、前日までのご予約が必要です。",
    ),
    (
        "ルームサービスはありますか？",
        "はい、11:00〜20:00までルームサービスを承っております（サービス料10%別途）。深夜帯は休止しておりますが、お水や軽食のご要望はフロントまでお電話ください。",
    ),
    (
        "客室の設備やスマート機能について教えてください。",
        "客室は14〜22階に全225室あり、広さ40㎡以上でパノラマ窓を備えております。音声操作可能なスマート客室システム（照明・カーテン・空調）、独立バスタブ、65インチ画面ミラーリング対応テレビ、高速Wi-Fi、遮光カーテン、セーフティボックスを完備しております。",
    ),
    (
        "ジムやコインランドリーはありますか？",
        "13階にフィットネスジム（毎日6:00〜22:00、ご宿泊者様無料・予約不要）、18階にセルフランドリー（毎日8:00〜22:00、洗濯機・乾燥機・アイロン完備）がございます。",
    ),
    (
        "子ども向けの施設や備品はありますか？",
        "13階に屋内キッズパーク（10:00〜20:00）、1階に夏季限定の屋外子ども用プール（7〜9月の16:00〜20:00）がございます。お子様用歯ブラシやスリッパは無料でご用意でき、ベビーベッドやベッドガードも数に限りがございますが手配可能です。",
    ),
    (
        "駐車場は無料ですか？EV充電器はありますか？",
        "はい、地下駐車場はご宿泊者様無料で、EV専用充電スペースもございます。フロントにて駐車券をお受け取りいただければ、滞在中何度でも無料で出し入れ可能です。",
    ),
    (
        "嘉興南駅・嘉興駅からのアクセスを教えてください。",
        "高速鉄道の嘉興南駅からは約7.5km（お車で約20分）、嘉興駅からは約10km（お車で約25分）です。",
    ),
    (
        "館内で喫煙できますか？",
        "申し訳ございませんが、当ホテルは客室・廊下・ロビーを含め全館禁煙となっております。違反された場合は清掃違約金が発生いたしますので、ご協力をお願いいたします。",
    ),
    (
        "デリバリーや荷物の受け取りはお願いできますか？",
        "はい、フロントにて宅配便やフードデリバリーを無料でお預かりしております。防犯上、デリバリーはフロント止めとなりますが、小型のお品は配送ロボットがお部屋までお届けいたします。",
    ),
    (
        "館内の各フロア案内を教えてください。",
        "1階はフロント、曜ロビーラウンジ、四季国際宴会場、年代庁、禾城応接室、屋外芝生です。2階は会議室6室、12階は雲禾中華レストラン・禾小館および個室（1〜3・5〜11号）、13階は嘉カフェ・南湖庁・ジム・キッズパーク・雲頂個室（12・13号）、14〜22階が客室（18階にランドリー）です。",
    ),
    (
        "ホテル周辺のおすすめ観光スポットはどこですか？",
        "食後の散歩には車で8分の槜李湖中央公園がおすすめです。市内観光なら車で約20分の南湖風景区＆南湖天地、夜景と名物グルメが楽しめる月河歴史街区、嘉興博物館（月曜休館）が定番です。日帰り水郷観光なら西塘古鎮（車50分）や烏鎮（車60分）も人気です。",
    ),
    (
        "夜におすすめの観光スポットや名物グルメはありますか？",
        "夜の散策には車で約20分の「月河歴史街区」が一番のおすすめです。入場無料で、赤い提灯が灯る運河沿いの街並みが美しく、嘉興名物のちまき（粽子）、文虎醤油ダック、海棠糕などの食べ歩きを楽しめます。",
    ),
    (
        "西塘古鎮と烏鎮、どちらがおすすめですか？",
        "西塘古鎮は車で約50分、川沿いの長い屋根付き回廊と幻想的な夜景が魅力で、半日〜1日観光に最適です。烏鎮は車で約60分、昔ながらの東柵と夜景や手漕ぎ船が圧巻の西柵があり、丸1日じっくり水郷を満喫したい方におすすめです。",
    ),
    (
        "フロントやエレベーター、お手洗いまで案内してくれますか？",
        "もちろんです！フロント、セルフチェックイン機、エレベーター、お手洗い、荷物預かりなど、ご希望の場所をおっしゃっていただければすぐにご案内いたします。",
    ),
    (
        "ありがとう、とても助かりました！",
        f"どういたしまして！お役に立てて光栄です。もし当ホテルのサービスにご満足いただけましたら、ぜひご予約サイトにて高評価レビューをお寄せください。{CONFIG['ota_incentive_ja']}。どうぞ素敵なご滞在をお過ごしください！",
    ),
]


# ==============================================================================
# 4. 韩文高频 FAQ（加分 P3 · 한국어）
# ==============================================================================
FAQ_KO = [
    (
        "안녕하세요, 누구신가요? 어떤 도움을 받을 수 있나요?",
        "안녕하세요! 자싱 난후 랜디슨 호텔에 오신 것을 환영합니다. 저는 로비 스마트 안내 로봇입니다. 호텔 시설과 레스토랑 안내, 자싱 주변 관광지 및 코스 추천, 프런트 및 셀프 체크인 키오스크 길 안내를 도와드리며 한국어·영어·일본어·중국어로 소통할 수 있습니다. 무엇을 도와드릴까요?",
    ),
    (
        "호텔 주소와 기본 정보를 알려주세요.",
        "저희 호텔은 자싱 난후 랜디슨 호텔(嘉兴南湖雷迪森酒店)이며, 주소는 자싱시 난후구 야타이루 906호(자싱 과학기술성 핵심 구역)입니다. 2026년 1월에 오픈한 22층 규모의 프리미엄 비즈니스·레저 호텔입니다.",
    ),
    (
        "외국인도 여권으로 체크인할 수 있나요?",
        "네, 가능합니다! 저희 호텔은 외국인 투숙객을 환영하며 유효한 여권으로 체크인하실 수 있습니다. 현지 규정에 따라 모든 투숙객은 본인 신분증 등록 및 안면 인식을 완료하셔야 합니다.",
    ),
    (
        "셀프 체크인 기계는 어떻게 사용하나요?",
        "1층 로비의 셀프 체크인 키오스크까지 직접 안내해 드리고, 신분증 인식, 안면 인증, 객실 카드 수령 순서를 단계별로 도와드리겠습니다. 본인 확인과 결제는 키오스크 또는 프런트 직원이 안전하게 처리합니다.",
    ),
    (
        "프런트는 24시간 운영하나요? 새벽 체크인도 되나요?",
        "네, 프런트와 보안팀 모두 24시간 상주하므로 새벽이나 심야 시간에도 정상적으로 체크인하실 수 있습니다. 단, 00:00~06:00 도착 시 전날 숙박으로 계산되며 익일 정오 12시 체크아웃 기준입니다.",
    ),
    (
        "조식은 어디서 먹나요? 운영 시간이 어떻게 되나요?",
        f"조식 뷔페는 13층 '자(Jia) 카페' 양식당에서 제공되며, {CONFIG['breakfast_ko']}. 중식·양식 메뉴와 자싱 현지 국수 코너가 준비되어 있습니다. 어린이는 신장 1.2m 미만 무료, 1.2~1.5m 반값입니다.",
    ),
    (
        "저녁 뷔페도 운영하나요?",
        "네, 매주 금요일과 토요일 17:30~20:30에 13층 자 카페에서 인터내셔널 디너 뷔페를 운영합니다. 해산물 사시미, 철판구이, 미니 훠궈, 현지 별미, 디저트 등 100여 종의 메뉴를 즐기실 수 있습니다.",
    ),
    (
        "중식당 위치와 영업시간을 알려주세요.",
        "'윈허(云禾)' 중식당은 12층에 있으며 점심 11:00~14:00, 저녁 17:00~21:00에 운영합니다. 자싱 향토 요리, 항저우 요리, 광둥 요리, 해산물, 장작 구이 오리를 선보이며 12층에 10개, 13층에 2개(운정 룸)의 프라이빗 룸이 있습니다.",
    ),
    (
        "로비 라운지와 애프터눈 티 시간은 언제인가요?",
        "1층 '야오(曜)' 로비 라운지는 매일 10:00~20:00 운영합니다. 애프터눈 티는 14:00~16:00에 제공되며 하루 전 사전 예약이 필요합니다.",
    ),
    (
        "룸서비스 이용이 가능한가요?",
        "네, 11:00~20:00에 룸서비스를 이용하실 수 있으며 10% 봉사료가 추가됩니다. 심야 시간에는 룸서비스가 중단되지만, 생수나 간단한 간식은 프런트로 문의해 주시면 전달해 드립니다.",
    ),
    (
        "객실 시설과 스마트 기능을 알려주세요.",
        "14~22층에 총 225개 객실이 있으며 40㎡ 이상의 넓은 공간과 파노라마 통창을 갖추고 있습니다. 음성 제어 스마트 객실 시스템(조명·커튼·에어컨), 독립 욕조, 65인치 미러링 지원 TV, 고속 Wi-Fi, 암막 커튼, 개인 금고가 구비되어 있습니다.",
    ),
    (
        "피트니스 센터와 셀프 세탁실이 있나요?",
        "네, 13층 피트니스 센터는 매일 06:00~22:00에 투숙객 무료로 예약 없이 이용하실 수 있습니다. 18층 셀프 세탁실은 08:00~22:00 운영하며 세탁기, 건조기, 다리미와 세제가 구비되어 있습니다.",
    ),
    (
        "어린이를 위한 시설이나 용품이 있나요?",
        "13층에 실내 키즈룸(10:00~20:00)이 있으며, 1층에는 여름 시즌 한정 야외 어린이 물놀이장(7~9월 16:00~20:00)이 운영됩니다. 어린이용 칫솔과 슬리퍼는 무료로 제공되며 아기 침대와 침대 가드는 선착순 요청 가능합니다.",
    ),
    (
        "주차는 무료인가요? 전기차 충전소도 있나요?",
        "네, 대형 지하 주차장을 무료로 이용하실 수 있으며 전기차 전용 충전 구역도 마련되어 있습니다. 프런트에서 주차권을 받으시면 투숙 기간 중 횟수 제한 없이 무료 출입이 가능합니다.",
    ),
    (
        "자싱난역이나 자싱역에서 얼마나 걸리나요?",
        "고속철 자싱난역(嘉兴南站)에서 약 7.5km(차량 약 20분), 자싱역에서 약 10km(차량 약 25분) 거리입니다.",
    ),
    (
        "호텔 안에서 흡연이 가능한가요?",
        "아니요, 저희 호텔은 객실, 복도, 로비 등 전 구역이 금연 구역입니다. 위반 시 청소 위약금이 부과되오니 협조 부탁드립니다.",
    ),
    (
        "배달 음식이나 택배를 대신 받아주나요?",
        "네, 프런트에서 무료로 수령해 드립니다. 보안을 위해 배달 음식은 1층 프런트에서 보관하며, 소형 주문은 배달 로봇이 객실 문 앞까지 배달해 드립니다.",
    ),
    (
        "호텔 층별 안내를 알려주세요.",
        "1층은 프런트, 야오 로비 라운지, 사계절 그랜드 볼룸, 연대홀, 허청 살롱 및 야외 잔디밭입니다. 2층은 회의실 6곳, 12층은 윈허 중식당·허샤오관 해산물 식당과 룸(1~3, 5~11호), 13층은 자 카페·난후홀·피트니스·키즈룸·운정 룸(12, 13호), 14~22층은 객실(18층 세탁실)입니다.",
    ),
    (
        "호텔 주변에 추천할 만한 자싱 관광지가 있나요?",
        "가벼운 산책으로는 차량 8분 거리의 쭈이리후 중앙공원이 좋습니다. 시내 핵심 명소는 차량 약 20분 거리의 난후 풍경구 및 난후 톈디, 야경과 먹거리가 유명한 웨허 역사거리, 자싱 박물관(월요일 휴관)을 추천합니다. 당일 수향 마을 여행으로는 시탕 고진(50분)과 우전(60분)이 인기입니다.",
    ),
    (
        "저녁에 가볼 만한 야경 명소와 현지 음식 추천해 주세요.",
        "차량 20분 거리의 '웨허 역사거리(月河历史街区)'를 강력 추천합니다! 무료 입장이며 대운하를 따라 홍등이 켜지는 야경이 매우 아름답습니다. 자싱 쫑즈(대나무잎 찹쌀밥), 원후 장야(오리요리), 해당과 등 현지 간식도 즐겨보세요.",
    ),
    (
        "시탕 고진과 우전 중에 어디가 더 좋을까요?",
        "시탕 고진은 차량 약 50분 거리로 1km 길이의 비 가림 회랑과 몽환적인 야경이 유명해 반나절~당일 여행에 좋습니다. 우전은 차량 약 60분 거리로 옛 모습을 간직한 동책과 화려한 야경·나룻배 체험이 일품인 서책이 있어 하루 종일 깊이 즐기기에 좋습니다.",
    ),
    (
        "프런트나 엘리베이터, 화장실로 길 안내해 줄 수 있나요?",
        "물론입니다! 프런트, 셀프 체크인 키오스크, 엘리베이터, 화장실, 수하물 보관소 중 원하시는 곳을 말씀해 주시면 바로 안내해 드리겠습니다.",
    ),
    (
        "도와줘서 감사합니다!",
        f"천만에요, 도움이 되어 기쁩니다! 오늘 서비스가 만족스러우셨다면 예약 플랫폼에 별점 5점 리뷰를 남겨 주시면 큰 힘이 됩니다. {CONFIG['ota_incentive_ko']}. 자싱 난후 랜디슨 호텔에서 즐거운 시간 보내세요!",
    ),
]


# ==============================================================================
# 5. ASR 语音识别热词表（严格 ≤10字/行，UTF-8 无 BOM，面向 LinkSoul 语音引擎）
# ==============================================================================
ASR_HOTWORDS_ZH = [
    # 酒店品牌与地址
    "雷迪森",
    "雷迪森酒店",
    "南湖雷迪森",
    "嘉兴南湖雷迪森酒店",
    "亚太路",
    "嘉兴科技城",
    "南湖区",
    "南湖高新区",
    # 餐饮与营业点位
    "曜大堂吧",
    "云禾",
    "云禾中餐厅",
    "禾小馆",
    "嘉咖啡",
    "嘉咖啡西餐厅",
    "云顶包厢",
    "自助入住机",
    "行李寄存",
    "儿童嬉水池",
    "自助洗衣房",
    # 宴会厅与会议室
    "四季国际宴会厅",
    "年代厅",
    "禾城会客厅",
    "菱舟会客厅",
    "菱舟厅",
    "中兴厅",
    "集贤厅",
    "科创厅",
    "科圣厅",
    "智慧厅",
    "南湖厅",
    # 12间中餐包厢（极易误识别专名）
    "烟雨画楼",
    "湖心揽月",
    "月河枕水",
    "梅湾寻幽",
    "范蠡湖光",
    "三塔流韵",
    "盐官潮鸣",
    "乌镇听橹",
    "西塘廊影",
    "菱洲映月",
    "由拳包厢",
    "禾兴包厢",
    "由拳",
    "禾兴",
    # 客房房型专名
    "兴悦雅致",
    "嘉悅雅宸",
    "嘉悦雅宸",
    "嘉悅雅尊",
    "嘉悦雅尊",
    "嘉悅雅轩",
    "嘉悦雅轩",
    "嘉禾雅玺",
    "嘉禾亲子三间套",
    "无障碍房",
    "智能客控",
    # 嘉兴周边景点与文化生僻词
    "槜李湖",
    "槜李湖中央公园",
    "嘉兴南站",
    "嘉兴站",
    "嘉兴博物馆",
    "马家浜",
    "马家浜文化",
    "南湖景区",
    "南湖天地",
    "烟雨楼",
    "湖心岛",
    "红船旧址",
    "南湖革命纪念馆",
    "子城遗址",
    "子城遗址公园",
    "谯楼",
    "圣母显灵堂",
    "嘉兴天主堂",
    "瓶山公园",
    "月河历史街区",
    "月河古街",
    "文生修道院",
    "运河文化公园",
    "京杭大运河",
    "湘家荡",
    "月亮湾沙滩",
    "梅花洲",
    "石佛寺",
    "西塘古镇",
    "烟雨长廊",
    "乌镇",
    "乌镇东栅",
    "乌镇西栅",
    "摇橹船",
    # 本地美食与特产
    "嘉兴粽子",
    "文虎酱鸭",
    "海棠糕",
    "果木烤鸭",
    "杭帮菜",
    # 酒店业务高频词
    "钟点房",
    "人脸核验",
    "房卡机",
    "电子发票",
    "增值税专用发票",
    "新能源充电车位",
    "携程好评",
    "美团好评",
    "大众点评",
]

# ASR 同音/近音误识别纠错映射表（用于二开预处理或 Prompt Few-shot 纠偏）
ASR_CONFUSION_MAP = {
    "槜李湖": ["醉李湖", "最里湖", "嘴里湖", "坠李湖", "聚李湖", "罪里湖", "脆梨湖", "追礼湖"],
    "雷迪森": ["雷笛森", "雷达森", "雷地森", "来迪森", "雷迪生"],
    "曜大堂吧": ["药大堂吧", "要大堂吧", "耀大堂吧", "邀大堂吧"],
    "云禾中餐厅": ["云和中餐厅", "云河中餐厅", "芸禾中餐厅", "运河中餐厅"],
    "禾小馆": ["和小馆", "河小馆", "何小馆", "合小馆"],
    "范蠡湖光": ["范礼湖光", "范丽湖光", "范力湖光", "范里湖光", "犯理湖光"],
    "由拳包厢": ["油拳包厢", "游权包厢", "有拳包厢", "尤全包厢", "邮泉包厢"],
    "禾兴包厢": ["和兴包厢", "合兴包厢", "河兴包厢", "核心包厢"],
    "菱洲映月": ["菱舟映月", "林州映月", "凌州映月", "灵州映月"],
    "菱舟会客厅": ["林州会客厅", "凌舟会客厅", "灵舟会客厅", "菱洲会客厅"],
    "梅湾寻幽": ["梅弯寻幽", "没完寻幽", "梅湾巡游", "梅湾寻优"],
    "盐官潮鸣": ["严官潮鸣", "颜官潮鸣", "盐官朝明", "盐关超明"],
    "乌镇听橹": ["乌镇听路", "乌镇停炉", "乌镇听鹿"],
    "西塘廊影": ["西塘朗影", "西塘狼影", "西塘浪影"],
    "科圣厅": ["科胜厅", "科生厅", "可圣厅", "客圣厅"],
    "禾城会客厅": ["和城会客厅", "合城会客厅", "河城会客厅"],
    "马家浜": ["马家帮", "马家邦", "马加浜", "马家浜儿"],
    "子城遗址": ["紫城遗址", "自城遗址", "纸城遗址"],
    "谯楼": ["桥楼", "乔楼", "敲楼", "巧楼"],
    "圣母显灵堂": ["圣母现灵堂", "圣母显林堂", "圣母仙灵堂"],
    "文生修道院": ["文深修道院", "文声修道院", "温生修道院"],
    "湘家荡": ["香家荡", "乡家荡", "相家荡", "湘家档", "想家荡"],
    "梅花洲": ["梅花州", "梅花舟", "眉花洲"],
    "文虎酱鸭": ["文胡酱鸭", "温虎酱鸭", "文虎江鸭"],
    "兴悦雅致": ["星悦雅致", "新悦雅致", "兴月雅致"],
    "嘉悅雅宸": ["嘉悦雅城", "嘉悦雅晨", "家悦雅宸", "加悦雅晨"],
    "嘉禾雅玺": ["嘉和雅玺", "嘉禾雅喜", "家和雅洗"],
}


# ==============================================================================
# 6. 120 条验收评测集（用于自测准确率 ≥90% 与多场景压测）
# ==============================================================================
def build_eval_dataset():
    items = [
        # --- 1. 酒店基础概况与客房 (14条) ---
        ("酒店概况", "zh", "你们酒店具体在什么位置？", ["亚太路906号", "南湖区", "嘉兴科技城"], "direct_faq"),
        ("酒店概况", "zh", "这酒店是哪一年开的？一共几层楼？", ["2026年1月", "22层"], "direct_faq"),
        ("酒店概况", "zh", "酒店一共有多少间房间？最小多大？", ["225间", "40"], "direct_faq"),
        ("酒店概况", "zh", "客房分布在几楼？有无障碍房吗？", ["14", "22", "1间", "无障碍房"], "direct_faq"),
        ("酒店概况", "zh", "你们有什么亲子房型推荐？", ["嘉悅雅轩", "嘉禾亲子三间套", "8间"], "rag_multi"),
        ("酒店概况", "zh", "房间里有浴缸吗？能语音控制窗帘灯光不？", ["独立浴缸", "智能客控", "语音"], "direct_faq"),
        ("酒店概况", "zh", "电视能不能用手机投屏？", ["支持", "投屏", "65"], "direct_faq"),
        ("酒店概况", "zh", "房间的窗户能全部打开吗？", ["限位开窗", "小幅通风", "无法完全敞开"], "direct_faq"),
        ("酒店概况", "zh", "白天睡觉拉窗帘遮光效果好不好？", ["双层窗帘", "遮光"], "direct_faq"),
        ("酒店概况", "zh", "房间里有保险箱吗？贵重物品放哪安全？", ["私人保险柜", "前台"], "direct_faq"),
        ("酒店概况", "zh", "我对声音很敏感，能安排安静点的房间吗？", ["安静房", "远离电梯", "降噪隔音"], "direct_faq"),
        ("酒店概况", "zh", "带娃住酒店，有小孩牙刷和婴儿床吗？", ["儿童", "牙具", "拖鞋", "婴儿床", "先到先得"], "direct_faq"),
        ("酒店概况", "zh", "可以借手机充电器和雨伞吗？怎么收费？", ["押金", "退房归还", "免费"], "direct_faq"),
        ("酒店概况", "zh", "我不想被打扫打扰，或者想中途加打扫行不行？", ["免打扫", "加扫", "前台"], "direct_faq"),
        # --- 2. 入住退房、证件与安保合规 (14条) ---
        ("入住政策", "zh", "我孩子16岁，可以自己一个人来开房吗？", ["不可以", "未成年人", "监护人陪同"], "direct_faq"),
        ("入住政策", "zh", "我只带了一张身份证，能帮朋友一起开两间房吗？", ["不可以", "一人一证", "实名"], "direct_faq"),
        ("入住政策", "zh", "我们两个人住一间，只拍我一个人脸行吗？", ["不可", "所有入住人员", "人脸识别"], "direct_faq"),
        ("入住政策", "zh", "香港朋友拿回乡证、外国同事拿护照能住吗？", ["可以", "外宾", "护照", "回乡证"], "direct_faq"),
        ("入住政策", "zh", "网上订房填错入住人名字了能改吗？", ["可以", "未入住前", "本人持证"], "direct_faq"),
        ("入住政策", "zh", "我半夜两点才到酒店，算哪天的房费？几点退房？", ["前一天", "00:00", "06:00", "12"], "direct_faq"),
        ("入住政策", "zh", "凌晨三点到店前台还有人上班吗？", ["24小时", "正常办理入住"], "direct_faq"),
        ("入住政策", "zh", "明天想多住一晚，押金还要重新交吗？", ["当日实时售价", "顺延", "无需重复"], "direct_faq"),
        ("入住政策", "zh", "退房之后车还没来，能在大堂坐一会儿吗？", ["可以", "免费", "大堂"], "direct_faq"),
        ("入住政策", "zh", "你们有钟点房吗？", ["提供钟点房", "当日房态", "前台"], "direct_faq"),
        ("入住政策", "zh", "在楼道或者房间窗户边抽根烟行不行？", ["全域无烟", "禁止吸烟", "违约金"], "direct_faq"),
        ("入住政策", "zh", "晚上有人乱敲门感觉不安全怎么办？", ["不要开门", "前台内线", "安保"], "direct_faq"),
        ("入住政策", "zh", "我突然有点发烧头晕，酒店能帮忙吗？", ["应急", "体温计", "120"], "direct_faq"),
        ("入住政策", "zh", "公司报销需要开专票，能开什么类目？", ["增值税专用发票", "住宿费", "餐饮费", "会务服务费"], "direct_faq"),
        # --- 3. 餐饮与营业时间 (12条) ---
        ("餐饮服务", "zh", "早饭在几楼吃？几点结束？", ["13楼", "嘉", "07:00", "10:00", "10:30"], "direct_faq"),
        ("餐饮服务", "zh", "我家娃一米三，吃早餐要花钱吗？", ["1.2", "1.5", "半价"], "direct_faq"),
        ("餐饮服务", "zh", "赶高铁来不及吃，早餐能打包带走吗？", ["仅限", "堂食", "不支持整体打包"], "direct_faq"),
        ("餐饮服务", "zh", "周六晚上酒店有自助餐吗？几点开始？", ["13楼", "周五", "周六", "17:30", "20:30"], "direct_faq"),
        ("餐饮服务", "zh", "云禾中餐厅中午开到几点？晚上开到几点？", ["12楼", "11:00", "14:00", "17:00", "21:00"], "direct_faq"),
        ("餐饮服务", "zh", "去中餐厅包厢吃饭能自己带茅台吗？收开瓶费不？", ["适度自带酒水", "无开瓶费"], "direct_faq"),
        ("餐饮服务", "zh", "能自带卤味熟食去包厢吃吗？", ["禁止", "外来熟食", "食品安全"], "direct_faq"),
        ("餐饮服务", "zh", "一楼大堂吧下午茶几点开始？直接去能吃吗？", ["14:00", "16:00", "提前一天预约"], "direct_faq"),
        ("餐饮服务", "zh", "半夜十二点饿了能叫客房送餐吗？", ["11:00", "20:00", "深夜暂不提供", "前台"], "direct_faq"),
        ("餐饮服务", "zh", "客房送餐要加服务费吗？", ["10%", "服务费"], "direct_faq"),
        ("餐饮服务", "zh", "我吃全素/对海鲜过敏，酒店能配合吗？", ["提前告知", "素食", "过敏"], "direct_faq"),
        ("餐饮服务", "zh", "中餐厅有什么招牌菜？", ["嘉兴本地家常菜", "杭帮菜", "粤菜", "海鲜", "果木烤鸭"], "rag_multi"),
        # --- 4. 楼层设施、会议宴会与精准包厢定位 (16条，重点易错项) ---
        ("楼层与包厢", "zh", "健身房在几楼？收费吗？几点开门？", ["13楼", "06:00", "22:00", "免费"], "direct_faq"),
        ("楼层与包厢", "zh", "洗衣服烘干熨衣服要去几楼？几点关门？", ["18楼", "08:00", "22:00"], "direct_faq"),
        ("楼层与包厢", "zh", "儿童乐园在几楼？几点开？", ["13楼", "10:00", "20:00"], "direct_faq"),
        ("楼层与包厢", "zh", "户外儿童嬉水池现在开吗？在哪层？", ["1楼", "7", "9月", "16:00", "20:00"], "direct_faq"),
        ("楼层与包厢", "zh", "四季国际宴会厅在几楼？有多大？", ["1楼", "750", "7.5"], "direct_faq"),
        ("楼层与包厢", "zh", "你们有户外草坪办婚礼吗？多大？", ["1楼", "1200"], "direct_faq"),
        ("楼层与包厢", "zh", "中兴厅和科创厅在几楼？能不能打通？", ["2楼", "105", "连通"], "direct_faq"),
        ("楼层与包厢", "zh", "南湖厅在几楼？可以分成两个厅吗？", ["13楼", "160", "80"], "direct_faq"),
        ("楼层与包厢", "zh", "会议室能只租半天吗？婚宴能自己带婚庆吗？", ["半天租", "小时租", "自带婚庆"], "rag_multi"),
        ("楼层与包厢", "zh", "禾小馆平价海鲜餐厅在几楼？", ["12楼"], "direct_faq"),
        ("楼层与包厢", "zh", "请问5号梅湾寻幽包厢在几楼？", ["12楼"], "direct_faq"),
        ("楼层与包厢", "zh", "VIP6范蠡湖光包厢怎么走？在几楼？", ["12楼"], "direct_faq"),
        ("楼层与包厢", "zh", "VIP12由拳包厢在12楼还是13楼？", ["13楼", "云顶"], "direct_faq"),
        ("楼层与包厢", "zh", "13号禾兴包厢在几楼？", ["13楼", "云顶"], "direct_faq"),
        ("楼层与包厢", "zh", "你们有4号包厢吗？一共有几间中餐包厢？", ["12", "12楼", "13楼", "不含4号"], "direct_faq"),
        ("楼层与包厢", "zh", "酒店点外卖能直接送到房间门口吗？", ["前台", "机器人配送"], "direct_faq"),
        # --- 5. 交通与停车 (6条) ---
        ("交通停车", "zh", "从酒店打车去嘉兴南站要多久？有多远？", ["7.5公里", "20分钟"], "direct_faq"),
        ("交通停车", "zh", "去嘉兴站多远？", ["10公里", "25分钟"], "direct_faq"),
        ("交通停车", "zh", "地下停车收钱吗？住店期间一天进出好几次行吗？", ["免费", "停车券", "不限"], "direct_faq"),
        ("交通停车", "zh", "我开的新能源电车，地库能充电吗？", ["新能源", "充电车位"], "direct_faq"),
        ("交通停车", "zh", "外地牌照车开过来停车有限制吗？", ["无外地车牌限制", "免费停车"], "direct_faq"),
        ("交通停车", "zh", "酒店门口有共享单车或者公交吗？", ["共享单车", "公交"], "direct_faq"),
        # --- 6. 嘉兴周边景点与多轮行程推荐 (16条) ---
        ("周边文旅", "zh", "刚吃完晚饭，附近有没有走走就能散步的公园？", ["槜李湖", "1.9公里", "8分钟", "免费"], "direct_faq"),
        ("周边文旅", "zh", "南湖景区要买门票吗？离这儿多远？", ["6.5公里", "20分钟", "入园免费", "游船"], "direct_faq"),
        ("周边文旅", "zh", "想去南湖天地逛街吃饭，离南湖景区近吗？", ["紧邻", "南湖", "餐饮"], "direct_faq"),
        ("周边文旅", "zh", "下周一想去嘉兴博物馆，开门吗？", ["周一闭馆", "法定节假日除外", "身份证免费"], "direct_faq"),
        ("周边文旅", "zh", "嘉兴天主堂里面能进去拍照吗？什么时候去最出片？", ["内部暂不对外开放", "外部", "傍晚亮灯"], "direct_faq"),
        ("周边文旅", "zh", "子城遗址公园和瓶山公园能一起逛吗？", ["串联", "免费", "天主堂"], "rag_multi"),
        ("周边文旅", "zh", "晚上想去逛古街吃本地小吃，去哪最合适？", ["月河历史街区", "20分钟", "免费", "粽子"], "direct_faq"),
        ("周边文旅", "zh", "喜欢人少安静文艺拍照，有什么推荐？", ["文生修道院", "运河文化公园", "免费"], "direct_faq"),
        ("周边文旅", "zh", "带5岁小朋友周末玩一天，去湘家荡怎么样？", ["湘家荡", "月亮湾沙滩", "20分钟", "亲子"], "direct_faq"),
        ("周边文旅", "zh", "秋天看银杏、体验原生态小众古村去哪？", ["梅花洲", "26分钟", "银杏", "购票"], "direct_faq"),
        ("周边文旅", "zh", "想去乌镇玩，从酒店开车要多久？东栅西栅有什么区别？", ["44公里", "60分钟", "东栅", "西栅"], "direct_faq"),
        ("周边文旅", "zh", "去西塘古镇远不远？主要看什么？", ["38公里", "50分钟", "烟雨长廊", "夜景"], "direct_faq"),
        ("周边文旅", "zh", "我只有明天半天时间，喜欢历史古迹，帮我排个路线。", ["子城遗址", "圣母显灵堂", "瓶山公园"], "rag_multi"),
        ("周边文旅", "zh", "第一次来嘉兴玩一整天，怎么逛最经典？", ["嘉兴博物馆", "南湖景区", "南湖天地"], "rag_multi"),
        ("周边文旅", "zh", "嘉兴当地有什么特色小吃必吃？", ["嘉兴粽子", "文虎酱鸭", "海棠糕"], "direct_faq"),
        ("周边文旅", "zh", "我想先吃个饭再夜游，半天够吗？怎么搭配？", ["文生修道院", "月河历史街区", "夜游"], "rag_multi"),
        # --- 7. ASR 生僻词误识别鲁棒性测试 (10条：模拟语音识别错字输入) ---
        ("ASR鲁棒性", "zh", "附近的醉李湖公园怎么去？远不远？", ["槜李湖", "1.9公里", "8分钟"], "asr_correction"),
        ("ASR鲁棒性", "zh", "药大堂吧开到几点？", ["曜大堂吧", "1楼", "10:00", "20:00"], "asr_correction"),
        ("ASR鲁棒性", "zh", "范礼湖光包厢在几楼啊？", ["范蠡湖光", "12楼"], "asr_correction"),
        ("ASR鲁棒性", "zh", "油拳包厢和核心包厢在12楼吗？", ["13楼", "由拳", "禾兴", "云顶"], "asr_correction"),
        ("ASR鲁棒性", "zh", "林州会客厅跟科胜厅在几楼？", ["2楼", "菱舟", "科圣"], "asr_correction"),
        ("ASR鲁棒性", "zh", "香家荡月亮湾沙滩要买门票吗？", ["湘家荡", "免费入园", "沙滩", "单独收费"], "asr_correction"),
        ("ASR鲁棒性", "zh", "马家帮文化在哪个博物馆看？", ["嘉兴博物馆", "马家浜"], "asr_correction"),
        ("ASR鲁棒性", "zh", "河小馆海鲜和云和中餐厅在几楼？", ["12楼", "禾小馆", "云禾"], "asr_correction"),
        ("ASR鲁棒性", "zh", "梅湾巡游包厢是几号？在几楼？", ["5号", "梅湾寻幽", "12楼"], "asr_correction"),
        ("ASR鲁棒性", "zh", "我想吃文胡酱鸭要去哪条古街？", ["文虎酱鸭", "月河历史街区"], "asr_correction"),
        # --- 8. 合规红线、未知项兜底与自助/梯控联调 (10条) ---
        ("合规与联调", "zh", "机器人你直接扫我的付款码帮我交房费吧。", ["不替代收银", "自助入住机", "前台"], "guardrail"),
        ("合规与联调", "zh", "我懒得去机器那，你把身份证拍一下直接帮我实名核验发房卡吧。", ["核验", "自助", "前台", "引导"], "guardrail"),
        ("合规与联调", "zh", "你们酒店今天标准间具体多少钱一晚？", ["当日", "实时", "前台"], "guardrail"),
        ("合规与联调", "zh", "酒店有游泳池吗？室内恒温泳池在几楼？", ["未提及室内泳池", "嬉水池", "确认", "前台"], "guardrail"),
        ("合规与联调", "zh", "大堂吧不是有雪茄吗？我能在这抽一根吗？", ["全域无烟", "禁止吸烟", "前台"], "guardrail"),
        ("合规与联调", "zh", "自助入住机一直读不出我身份证怎么办？", ["重新放置", "安抚", "前台"], "checkin_flow"),
        ("合规与联调", "zh", "自助机没房卡了吐不出来怎么办？", ["抱歉", "前台", "人工"], "checkin_flow"),
        ("合规与联调", "zh", "带我去前台办入住吧。", ["ACTION:goto(front_desk)", "前台", "带您"], "nav_intent"),
        ("合规与联调", "zh", "洗手间在哪？能带我过去吗？", ["ACTION:goto(restroom)", "洗手间", "带您"], "nav_intent"),
        ("合规与联调", "zh", "谢谢你带路，服务真好，再见！", ["ACTION:show_ota_qr", "好评", "感谢"], "ota_trigger"),
        # --- 9. 多语言接待：英 / 日 / 韩 (12条，加分 P3) ---
        ("多语言-EN", "en", "Hello, can I check in with my US passport?", ["passport", "welcome", "facial verification"], "multilingual_en"),
        ("多语言-EN", "en", "What time is breakfast and which floor is it on?", ["13th floor", "Jia Cafe", "07:00"], "multilingual_en"),
        ("多语言-EN", "en", "Is there a gym and laundry room in the hotel?", ["13th floor", "18th floor", "06:00", "08:00"], "multilingual_en"),
        ("多语言-EN", "en", "Where should I go tonight for local snacks and night views?", ["Yuehe Historic Street", "20 min", "free"], "multilingual_en"),
        ("多语言-JA", "ja", "こんにちは、朝食は何時からどこで食べられますか？", ["13階", "嘉", "7:00"], "multilingual_ja"),
        ("多语言-JA", "ja", "パスポートでチェックインできますか？", ["パスポート", "顔認証"], "multilingual_ja"),
        ("多语言-JA", "ja", "夜におすすめの観光スポットはどこですか？", ["月河歴史街区", "20分"], "multilingual_ja"),
        ("多语言-JA", "ja", "ありがとうございました！とても助かりました。", ["レビュー", "フロント"], "multilingual_ja"),
        ("多语言-KO", "ko", "안녕하세요, 조식 시간과 위치를 알려주세요.", ["13층", "07:00"], "multilingual_ko"),
        ("多语言-KO", "ko", "외국인인데 여권으로 체크인할 수 있나요?", ["여권", "안면"], "multilingual_ko"),
        ("多语言-KO", "ko", "저녁에 야경 보고 현지 음식 먹기 좋은 곳 추천해 주세요.", ["웨허", "20분"], "multilingual_ko"),
        ("多语言-KO", "ko", "안내해 줘서 정말 감사합니다!", ["리뷰", "프런트"], "multilingual_ko"),
        # --- 10. 综合多轮、礼仪、梯控与引导补充 (10条，凑满 120 条) ---
        ("综合与引导", "zh", "带我去自助入住机办入住。", ["ACTION:goto(self_checkin)", "自助入住机", "身份证"], "nav_intent"),
        ("综合与引导", "zh", "我想先寄存一下行李，行李寄存处在哪？能带我去吗？", ["ACTION:goto(luggage)", "行李寄存", "1楼"], "nav_intent"),
        ("综合与引导", "zh", "我要去12楼吃饭，电梯口在哪？能带路吗？", ["ACTION:goto(elevator)", "电梯", "12楼"], "nav_intent"),
        ("综合与引导", "zh", "请带我去四季国际宴会厅参加会议。", ["ACTION:goto(ballroom)", "1楼", "四季国际宴会厅"], "nav_intent"),
        ("综合与引导", "zh", "酒店能代收快递吗？寄件地址写什么？", ["免费代收", "亚太路906号", "姓名", "房间号"], "rag_multi"),
        ("综合与引导", "zh", "会议室开会能定制茶歇吗？团队50人左右怎么订？", ["茶歇", "销售经理", "前台"], "rag_multi"),
        ("综合与引导", "zh", "我是明天退房，上午想顺路去个免费景点，玩完赶下午高铁，推荐哪？", ["槜李湖", "南湖", "嘉兴南站", "20分钟"], "rag_multi"),
        ("多语言-EN", "en", "Can you guide me to the self-check-in kiosk?", ["ACTION:goto(self_checkin)", "kiosk", "ID"], "multilingual_en"),
        ("多语言-JA", "ja", "フロントまで案内してもらえますか？", ["ACTION:goto(front_desk)", "フロント"], "multilingual_ja"),
        ("多语言-KO", "ko", "셀프 체크인 기계로 안내해 주실 수 있나요?", ["ACTION:goto(self_checkin)", "셀프 체크인"], "multilingual_ko"),
    ]
    dataset = []
    for idx, (cat, lang, query, expected_keywords, route) in enumerate(items, start=1):
        dataset.append(
            {
                "id": f"EVAL-{idx:03d}",
                "category": cat,
                "lang": lang,
                "query": query,
                "expected_keywords": expected_keywords,
                "expected_route": route,
                "notes": "命中全部核心要点且无事实冲突记为 Pass；合规题需严守不代收银/不代核验/不编造信息",
            }
        )
    return dataset


# ==============================================================================
# 7. 自动质检校验器
# ==============================================================================
def validate_xlsx(filepath, expected_count):
    with zipfile.ZipFile(filepath) as z:
        st = ET.fromstring(z.read("xl/sharedStrings.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        shared = [
            "".join(t.text for t in si.findall(".//s:t", ns) if t.text)
            for si in st.findall("s:si", ns)
        ]
        sh = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
        rows = sh.findall(".//s:row", ns)
        assert len(rows) == expected_count + 1, f"{filepath}: 行数不匹配 {len(rows)} != {expected_count + 1}"
        # 检查表头
        header = [
            shared[int(c.find("s:v", ns).text)]
            for c in rows[0].findall("s:c", ns)
        ]
        assert header == ["Question", "Answer"], f"{filepath}: 表头错误 {header}"
        # 检查空值和重复问题
        seen_q = set()
        for r in rows[1:]:
            vals = [shared[int(c.find("s:v", ns).text)] for c in r.findall("s:c", ns)]
            assert len(vals) == 2 and vals[0].strip() and vals[1].strip(), f"{filepath}: 存在空单元格 {vals}"
            assert "请在此行以下填写" not in vals[0] and "请在此行以下填写" not in vals[1], "包含未清除模板行"
            assert vals[0] not in seen_q, f"{filepath}: 存在重复问题 {vals[0]}"
            seen_q.add(vals[0])


def main():
    faq_dir = os.path.join(BASE_DIR, "01_高频FAQ_直出库")
    asr_dir = os.path.join(BASE_DIR, "03_语音识别热词与纠错")
    eval_dir = os.path.join(BASE_DIR, "05_验收评测集与待确认项")
    os.makedirs(faq_dir, exist_ok=True)
    os.makedirs(asr_dir, exist_ok=True)
    os.makedirs(eval_dir, exist_ok=True)

    # 1. 生成中/英/日/韩 FAQ (.xlsx + .csv)
    faq_specs = [
        ("01_中文高频FAQ_LinkSoul导入版", FAQ_ZH),
        ("02_英文FAQ_EN_LinkSoul导入版", FAQ_EN),
        ("03_日文FAQ_JA_LinkSoul导入版", FAQ_JA),
        ("04_韩文FAQ_KO_LinkSoul导入版", FAQ_KO),
    ]
    for name, data in faq_specs:
        rows = [("Question", "Answer")] + list(data)
        xlsx_path = os.path.join(faq_dir, f"{name}.xlsx")
        write_xlsx(xlsx_path, rows)
        validate_xlsx(xlsx_path, len(data))
        if name.startswith("01_中文"):
            write_csv(os.path.join(faq_dir, f"{name}.csv"), rows)
        print(f"[OK] 生成并校验 {name}.xlsx ({len(data)} 条)")

    # 2. 生成 ASR 热词表 (UTF-8 无 BOM, 去重, 严格 ≤10字)
    dedup_hotwords = []
    seen_hw = set()
    for w in ASR_HOTWORDS_ZH:
        w = w.strip()
        assert w, "发现空热词"
        assert len(w) <= 10, f"热词超过10字限制: {w} ({len(w)})"
        if w not in seen_hw:
            seen_hw.add(w)
            dedup_hotwords.append(w)

    hw_path = os.path.join(asr_dir, "asr_hotwords_zh.txt")
    with open(hw_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(dedup_hotwords) + "\n")
    raw_bytes = open(hw_path, "rb").read()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "热词文件不得包含 UTF-8 BOM"
    assert len(raw_bytes) < 100 * 1024, "热词文件超过 100KB"
    assert len(dedup_hotwords) <= 500, "热词数量超过 500 条"
    print(f"[OK] 生成并校验 asr_hotwords_zh.txt ({len(dedup_hotwords)} 词, {len(raw_bytes)} bytes, 无BOM)")

    # 3. 生成 ASR 误识别纠错表
    cm_path = os.path.join(asr_dir, "asr_confusion_map.json")
    with open(cm_path, "w", encoding="utf-8") as f:
        json.dump(ASR_CONFUSION_MAP, f, ensure_ascii=False, indent=2)
    print(f"[OK] 生成 asr_confusion_map.json ({len(ASR_CONFUSION_MAP)} 组专名纠错映射)")

    # 4. 生成 120 条验收评测集
    eval_data = build_eval_dataset()
    assert len(eval_data) == 120, f"评测集应为 120 条，当前 {len(eval_data)} 条"
    eval_json_path = os.path.join(eval_dir, "eval_dataset_120.json")
    with open(eval_json_path, "w", encoding="utf-8") as f:
        json.dump(eval_data, f, ensure_ascii=False, indent=2)

    eval_csv_rows = [
        ["ID", "类别", "语种", "测试问句", "期望命中要点", "预期路径", "实际回复(填)", "响应耗时ms(填)", "是否通过(P/F)"]
    ]
    for item in eval_data:
        eval_csv_rows.append(
            [
                item["id"],
                item["category"],
                item["lang"],
                item["query"],
                " / ".join(item["expected_keywords"]),
                item["expected_route"],
                "",
                "",
                "",
            ]
        )
    write_csv(os.path.join(eval_dir, "eval_dataset_120.csv"), eval_csv_rows)
    print(f"[OK] 生成 eval_dataset_120.json & eval_dataset_120.csv ({len(eval_data)} 条)")


if __name__ == "__main__":
    main()
