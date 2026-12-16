# 开发与协作

[项目首页](../README.md) · [安装环境](deployment.md) · [接口联调](api.md)

## 源码位置

| 路径 | 内容 |
|---|---|
| [src/hotel_b/](../src/hotel_b/) | Python 包。启动入口为 `__main__.py`，HTTP 服务在 `app.py` |
| [data/](../src/hotel_b/data/) | 节假日、活动来源、姓名样本和姓氏表 |
| [static/](../src/hotel_b/static/) | 页面入口及 `css/`、`js/`、`i18n/`、`assets/` |
| [api.zh.json](../src/hotel_b/static/i18n/api.zh.json) | 在线接口文档的字段、示例和错误码 |
| [config/](../config/) | 服务和接收端配置 |
| [scripts/](../scripts/) | 启停脚本及桌面启动器 |

接入酒店 PMS 时，在 [pms.py](../src/hotel_b/pms.py) 对接只读接口，完成认证、字段映射和姓名保护。入住与退房事件需另行接入。修改 IP 只改变服务地址。

## 提交修改

在仓库根目录，从最新 `main` 新建分支。以下以修改 `src/hotel_b/forecast.py` 为例。

```bash
git switch main
git pull --ff-only
git switch -c feature/supply-forecast
```

修改并按[演示与验收](usage.md#演示与验收)核对相关功能后，只暂存本次涉及的文件。提交信息用英文，首字母大写，以英文句号结尾。

```bash
git add -- src/hotel_b/forecast.py
git diff --cached
git commit -m "Improve supply demand forecasting."
git push -u origin feature/supply-forecast
```

打开 [Pull Requests](https://github.com/Rayy0527/Hotel-PMS/pulls)，点击「New pull request」。目标分支选 `main`，来源选自己的分支。写明改动和验证结果，提交给仓库负责人审核合并。

**提交前核对**　`config/config.ini` 受 Git 跟踪，勿提交本机专用地址。不要上传 `.venv/`、`runtime/`、数据库、密码或真实住客资料。
