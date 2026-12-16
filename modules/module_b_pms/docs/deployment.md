# 安装、更新与部署

[项目首页](../README.md) · [首次安装](#首次安装) · [局域网部署](#局域网部署) · [IP 与端口配置](#修改-ip-和端口) · [版本更新](#版本更新) · [Ubuntu 开机自启](#ubuntu-开机自启)

**队友只需浏览器或 HTTP 客户端。** 仅服务电脑需要安装项目。所有人访问同一台电脑，共用 `runtime/hotel.sqlite3` 中的订单、任务和库存。

## 局域网部署

### 队友访问

连入服务电脑所在的局域网，用负责人发来的实际地址替换下表示例。队友电脑上的 `127.0.0.1` 指向队友自己。

| 用途 | 地址示例 |
|---|---|
| 前台页面、程序调用的基础地址 | `http://192.168.1.100:8082` |
| 中文接口文档 | `http://192.168.1.100:8082/docs` |
| 检查连接，正常时 `status` 为 `ok` | `http://192.168.1.100:8082/health` |

### 修改 IP 和端口

在服务电脑上打开 [config/config.ini](../config/config.ini)，用以下任一组配置替换文件内容并保存。首次安装时，在克隆后、启动前配置。

#### 自动识别局域网 IP（推荐 Ubuntu 联调）

```ini
[server]
host = auto
port = 8082

[receiver]
host = 127.0.0.1
port = 8082
```

启动时通过 Linux 的 `ip` 命令识别默认路由的私有 IPv4。仅允许本机和所选网段访问。服务电脑可用 `127.0.0.1`，队友用前台页底部显示的「局域网地址」。

#### 手动指定局域网 IP（Windows 或内网服务器）

先在服务电脑上查连接公司网络的网卡，跳过回环、虚拟网卡和 VPN。

| 系统 | 在终端运行 | 读取示例 |
|---|---|---|
| Ubuntu | `ip -br -4 addr show up` | 看到 `192.168.1.100/24`，只取 `192.168.1.100` |
| Windows | `ipconfig` | 查看已连接的以太网或无线局域网适配器的「IPv4 地址」 |

把下方 `192.168.1.100` 换成查到的地址。此设置只指定 PMS 监听的地址，不会修改电脑的 IP。

```ini
[server]
host = 192.168.1.100
port = 8082

[receiver]
host = 127.0.0.1
port = 8082
```

服务只监听所填 IP，服务电脑和队友都用这个地址访问。请管理员将端口访问范围限制在获准网段。

#### 仅本机演示

```ini
[server]
host = 127.0.0.1
port = 8082

[receiver]
host = 127.0.0.1
port = 8082
```

仅服务电脑可访问 [本机前台](http://127.0.0.1:8082/)。Ubuntu 管理脚本默认同时启动业务服务和自动接收端。

### 更换端口

`host` 不含 `http://`、端口或路径。`port` 范围为 1–65535。若 `8082` 被占用，可改用空闲端口，如 `9000`。

- **局域网联调**　只改 `[server]` 的 `port`，保留 `[receiver]`。管理脚本会停止内置接收端，任务由队友的程序领取。另行启动的接收端及其自启任务请手动停用。
- **本机演示**　将 `[server]` 和 `[receiver]` 的 `port` 改成相同的值。

### 重启与验证

1. **应用配置**　新主机按[首次安装](#首次安装)启动。已部署的 Ubuntu 主机在仓库根目录运行 `./scripts/manage.sh restart`，或双击 [Restart Hotel B](../scripts/restart.desktop)。手动运行的服务按 `Ctrl+C` 停止，再从 `src` 目录重新执行对应系统的启动命令。
2. **确认地址**　查看启动输出，Ubuntu 也可运行 `./scripts/manage.sh status`。在服务电脑上用实际 IP 和端口打开 `/health`，如 `http://192.168.1.100:8082/health`。若已改用 `9000`，网址中的端口也改为 `9000`。返回 `status` 为 `ok` 表示服务正常。
3. **跨设备验证**　局域网联调时，用另一台同网段设备打开相同的 `/health` 地址。确认正常后，去掉 `/health` 打开前台，或改为 `/docs` 查看接口文档。无法访问时见[连接排查](#连接排查)。

**换网或换机**　自动模式重启后会重新识别 IP。手动模式先查新 IP，更新 `[server]` 的 `host` 后再启动。将新地址和端口发给队友，同步更新调用程序的基础地址。迁移原有数据见[换机](#换机)。

服务电脑需保持开机、联网且不休眠。**HTTP 未加密，任务领取无需登录。只用虚构资料，勿绑定 `0.0.0.0` 或向公网开放。**

### 前台密码

| 访问地址 | 服务电脑上的密码文件 |
|---|---|
| 本机 `127.0.0.1` | `runtime/frontdesk-password.txt` |
| 局域网地址 | `runtime/frontdesk-lan-password.txt` |

首次使用时自动生成。需要改密码时，编辑对应文件并重启服务。只向需要前台权限的成员提供密码。

### 连接排查

- **服务电脑打不开**　核对终端显示的地址和运行状态，Ubuntu 可用 `./scripts/manage.sh status`。端口冲突时[更换端口](#更换端口)。无法识别局域网时，检查网络或手动指定内网 IPv4。
- **本机能打开，队友打不开**　先在服务电脑用局域网地址打开 `/health`。再核对队友的 IP 网段、网址和端口。请管理员检查防火墙、无线客户端隔离及跨网段限制。
- **网页能打开，登录失败**　核对地址对应的[前台密码](#前台密码)。本机和局域网需分别登录。

## 首次安装

先接受 [Hotel-PMS](https://github.com/Rayy0527/Hotel-PMS) 私有仓库邀请，用获授权的 GitHub 账号登录 Git 客户端。需要 Git 和 Python 3.10 及以上版本。

```bash
git clone https://github.com/Rayy0527/Hotel-PMS.git
cd Hotel-PMS
```

仓库目录可改名，保留仓库内的 `src/hotel_b/`。先按[使用场景配置 IP 和端口](#修改-ip-和端口)，再从仓库根目录执行相应命令。

### Ubuntu

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
./scripts/manage.sh start
```

管理脚本使用用户级 systemd。只需业务服务时，最后一行改为 `./scripts/manage.sh start server`。

### 无用户级 systemd 的 Linux 设备

先执行 Ubuntu 的虚拟环境和依赖安装命令，再切换到仓库内的 `src` 启动服务。

```bash
cd src
../.venv/bin/python -m hotel_b
```

仅本机演示需要自动接单时，在另一个终端进入同一 `src` 目录，执行 `../.venv/bin/python -m hotel_b.receiver`。按 `Ctrl+C` 停止。

### Windows

在仓库根目录打开 PowerShell。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Set-Location src
..\.venv\Scripts\python.exe -m hotel_b
```

仅本机演示需要自动接单时，在同一 `src` 目录另开终端，运行 `..\.venv\Scripts\python.exe -m hotel_b.receiver`。开机自启用任务计划程序，程序填仓库内 `.venv\Scripts\python.exe` 的绝对路径，起始目录填仓库内 `src` 的绝对路径。参数填 `-m hotel_b`，仅本机演示可另建任务填 `-m hotel_b.receiver`。按需启用未登录运行、失败重启，取消运行时限。

Windows 和机器人部署须在目标设备上验证。

## 服务管理

启动后用浏览器打开终端显示的地址，勿直接打开 HTML 文件。Ubuntu 桌面可双击 `scripts/` 内的启动器。

| 操作 | 启动器 | 命令 |
|---|---|---|
| 按配置启动 | [Start Hotel B](../scripts/start.desktop) | `./scripts/manage.sh start` |
| 重启并读取配置 | [Restart Hotel B](../scripts/restart.desktop) | `./scripts/manage.sh restart` |
| 停止并保留数据 | [Stop Hotel B](../scripts/stop.desktop) | `./scripts/manage.sh stop` |
| 查看运行状态和访问地址 | — | `./scripts/manage.sh status` |

双击启动或重启会打开浏览器。关闭网页不会停服。本机演示时，命令末尾加 `server` 或 `receiver` 可只管理一个进程。

## 版本更新

在仓库根目录运行 `git status --short --branch`，确认当前为 `main`，先保存本地修改。

**拉取前**　若管理脚本仍在仓库根目录，先停止旧服务。

1. 记下旧 `config.ini` 中的自定义地址。在 Ubuntu 上用 `./manage.sh status` 核对本项目的进程和自启状态。
2. 已启用自启的进程分别用 `./manage.sh disable server` 或 `./manage.sh disable receiver` 停用。再用 `./manage.sh stop` 停止本项目的旧进程。手动启动的进程用 `Ctrl+C` 停止。

**拉取代码**　Ubuntu 使用原虚拟环境更新依赖。

```bash
git pull --ff-only
.venv/bin/python -m pip install -r requirements.txt
```

**拉取后**　保留现有 `.venv/` 和 `runtime/`，在 `config/config.ini` 核对地址。

- Ubuntu 用 `./scripts/manage.sh restart`，脚本按服务地址选择运行模式。若刚停用旧版自启，请按需[重新启用](#ubuntu-开机自启)。
- Windows 用原虚拟环境重装依赖并重启进程。旧版任务计划程序的起始目录改为仓库内的 `src`。

### 换机

在新主机克隆项目、安装依赖并[配置地址](#修改-ip-和端口)。如需保留原有数据，先停止原服务，在新主机首次启动前将 `runtime/hotel.sqlite3` 复制到相同位置。数据库含完整的演示住客资料，请勿上传或公开分享。

## Ubuntu 开机自启

确定最终安装路径后，在仓库根目录用普通用户执行。

| 操作 | 命令 |
|---|---|
| 立即启动业务服务并设为自启 | `./scripts/manage.sh enable server` |
| 本地演示需要自动接单时 | `./scripts/manage.sh enable receiver` |
| 联调前停用接收端自启 | `./scripts/manage.sh disable receiver` |
| 停止业务服务并取消自启 | `./scripts/manage.sh disable server` |
| 查看状态与日志 | `./scripts/manage.sh status`、`journalctl --user -u hotel-b-server.service -n 50` |

启用后确认服务为 `enabled`、`active`，且 `loginctl show-user "$(id -un)" -p Linger` 返回 `Linger=yes`。启用未登录自启可能需要管理员授权。自启不打开浏览器，进程异常退出约 3 秒后重启。

移动目录或换账号前先停服务并取消对应自启，迁移后重新启用。取消自启会保留账户的 `Linger` 设置。仅在其他服务不依赖它且原先未启用时，才用 `loginctl disable-linger "$(id -un)"` 关闭。
