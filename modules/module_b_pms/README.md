# 嘉兴南湖雷迪森酒店 · Hotel-PMS

南湖赛题 3 · 分工 B。管理预订和房态，按入住、退房事件自动派单，提醒周边活动，预测 13 种耗材的未来三天用量并给出补货建议。

[操作手册](docs/usage.md) · [安装与部署](docs/deployment.md) · [HTTP 接口](docs/api.md) · [开发与协作](docs/development.md)

**仅限本机或受控局域网。** 本地演示库含 30 间客房，未加密，请只用虚构资料。尚未接入酒店 PMS、真实机器人、支付或身份核验设备。

## 团队访问

只需一台电脑运行 PMS。队友用 Windows、macOS 或 Linux 的浏览器打开负责人分享的局域网地址，无需安装项目。程序用同一地址调用接口，路径见 [HTTP 接口](docs/api.md)。所有人共用一份数据。

服务电脑按[局域网部署](docs/deployment.md#局域网部署)配置。团队模式自动停用内置接收端，任务留给队友的程序领取。

## 本机演示

在 Ubuntu 桌面使用 Git、Python 3.10 及以上版本和用户级 systemd。私有仓库需先接受邀请并登录 Git 客户端。已有项目先看[版本更新](docs/deployment.md#版本更新)。

```bash
git clone https://github.com/Rayy0527/Hotel-PMS.git
cd Hotel-PMS
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

按[本机配置](docs/deployment.md#修改-ip-和端口)核对地址，执行 `./scripts/manage.sh start` 启动业务服务和自动接收端。

- **打开服务**　[前台页面](http://127.0.0.1:8082/) · [中文接口文档](http://127.0.0.1:8082/docs) · [服务状态](http://127.0.0.1:8082/health)。本机密码在 `runtime/frontdesk-password.txt`。
- **停止演示**　执行 `./scripts/manage.sh stop`，数据保留。
- **提交修改**　从最新 `main` 创建分支，验证后[提交 PR](docs/development.md#提交修改)。

## 项目结构

后端使用 Python、FastAPI、Uvicorn 和 SQLite。前端使用原生 HTML、CSS 和 JavaScript。

```text
Hotel-PMS/
├── config/           # 服务和接收端的地址、端口
├── docs/             # 操作、部署、接口和协作说明
├── scripts/          # 启停脚本及桌面启动器
├── src/hotel_b/      # Python 源码
│   ├── data/         # 节假日、活动来源和姓名样本
│   └── static/       # 页面、样式、脚本、中文文案及图片
├── .gitignore
├── README.md
└── requirements.txt
```

本机的 `.venv/` 和 `runtime/` 位于仓库根目录，不随 Git 上传。
