#!/usr/bin/env python3
"""Render polished PDFs via headless Edge/Chrome (zero third-party Python deps).

Outputs to `--out` (default: `runtime/exports/`):
1. `南湖赛区_赛题3_解决方案_v2草稿.pdf` — A4 portrait, 2-page executive layout
2. `07_明日酒店进场总作战清单_手机版.pdf` — Mobile-first portrait cards (135x235mm)
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO_ROOT / "runtime" / "exports"

BROWSER_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def find_browser() -> str:
    for path in BROWSER_CANDIDATES:
        if Path(path).is_file():
            return path
    for name in ("msedge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError("No Edge/Chrome executable found for headless PDF printing.")


def print_html_to_pdf(browser: str, html_text: str, out_pdf: Path) -> None:
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hotel-pdf-") as tmp:
        html_path = Path(tmp) / "doc.html"
        profile_dir = Path(tmp) / "profile"
        html_path.write_text(html_text, encoding="utf-8", newline="\n")
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--allow-file-access-from-files",
            f"--user-data-dir={profile_dir}",
            "--no-pdf-header-footer",
            f"--print-to-pdf={out_pdf.resolve()}",
            html_path.resolve().as_uri(),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode != 0 or not out_pdf.exists() or out_pdf.stat().st_size < 10_000:
            raise RuntimeError(
                f"PDF print failed (rc={proc.returncode}): {(proc.stderr or proc.stdout).strip()[:400]}"
            )


def build_solution_v2_html() -> str:
    return """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>南湖赛区 赛题3 解决方案 v2草稿</title>
<style>
  @page { size: A4 portrait; margin: 0; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif;
    color: #1c2833;
    background: #ffffff;
    font-size: 9.2pt;
    line-height: 1.44;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
  .page {
    width: 210mm;
    height: 297mm;
    position: relative;
    overflow: hidden;
    page-break-after: always;
    background: #ffffff;
  }
  .page:last-child { page-break-after: auto; }
  .hero {
    background: linear-gradient(135deg, #0b2545 0%, #133c66 60%, #1d5b79 100%);
    color: #ffffff;
    padding: 13mm 14mm 10mm;
    border-bottom: 3px solid #d4a64a;
  }
  .hero-badge {
    display: inline-block;
    font-size: 7.4pt;
    font-weight: 700;
    letter-spacing: 0.4px;
    color: #f6d586;
    border: 1px solid rgba(246, 213, 134, 0.55);
    background: rgba(255, 255, 255, 0.08);
    padding: 2px 9px;
    border-radius: 99px;
    margin-bottom: 5px;
  }
  .hero h1 {
    font-size: 19pt;
    font-weight: 800;
    letter-spacing: 0.5px;
    margin-bottom: 4px;
  }
  .hero-sub {
    font-size: 8.6pt;
    color: #dce8f5;
  }
  .draft-pill {
    display: inline-block;
    background: #d4a64a;
    color: #0b2545;
    font-weight: 800;
    font-size: 7.2pt;
    padding: 1px 7px;
    border-radius: 4px;
    margin-left: 6px;
    vertical-align: middle;
  }
  .content {
    padding: 7mm 14mm 12mm;
  }
  .content-p2 {
    padding: 10mm 14mm 12mm;
  }
  .kpi-row {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 8px;
    margin-bottom: 9px;
  }
  .kpi {
    background: #f4f7fb;
    border: 1px solid #d8e2ee;
    border-top: 2.5px solid #133c66;
    border-radius: 7px;
    padding: 6.5px 8px;
    text-align: center;
  }
  .kpi.gold { border-top-color: #c99738; background: #fbf8f0; border-color: #eadbb5; }
  .kpi-val { font-size: 13.5pt; font-weight: 800; color: #0b2545; line-height: 1.2; }
  .kpi.gold .kpi-val { color: #9a6e17; }
  .kpi-lbl { font-size: 7.2pt; color: #4f6174; margin-top: 2px; }
  h2 {
    font-size: 10.8pt;
    font-weight: 800;
    color: #0b2545;
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 9px 0 5px;
    padding-bottom: 2.5px;
    border-bottom: 1.5px solid #e2e8f0;
  }
  h2 .bar {
    width: 4px;
    height: 12px;
    background: #c99738;
    border-radius: 2px;
    display: inline-block;
  }
  .lead-box {
    background: #f7f9fc;
    border-left: 3.5px solid #133c66;
    padding: 6px 10px;
    border-radius: 0 6px 6px 0;
    font-size: 8.6pt;
    color: #243447;
    margin-bottom: 4px;
  }
  .rules {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 6px;
    margin-top: 5px;
  }
  .rule-chip {
    background: #fff;
    border: 1px solid #d5dfe9;
    border-radius: 6px;
    padding: 5px 7px;
    font-size: 7.4pt;
    line-height: 1.35;
  }
  .rule-chip b { color: #0b2545; display: block; margin-bottom: 1px; }
  .card {
    background: #ffffff;
    border: 1px solid #d9e2ec;
    border-radius: 7px;
    padding: 8.5px 11px;
    margin-bottom: 7.5px;
  }
  .card.teal { border-left: 3.5px solid #0e7c7b; }
  .card.blue { border-left: 3.5px solid #133c66; }
  .card.amber { border-left: 3.5px solid #c99738; background: #fffdf7; }
  .card.red { border-left: 3.5px solid #b83b3b; background: #fff9f9; }
  .card-head {
    display: flex;
    align-items: center;
    gap: 6px;
    margin-bottom: 3px;
  }
  .tag {
    display: inline-block;
    font-size: 6.8pt;
    font-weight: 700;
    padding: 1.5px 6px;
    border-radius: 4px;
    color: #fff;
    background: #133c66;
    white-space: nowrap;
  }
  .tag.teal { background: #0e7c7b; }
  .tag.gold { background: #b8841e; }
  .tag.red { background: #a83232; }
  .tag.slate { background: #475569; }
  .card-title { font-size: 9.2pt; font-weight: 800; color: #0f2942; }
  .card-body { font-size: 8.1pt; color: #334155; line-height: 1.42; }
  .card-body b { color: #0f2942; }
  .pending {
    display: inline-block;
    font-size: 6.5pt;
    font-weight: 700;
    color: #92400e;
    background: #fef3c7;
    border: 1px solid #f59e0b;
    border-radius: 3px;
    padding: 0 4px;
    margin-left: 3px;
    vertical-align: middle;
  }
  .grid-2 {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 7px;
  }
  .grid-2 .card { margin-bottom: 0; }
  .bonus-stack .card { padding: 7.5px 11px; margin-bottom: 6.5px; }
  .ops-grid {
    display: grid;
    grid-template-columns: 1.15fr 1fr;
    gap: 8px;
    margin-bottom: 6px;
  }
  .ops-grid .card { margin-bottom: 0; }
  .barrier {
    display: flex;
    gap: 9px;
    align-items: flex-start;
    background: #f8fafc;
    border: 1px solid #dce5ef;
    border-radius: 7px;
    padding: 8px 11px;
    margin-bottom: 7px;
  }
  .b-num {
    flex: 0 0 22px;
    height: 22px;
    border-radius: 50%;
    background: #0b2545;
    color: #f6d586;
    font-weight: 800;
    font-size: 9pt;
    display: flex;
    align-items: center;
    justify-content: center;
    margin-top: 1px;
  }
  .b-text { font-size: 8.15pt; color: #334155; line-height: 1.4; }
  .b-text b { display: block; color: #0b2545; font-size: 8.8pt; margin-bottom: 1px; }
  .summary-box {
    margin-top: 8px;
    background: linear-gradient(90deg, #fdf8ec 0%, #f8f1dd 100%);
    border: 1px solid #e2c882;
    border-left: 4px solid #c99738;
    border-radius: 7px;
    padding: 8px 11px;
    font-size: 8.3pt;
    color: #3b2d0f;
    line-height: 1.45;
  }
  .summary-box b { color: #6e4e08; }
  .pending-box {
    margin-top: 7px;
    background: #fffbeb;
    border: 1px dashed #d97706;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 7.6pt;
    color: #78350f;
    line-height: 1.42;
  }
  .pending-box b { color: #92400e; }
  .pending-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 2px 14px;
    margin-top: 3px;
  }
  .footer {
    position: absolute;
    bottom: 0;
    left: 0;
    right: 0;
    height: 9mm;
    border-top: 1px solid #e2e8f0;
    padding: 0 14mm;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 7pt;
    color: #64748b;
    background: #fafbfc;
  }
</style>
</head>
<body>

<!-- PAGE 1 -->
<div class="page">
  <div class="hero">
    <div class="hero-badge">元苼具身智能部署态应用挑战赛 · 南湖赛区赛题 3 · v2 修订草稿</div>
    <h1>酒店机器人迎宾接待与自助入住引导 <span class="draft-pill">v2 DRAFT</span></h1>
    <div class="hero-sub">面向嘉兴南湖雷迪森酒店 · 基于智元远征 A3-Ultra · 聚焦“真机稳态落地、合规分工、原生头屏交互、解耦可复制”</div>
  </div>

  <div class="content">
    <div class="kpi-row">
      <div class="kpi">
        <div class="kpi-val">&le; 2 秒</div>
        <div class="kpi-lbl">真机首音 1.58–1.93s</div>
      </div>
      <div class="kpi">
        <div class="kpi-val">98.3%</div>
        <div class="kpi-lbl">官方 120 题评测 / 四语 100%</div>
      </div>
      <div class="kpi">
        <div class="kpi-val">&ge; 95%</div>
        <div class="kpi-lbl">大堂多点位带路往返闭环</div>
      </div>
      <div class="kpi gold">
        <div class="kpi-val">零外屏</div>
        <div class="kpi-lbl">A3-Ultra 曲面头屏 21 套素材</div>
      </div>
    </div>

    <h2><span class="bar"></span>一、整体定位与合规安全边界</h2>
    <div class="lead-box">
      机器人定位为酒店<b>“前台与客房服务的数字助手”</b>：白天分担大堂高峰重复问询、引导带路与自助入住协助；夜间陪伴单人值守；节庆婚宴承担主持互动、跳舞助兴与合影倒计时。不替代法律主体，只做有温度的流程引导与异常兜底。
    </div>
    <div class="rules">
      <div class="rule-chip"><b>责任边界隔离</b>收银、实名核验与发卡严格由酒店设备与员工闭环。</div>
      <div class="rule-chip"><b>全程隐私脱敏</b>禁读禁存明文姓名/手机/身份证，仅用“陈贵宾”等称呼。</div>
      <div class="rule-chip"><b>零外屏零入侵</b>无外接大堂大屏，不改机器人系统配置与既有业务。</div>
      <div class="rule-chip"><b>梯控安全红线</b>无梯控 SDK 时严禁物理进梯，本机强校验楼层白名单。</div>
    </div>

    <h2><span class="bar"></span>二、基础任务方案（必选，稳过验收）</h2>
    <div class="card blue">
      <div class="card-head">
        <span class="tag">基础任务 1</span>
        <span class="card-title">迎宾接待与周边推荐（首音 &le; 2s，准确率 &ge; 90%）</span>
      </div>
      <div class="card-body">
        <b>语音大脑链路：</b>采用独立应用 <code>AI_AGENT_4d183159</code> &rarr; 原始音频 <code>audio2llm</code> &rarr; 火山 2.0 SAUC 自动语种识别 &rarr; 专名纠错（由拳包厢 / 云禾 / 禾小馆 / 菱舟会客厅 / 科圣厅）&rarr; <b>纯云端 CAG（85 条官方 FAQ + 嘉兴南湖/月河文旅攻略，前缀缓存 95%–99%）</b> &rarr; 国内高速多语言流式 TTS 播报。<br>
        <b>迎宾触发策略：</b>以<b>语音唤醒对话 + PMS VIP 派单迎宾 + 看板一键迎宾</b>为稳定底座；现场同步实测灵心平台内置“迎宾功能”三项硬门槛（可关动作联动、有停留/冷却防骚扰、带路与演出不抢麦）。<span class="pending">待明日确认</span>
      </div>
    </div>

    <div class="card blue">
      <div class="card-head">
        <span class="tag">基础任务 2</span>
        <span class="card-title">大堂多点位引导带路（到达准确率 &ge; 95%）</span>
      </div>
      <div class="card-body">
        <b>点位布局：</b>在赛题 7 个必选点位基础上，完整支持 <b>1F 最多 11 个标准点位</b>（迎宾原点、前台、自助入住机、电梯口、洗手间、行李寄存处、曜大堂吧、全日餐厅 <i>1F 乘梯指引口</i>、四季国际宴会厅、二楼会议区 <i>1F 指引口</i>、充电桩备勤位），最终启用清单按酒店实地动线定案。<span class="pending">待明日确认</span><br>
        <b>高可靠交互：</b>自然口语带路 + 二轮纯肯定确认防误派；途中动态避让行人；支持<b>双语义语音打断</b>（“取消带路”停稳播报后自动返航，“停一下”原地停稳）；到点完整说完再停 3 秒返航迎宾位并自动触发 OTA 引导。
      </div>
    </div>

    <h2><span class="bar"></span>三、挑战任务方案（全覆盖，核心二开亮点）</h2>
    <div class="grid-2">
      <div class="card teal">
        <div class="card-head">
          <span class="tag teal">挑战任务 1</span>
          <span class="card-title">酒店 PMS / 房态系统对接</span>
        </div>
        <div class="card-body">
          构建<b>标准化解耦数据适配层</b>（双模保底）：只读读取脱敏后的入住/续住/退房房态与 VIP 抵店事件，自动派发迎宾准备与引导任务。若酒店按期开放测试 API 则无缝切换真房态；若集团审批或内网隔离暂不可接，则由沙箱完整跑通演示闭环。<span class="pending">待明日确认</span>
        </div>
      </div>

      <div class="card teal">
        <div class="card-head">
          <span class="tag teal">挑战任务 2</span>
          <span class="card-title">自助入住机 + 读卡 + 房卡机联动</span>
        </div>
        <div class="card-body">
          面向大堂实机<b>“忆客智能”自助入住机（No.1829）</b>，Hub 托管 <b>10 状态引导状态机</b>，驱动机器人手势与四语分步话术。优先对接设备只读状态回调；若暂不开放，启用<b>“伴随引导面板 + 语音推进”</b>双触发闭环（严禁摄像头拍身份证/屏幕）。连续失败 &ge;2 次、缺卡或外宾护照自动告警转前台。<span class="pending">待明日确认</span>
        </div>
      </div>

      <div class="card red">
        <div class="card-head">
          <span class="tag red">挑战任务 3</span>
          <span class="card-title">梯控接口预留与楼层限权（禁物理进梯）</span>
        </div>
        <div class="card-body">
          <b>预留标准梯控适配接口</b>；因酒店未开放梯控 SDK 且真实客梯安全风险不可控，<b>本期不执行物理进梯与跨楼层乘梯</b>。聚焦 1F 电梯口指引 + <b>看板实时改写宾客/员工白名单</b>并同步至 A 端持久化 + <b>本机越权硬拦截</b>（一键验权触发 <code>WHITELIST_BLOCKED</code>、播报拒绝提示并记录红条告警）。
        </div>
      </div>

      <div class="card teal">
        <div class="card-head">
          <span class="tag teal">挑战任务 4</span>
          <span class="card-title">店长端服务看板（PC / 手机双端）</span>
        </div>
        <div class="card-body">
          经 Nginx HTTPS/WSS 统一鉴权，实时展示平均响应首音、四语对话统计、带路成功率、任务完成率、客人 TOP 咨询需求、耗材缺货预警、楼层白名单同步状态、双槽电量与健康告警，并提供二次确认软急停与一键楼层验权。
        </div>
      </div>
    </div>
  </div>

  <div class="footer">
    <span>【南湖赛区】赛题 3：酒店机器人迎宾接待与自助入住引导 · 解决方案（v2 草稿）</span>
    <span>第 1 页 / 共 2 页</span>
  </div>
</div>

<!-- PAGE 2 -->
<div class="page">
  <div class="content-p2">
    <h2><span class="bar"></span>四、加分任务方案（P1–P3 全覆盖）</h2>
    <div class="bonus-stack">
      <div class="card amber">
        <div class="card-head">
          <span class="tag gold">加分 P1</span>
          <span class="card-title">客房耗材预测补货</span>
        </div>
        <div class="card-body">
          结合 PMS 当日入住率、续住/退房量、未来 3 天预订规律与不同房型标准耗材配额（洗漱用品、矿泉水、布草等）及历史消耗偏差，自动测算未来 1–3 天耗材需求，在店长看板直接生成次日补货清单与缺货预警。
        </div>
      </div>

      <div class="card amber">
        <div class="card-head">
          <span class="tag gold">加分 P2</span>
          <span class="card-title">大堂活动 / 婚宴主持与可编排节目单</span>
        </div>
        <div class="card-body">
          提供可视化时间轴节目单编辑器，自由编排<b>主持播报 + 头屏动态表情 + 礼仪动作 + 5 支舞蹈 + 3-2-1 倒计时合影</b>。起舞前强制校验机载激光雷达 <b>2 米净空</b>（<code>&lt;2m</code> 硬拦截并弹窗提示最小距离）；演出期自动锁定互斥并静音主动迎宾。
        </div>
      </div>

      <div class="card amber">
        <div class="card-head">
          <span class="tag gold">加分 P3</span>
          <span class="card-title">多语言接待（英 / 日 / 韩）+ 头屏居中 OTA 引导</span>
        </div>
        <div class="card-body">
          自动识别外宾语种（中 / 英 / 日 / 韩），实时切换同语知识库、流式语音播报与到点提示。服务结束节点直接在 <b>A3-Ultra 头部曲面屏</b>居中展示高对比二维码（未核实官方评价页码前严格标注“查看酒店与住客点评 / 离店后在原预订平台评价”）。
        </div>
      </div>
    </div>

    <h2><span class="bar"></span>五、原生头屏交互与常态化稳态运维</h2>
    <div class="ops-grid">
      <div class="card blue">
        <div class="card-head">
          <span class="tag">零外屏原生架构</span>
          <span class="card-title">A3-Ultra 头部曲面屏（21 套素材）</span>
        </div>
        <div class="card-body">
          彻底取消外接大堂大屏，严格对齐原厂 <b>1344&times;608 px @ 30fps</b>（H.264 High / YUV420p，黑底高对比，内容收敛中央安全区 <code>x&isin;[240,1104]</code> 防畸变），离线预渲染 <b>11 款动态表情 + 3-2-1 合影倒计时 + 四语 OTA 居中码 + 4 套活动横幅 + 2m 净空警示</b>，经 AimRT MQTT（<code>/aimmaster/face/play</code>）零延迟切换，零运动不占动作槽位。
        </div>
      </div>

      <div class="card slate" style="border-left: 3.5px solid #475569;">
        <div class="card-head">
          <span class="tag slate">稳态运维兜底</span>
          <span class="card-title">低电门禁 · 断链自愈 · 硬件急停</span>
        </div>
        <div class="card-body">
          <b>&bull; 补电策略：</b><code>&lt;20%</code> 拒绝非回充任务并告警，支持导航至充电备勤点；受原厂充电桩硬件对接限制，<b>本期采用定时人工补电/换电</b>（不承诺自动插电对接）。<br>
          <b>&bull; 通信与安全：</b>A 端独立 <b>5s 心跳看门狗</b>，Wi-Fi&harr;5G 切网 5–10s 自动恢复；舞蹈与运动全程配备原厂遥控器硬件急停监护。
        </div>
      </div>
    </div>

    <h2><span class="bar"></span>六、核心技术壁垒（为何稳落地、难复制）</h2>
    <div class="barrier">
      <div class="b-num">1</div>
      <div class="b-text"><b>“低延迟 + 防幻觉 + 强合规”的酒店垂直大脑</b>纯云端 CAG 前缀缓存命中 95%–99%，实测首音 1.58–1.93s、120 题严评 98.3%、四语语义 100%；专名纠错精准覆盖跨楼层易错厅名，严格杜绝幻觉房价与隐私泄露。</div>
    </div>
    <div class="barrier">
      <div class="b-num">2</div>
      <div class="b-text"><b>“原生曲面头屏 + 激光雷达 2m 净空”安全具身交互</b>零外屏减轻现场部署负担，头屏表情/倒计时/OTA 与四语语音动作协同；双点云实时净空检测硬拦截近距起舞，守住大堂高频人流安全线。</div>
    </div>
    <div class="barrier">
      <div class="b-num">3</div>
      <div class="b-text"><b>动态大堂高可靠带路与双语义打断自愈</b>二轮自然确认防误派、途中动态绕障、中途“取消返航 / 原地停稳”双语义、到点说完再停 3 秒返航与自动 OTA，端到端闭环稳定可靠。</div>
    </div>
    <div class="barrier">
      <div class="b-num">4</div>
      <div class="b-text"><b>跨酒店快速复制的“标准化解耦适配层”</b>将机器人核心能力与 PMS、自助入住机、梯控品牌彻底解耦。迁移至新酒店仅需替换轻量适配模块与 1F 点位文件，大幅压缩复制周期。</div>
    </div>
    <div class="barrier">
      <div class="b-num">5</div>
      <div class="b-text"><b>从“单点接待”到“经营提效”的商业数据闭环</b>沉淀多语问询热点、看板 KPI、OTA 引导与耗材补货预测，既释放前台人力又辅助精细化备货，形成清晰 ROI 壁垒。</div>
    </div>

    <div class="summary-box">
      <b>一句话总结：</b>本方案围绕嘉兴南湖雷迪森酒店真实运营与合规边界，以<b>“原生头屏 + 稳态具身服务”</b>为底座、以<b>“解耦系统对接 + 楼层限权硬拦截”</b>为抓手、以<b>“店长看板 + 耗材预测”</b>为商业增值，打造一台安全可控、零外屏、可快速复制到同类高端酒店的数字迎宾助手。
    </div>

    <div class="pending-box">
      <b>v2 草稿待明日（2026-12-26）现场确认后定稿的 4 项（定稿前请勿外发为终版承诺）：</b>
      <div class="pending-grid">
        <div>1. <b>PMS 接口</b>：真测试 API 无缝对接 vs 沙箱适配层演示</div>
        <div>2. <b>忆客智能（No.1829）</b>：开放回调 vs 伴随面板 + 语音双触发</div>
        <div>3. <b>1F 最终点位与充电位</b>：11 / 9 / 7 点与供电方式定案</div>
        <div>4. <b>灵心内置“迎宾功能”</b>：3 项硬验收全过才开，否则关闭</div>
      </div>
    </div>
  </div>

  <div class="footer">
    <span>【南湖赛区】赛题 3：酒店机器人迎宾接待与自助入住引导 · 解决方案（v2 草稿）</span>
    <span>第 2 页 / 共 2 页</span>
  </div>
</div>

</body>
</html>
"""


def build_mobile_checklist_html() -> str:
    return r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>明日酒店进场总作战清单（手机版）</title>
<style>
  @page { size: 135mm 235mm; margin: 6mm 6mm 7mm; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif;
    font-size: 9.8pt;
    line-height: 1.48;
    color: #1e293b;
    background: #ffffff;
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }
  .top-banner {
    background: linear-gradient(135deg, #0b2545 0%, #164b78 100%);
    color: #fff;
    padding: 12px 13px;
    border-radius: 10px;
    border-bottom: 3px solid #d4a64a;
    margin-bottom: 10px;
  }
  .top-banner .sub { font-size: 7.8pt; color: #f6d586; font-weight: 700; margin-bottom: 2px; }
  .top-banner h1 { font-size: 13.5pt; font-weight: 800; line-height: 1.3; }
  .top-banner .meta { font-size: 7.6pt; color: #d6e4f2; margin-top: 3px; }
  .alert-box {
    background: #fef2f2;
    border: 1px solid #fecaca;
    border-left: 4px solid #dc2626;
    border-radius: 8px;
    padding: 8px 10px;
    margin-bottom: 10px;
    font-size: 8.5pt;
    color: #7f1d1d;
    break-inside: avoid;
  }
  .alert-box b { color: #991b1b; }
  .alert-box ul { padding-left: 15px; margin-top: 3px; }
  .alert-box li { margin-bottom: 2px; }
  .phase {
    margin: 7px 0 4px;
    padding: 4px 10px;
    background: #0b2545;
    color: #fff;
    border-radius: 7px;
    font-size: 9.5pt;
    font-weight: 800;
    border-left: 4px solid #d4a64a;
    break-after: avoid;
  }
  .phase.p2 { background: #0f5f5e; }
  .phase.p3 { background: #7c2d12; }
  .phase.p4 { background: #334155; }
  .phase.p5 { background: #6b4e16; }
  .sub-h {
    font-size: 9.2pt;
    font-weight: 800;
    color: #0b2545;
    margin: 8px 0 5px;
    padding-bottom: 2px;
    border-bottom: 1.5px solid #cbd5e1;
    break-after: avoid;
  }
  .card {
    background: #f8fafc;
    border: 1px solid #dbe4ee;
    border-radius: 8px;
    padding: 5.5px 8.5px;
    margin-bottom: 4.5px;
    break-inside: avoid;
  }
  .card.warn { background: #fffbeb; border-color: #fde68a; border-left: 3.5px solid #d97706; }
  .card.ok { background: #f0fdf4; border-color: #bbf7d0; border-left: 3.5px solid #16a34a; }
  .card.red { background: #fef2f2; border-color: #fecaca; border-left: 3.5px solid #dc2626; }
  .chk-row {
    display: flex;
    align-items: flex-start;
    gap: 7px;
  }
  .box {
    flex: 0 0 13px;
    height: 13px;
    border: 1.6px solid #0b2545;
    border-radius: 3px;
    margin-top: 3px;
    background: #fff;
  }
  .chk-body { flex: 1; min-width: 0; font-size: 8.1pt; line-height: 1.36; }
  .id-pill {
    display: inline-block;
    font-size: 7.2pt;
    font-weight: 800;
    color: #fff;
    background: #133c66;
    padding: 0 5px;
    border-radius: 3px;
    margin-right: 4px;
    vertical-align: middle;
  }
  .id-pill.teal { background: #0e7c7b; }
  .id-pill.amber { background: #b45309; }
  .id-pill.red { background: #b91c1c; }
  .id-pill.done { background: #15803d; }
  .title { font-weight: 800; color: #0f2942; font-size: 9pt; }
  .kv { margin-top: 2px; font-size: 7.7pt; color: #334155; }
  .kv b { color: #0f2942; }
  .cmd {
    margin-top: 4px;
    background: #0f172a;
    color: #e2e8f0;
    font-family: Consolas, "Courier New", monospace;
    font-size: 7.4pt;
    line-height: 1.38;
    padding: 5px 7px;
    border-radius: 5px;
    word-break: break-all;
    white-space: pre-wrap;
  }
  .note {
    font-size: 7.8pt;
    color: #64748b;
    background: #f1f5f9;
    border-radius: 6px;
    padding: 5px 8px;
    margin-bottom: 6px;
    break-inside: avoid;
  }
  .page-break { page-break-before: always; }
</style>
</head>
<body>

<div class="top-banner">
  <div class="sub">嘉兴南湖雷迪森酒店 · A3-Ultra</div>
  <h1>明日进场总作战清单</h1>
  <div class="meta">2026-12-26 手机随身打勾版 · 对齐 M12.7 + M13 本地改动</div>
</div>

<div class="alert-box">
  <b>进场前版本衔接提醒（防踩坑）：</b>
  <ul>
    <li><b>云端共享站</b>已跑 <b>M12.7（e88e479）</b>，公网 7/7 通过。</li>
    <li><b>本机工作区</b>新增 <b>M13 本地未发版</b>（21 套头屏素材 + MQTT 桥接 + <code>deploy-head-screen</code> + 看板验权按钮）。</li>
    <li>明日 <code>deploy-bridge</code> / <code>deploy-head-screen</code> / 标定 / L1–L4 <b>直接可用</b>；新验权按钮与头屏云端点播需先本机测试，收口后再发 M13 到云端。</li>
  </ul>
</div>

<div class="phase">一、进场前 5 分钟快速启动</div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S1</span><span class="title">配置 a3u-hotel 免密 SSH</span>
  <div class="kv">在 <code>~/.ssh/config</code> 填入酒店机器人 HDU IP、用户名与免密私钥，然后验证：</div>
  <div class="cmd">ssh a3u-hotel "uname -a; python3 --version"</div>
</div></div></div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S2</span><span class="title">部署最新 HDU 桥接包 .pyz（含 hfa_face.py）</span>
  <div class="cmd">.\hotelctl.cmd live-a deploy-bridge --ssh-host a3u-hotel</div>
</div></div></div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S3</span><span class="title">上传并 MD5 校验 21 套头屏素材</span>
  <div class="kv">写入远端 <code>/home/agi/Desktop/hotel-head-screen</code>：</div>
  <div class="cmd">.\hotelctl.cmd live-a deploy-head-screen --ssh-host a3u-hotel</div>
</div></div></div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S4</span><span class="title">启动 observe 只读 + 本机语音 D</span>
  <div class="kv">双击 <code>一键总控台.cmd</code> &rarr; 选 <b>1</b>。核对酒店机器人已绑定灵心 <b>AI_AGENT_4d183159</b> 且全网仅 1 个实例（不动公司原服务）。</div>
</div></div></div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S5</span><span class="title">零动作只读健康与版本摸底</span>
  <div class="cmd">.\hotelctl.cmd live-a health --json</div>
  <div class="kv">核对：电量 &ge;30%、<code>estop: false</code>、<code>alerts: []</code>、<code>localization_ok: true</code>、<code>1F map_id</code>、点云有效帧、固件及动作/舞蹈资源名。</div>
</div></div></div>

<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">S6</span><span class="title">逐点采录 1F 11 点位并校验</span>
  <div class="kv">首点 <code>welcome_origin</code> 必加 <code>--reset-map</code> 锁酒店地图：</div>
  <div class="cmd">.\hotelctl.cmd bindings capture --poi welcome_origin --out runtime/bindings-hotel.json --reset-map
.\hotelctl.cmd bindings validate runtime/bindings-hotel.json --bridge-url http://127.0.0.1:18739 --json</div>
</div></div></div>

<div class="phase p2 page-break">二、现场必问对接清单（4 类对象）</div>

<div class="sub-h">2.1 酒店大堂 / 工程部 / 运营主管</div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill teal">H1</span><span class="title">1F 全部点位动线确认</span>
  <div class="kv">确认曜大堂吧、四季宴会厅、行李寄存、2F 会议区指引口（楼梯/电梯）、13F 餐厅乘梯指引点站位与禁停区。<b>兜底：</b>封锁不可达则收敛为 9 或 7 点。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill teal">H2</span><span class="title">充电桩与待机供电位</span>
  <div class="kv">确认 1F 是否有固定电源插座、不挡消防通道且允许长期停放。<b>兜底：</b>无电源则作备勤指引点，人工推后场补电。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill teal">H3</span><span class="title">宾客 / 员工真实楼层分层</span>
  <div class="kv">问清宾客可通楼层（如 1/2/12/13F）和限制楼层（如 18F），填入看板白名单同步 A。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill teal">H4</span><span class="title">官方 OTA「评价页」二维码</span>
  <div class="kv">索取携程/美团/大众点评评价页码（现有码仅详情页）。拿到后加 <code>--official-review-qr</code> 重出头屏素材；拿不到保持合规提示。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill teal">H5</span><span class="title">Wi-Fi / 5G 测速与背景音量</span>
  <div class="kv">在迎宾位、电梯口、自助机测速并听播报音量。主用酒店 Wi-Fi + 5G 热点备，避开信号盲区。</div>
</div></div></div>

<div class="sub-h">2.2 酒店 IT / PMS 管理方（双模保底 + 设截止线）</div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">P1</span><span class="title">PMS 品牌型号与测试 API 截止时间</span>
  <div class="kv">何时提供<b>测试环境</b>文档与密钥？（建议设截止线：彩排前 48h）。超期直接锁死沙箱 + 适配层架构。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">P2</span><span class="title">最小脱敏字段</span>
  <div class="kv">只读：① 当日入住/续住/退房/可用房数；② 脱敏 VIP 抵店事件；③ 未来 3 天预订数。<b>严禁传明文全名/手机/身份证。</b></div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">P3</span><span class="title">内网隔离与放行策略</span>
  <div class="kv">是否仅限内网？能否只读放行云端共享站出口 IP 或 VPN？绝不违背安全红线穿透。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">P4</span><span class="title">客房耗材基准配额（加分 P1）</span>
  <div class="kv">索取各房型标准定额（矿泉水/洗漱/布草）及近期消耗偏差（不含成本价）。</div>
</div></div></div>

<div class="sub-h page-break">2.3 杭州亿客科技 · 忆客智能自助机（No.1829）</div>
<div class="note">售后：<b>400-860-0763</b> · 首页 4 入口（有预订/无预订/团队/退房），下方左凭条口、中蓝白身份证区、右收发卡口。</div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">K1</span><span class="title">能否开放只读步骤回调？</span>
  <div class="kv">Webhook / MQTT / 串口广播当前页（放身份证/人脸/支付/出卡/失败）。<b>拿不到：</b>启用「伴随面板 + 语音推进」（绝不拍身份证/屏幕）。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">K2</span><span class="title">缺卡 / 异常告警接口</span>
  <div class="kv">有则直连 <code>ERR_CARD_EMPTY</code> 告警前台；无则人工或客人语音触发升级。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">K3</span><span class="title">办理顺序与外宾护照规则</span>
  <div class="kv">确认机器是否支持护照；微调四语话术补入「先点有预订入住」。</div>
</div></div></div>

<div class="sub-h">2.4 灵心平台：WITA 模板与内置「迎宾功能」</div>
<div class="note">红线：<b>绝不动已验收全绿的 AI_AGENT_4d183159</b>（120 题 118/120，四语 100%，首音 1.58–1.93s）。</div>
<div class="card red"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill red">L1</span><span class="title">WITA 多语言模板能否挂 AgentSDK？</span>
  <div class="kv">只查是否支持 <code>audio2llm / asr2llm</code> 回调。<b>不支持直接放弃</b>（会断掉全部二开联动）；支持才另建测试应用抽测。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">L2</span><span class="title">迎宾① 能否关闭动作联动？</span>
  <div class="kv">只播问候语、不私自做动作（防撞 2m 净空或冲突头屏）。不能关 &rarr; <b>立即关闭</b>。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">L3</span><span class="title">迎宾② 是否有停留 / 冷却防骚扰？</span>
  <div class="kv">建议冷却 &ge;30–60s，早/午高峰实测不狂招呼路人。误触高 &rarr; <b>关闭改保底</b>。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">L4</span><span class="title">迎宾③ 带路与演出期不抢麦？</span>
  <div class="kv">在带路中、<code>proactive_muted=true</code> 时若绕过互斥打断播报 &rarr; <b>立即关闭</b>。</div>
</div></div></div>

<div class="phase p3 page-break">三、现场监护分级验机（L1–L5 + 头屏）</div>
<div class="note"><b>安全要求：</b>切 live 前确认有人监护、清场、<b>原厂遥控器急停在手</b>。在总控台先选 <b>8</b> 停 observe，再选 <b>2</b> 输入 <b>YES</b>。每级 0 告警再进下一级。</div>

<div class="card ok"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill done">L1</span><span class="title">四语 PlayTTS 抽测</span>
  <div class="kv">测 zh / en / ja / ko 清晰度与大堂音量。</div>
</div></div></div>
<div class="card ok"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill done">L2</span><span class="title">礼仪动作 + mc:*.db 动作</span>
  <div class="kv">hand_heart / wave_hands / bow_welcome + greet_wave / taiji_pose / shrug_apology / look_around。</div>
</div></div></div>
<div class="card red"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill red">L3</span><span class="title">2m 净空拦截 + 5 支舞（仅硬件急停！）</span>
  <div class="kv">先站近 &lt;2m 验 <code>CLEARANCE_BLOCKED</code>；清场由短到长：simple_action_dance(14.6s) &rarr; solo_dance_01(20.5s) &rarr; wedding_celebration_01(27.6s) &rarr; festival_dance_01(40.5s) &rarr; welcome_dance_01(45.7s)。</div>
</div></div></div>
<div class="card ok"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill done">L4</span><span class="title">11 点位导航 + 交互闭环</span>
  <div class="kv">先 2–3 点往返再全量 11 点；验二轮确认、「取消带路」返航、「停一下」原地停稳、到点说完停 3s 返航 + OTA。</div>
</div></div></div>
<div class="card ok"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill done">L5</span><span class="title">挑战 3 白名单与越权硬拦截（禁进梯）</span>
  <div class="kv">看板改写白名单同步 A；验「宾客&rarr;18F」报 <code>WHITELIST_BLOCKED</code> + 拒播提示 + 红条，「宾客&rarr;1F」放行 <code>ARRIVED_FLOOR</code>。</div>
</div></div></div>
<div class="card warn"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill amber">R3</span><span class="title">头部曲面屏试播（4 款代表素材）</span>
  <div class="kv">调本机 <code>127.0.0.1:18739/api/v1/head_screen/play</code>（带 <code>X-Bridge-Token</code>）或本地 Hub <code>/api/head-screen/play</code> 抽测：<br>
  &bull; <code>hotel_expr_welcome</code>（黑底融边/亮度）<br>
  &bull; <code>hotel_ota_qr_zh</code>（曲面扫码距离）<br>
  &bull; <code>hotel_photo_countdown_321</code>（倒计时流畅度）<br>
  &bull; <code>hotel_banner_clearance_warn</code>（远距可读性）</div>
</div></div></div>

<div class="phase p4">四、下午 / 晚间联调收口清单</div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">C1</span><span class="title">头屏转正与下线 /hotel/screen</span>
  <div class="kv">R3 试播通过后设 <code>HEAD_SCREEN_ENABLED=true</code> 并清理外屏页面/路由。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">C2</span><span class="title">接口定案、提交并发布 M13 上云</span>
  <div class="kv">按 H/P/K/L 结果收口代码 &rarr; <code>hotelctl.cmd test</code> + <code>cloud-sync</code> &rarr; 发布云端共享站。</div>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="id-pill">C3</span><span class="title">定稿赛前双文档</span>
  <div class="kv">编写《5–8 分钟 6 主线评委演示剧本》与最终版《解决方案 v2》。</div>
</div></div></div>

<div class="phase p5">五、应急与撤场速查</div>
<div class="card red"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="title">紧急接管：</span><span class="kv">第一时间按<b>原厂遥控器硬件急停</b>，禁关网页/断 SSH/杀进程代替急停。</span>
</div></div></div>
<div class="card"><div class="chk-row"><div class="box"></div><div class="chk-body">
  <span class="title">正常撤场：</span><span class="kv">确认停稳 &rarr; <code>一键总控台.cmd</code> 选 <b>9</b> 全停。若旧锁残留：</span>
  <div class="cmd">.\hotelctl.cmd live-a stop --clear-stale</div>
</div></div></div>

</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Export hotel solution v2 draft & mobile checklist PDFs.")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory (gitignored runtime/ path).")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    browser = find_browser()
    print(f"[browser] {browser}")

    targets = (
        ("南湖赛区_赛题3_解决方案_v2草稿.pdf", build_solution_v2_html()),
        ("07_明日酒店进场总作战清单_手机版.pdf", build_mobile_checklist_html()),
    )
    for filename, html in targets:
        out_pdf = out_dir / filename
        print_html_to_pdf(browser, html, out_pdf)
        print(f"[ok] {out_pdf} ({out_pdf.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
