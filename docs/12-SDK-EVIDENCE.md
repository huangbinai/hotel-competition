# M8.12 · 配套 SDK 离线核对

**没有设备方配套归档时，`archive.missing` 是预期结果。** 工具只读本机指定的文件，不扫描目录、不下载、不安装、不解包落盘、不导入供应商模块、不启动示例或设备采样。所有结果均保留 `source_verified=false`、`runtime_verified=false`、`field_accepted=false` 和 `motion_authorized=false`。

## 一人操作

在仓库根目录执行。无参数可先看待补清单。下方环境变量仅代指已获授权、存放在仓库外本机磁盘的文件，使用时只提供手头已有的材料。不要将酒店资料、账号、凭据或设备记录传给工具。

```powershell
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py sdk
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py sdk --wheel "$env:AIMDK_WHEEL" --json
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py sdk --archive "$env:RK3588_ARCHIVE" --json
D:/esp/python.exe -X utf8 -B deploy/scripts/hotelctl.py sdk --archive "$env:RK3588_ARCHIVE" --wheel "$env:AIMDK_WHEEL" --wheel "$env:PROTOBUF_WHEEL" --json
```

也可用 `D:/esp/python.exe -I -B -S deploy/scripts/sdk_evidence.py` 配合同样的选项，独立检查仅依赖 Python 标准库。`--json` 输出 `hotel.sdk-evidence.v1` 到标准输出，仅含固定字段、判定、受限版本与标签、原因码和待补要求。工具不保存报告，不显示输入路径、目录前缀、任意包名、原始元数据或异常正文。

| 退出码 | 如何处理 |
|---|---|
| `0` | `static_complete=true`，环境包具有下表所列的静态证据，另附的 wheel 也未发现已检查的冲突。仍须核对交付来源、固件适配、运行时和现场安全状态 |
| `1` | 先看 `blockers`。缺环境包时可从 `requirements` 看所需材料，`wheels` 逐个报告独立候选。单独给 wheel、解释器或示例入口均不能补齐同一环境 |
| `2` | 参数、路径、读取范围或归档结构不符合要求，未生成可用报告。请核对本机原始交付物，必要时请设备方提供范围更小的配套包 |

## 如何看证据

对照 [A 的完整检查](../modules/module_a_nav/nanhu_nav/nanhu/navigation/hdu/ros.py) 和 [只读盘点](07-ROBOT-READINESS.md)。本项目的依赖门槛仅用于筛查，设备方还需提供适配具体整机软件版本的说明。

| 项目 | 检查方法与限制 |
|---|---|
| `archive` | 单个 `.tar`、`.tar.gz`、`.tgz` 或 `.zip`。只认同一路径前缀下 `bin/python3.X` 和 `lib/python3.X/site-packages/`，也识别 `lib64` 与 `dist-packages`。多个环境或版本冲突时保留缺项。嵌套 wheel 不代表已安装，可将原始 wheel 另作输入 |
| Python 与架构 | `python_path_version` 从路径取得，项目要求 3.10 及以上。`arm64_elf` 仅核对解释器开头 64 字节中的 64 位、小端和 AArch64 等 ELF 标志。仅有符号链接、文件名含 RK3588、ROS 包装文件或通用 wheel 都不足以证明存在该解释器。Linux 系统、真实解释器版本与板型另核 |
| `protobuf` | `METADATA` 的包名和版本必须与 `.dist-info` 目录对应。正式版须为 `6.31.x` 至 `7` 之前，`google/protobuf/__init__.py` 的静态版本声明也须一致。`protobuf.range` 或 `protobuf.source_missing_or_mismatch` 提示需另核版本。实际加载版本只能由授权的运行时核验 |
| `aimdk-proto` | 核对 `METADATA` 和 `RECORD` 所列 `aimdk/protocol/` 下的 `*_pb2.py`。仅从常见生成代码 `DESCRIPTOR = _descriptor_pool.Default().AddSerializedFile(...)` 的字节串中静态读取 `aimdk.protocol` 包和顶层消息名。两种消息必须分别出现。注释、普通字符串、其他包同名消息或缺少安装清单均不够。其他生成格式需设备方说明。未解析全部字段、校验签名或加载消息类型 |
| `wheels` | 最多两个 `.whl`，逐个核对包内 `WHEEL`、`METADATA` 及对应内容。通用 `py3-none-any` 仅表示声明可移植。常见 Linux ARM64 标签另与归档声明的 Python 小版本对照，识别 `abi3` 下限。`archive_version_mismatch` 或 `python_abi_mismatch` 提示版本冲突。系统动态库、依赖树、固件兼容性待设备方核实 |

版本输出只接受两至四段短数字及可选的固定后缀 `+local`。示例 `aimdk_proto-0.0.0+local-py3-none-any.whl` 可核对，`0.0.0+local` 无法唯一标识供应商构建，须另核交付记录和适配版本。文件名本身不作为版本证据。`binding.BmsStateChannel`、`binding.EmergencyStateChannel` 分别指电池和急停消息的静态证据不足。

**读取边界。** 每个输入文件及其归档成员声明的累计大小各限 1 GiB，最多 40,000 项。仅保留选定的协议、版本和解释器头部数据，单项最多 1 MiB，合计最多 24 MiB。ZIP 目录等单次读取最多 8 MiB，归档解析读取预算为每份 64 MiB。顺序压缩的 tar 可能需要在内存中流式跳过未选数据。跳过包内链接、不递归检查嵌套归档，拒收 URL、UNC 路径、链接输入、路径穿越和重复的选中成员。Windows 另拒绝映射网盘和重解析点。请只使用可信本机磁盘副本，工具无法证明文件来源或所有系统挂载点的性质。

## 交给设备方与现场的核对项

1. 核实整机软件版本、开发版身份、对应的 RK3588 环境、官方解释器入口、两种消息绑定和包的交付校验记录。DevKit 的开发容器位置不能直接用作 HDU 入口。
2. 按许可另核 ROS 2 Jazzy、`ROS_SUPER_CLIENT`、`rclpy`、`tf2_ros`、`RosMsgWrapper` 原生类型支持、实际加载的 protobuf 和两个完整消息描述符。不要替换系统 Python 或修改 HDU、MDU、ADU 配置。
3. 确认急停与报警默认字段的有效性规则。继续按 [机器人只读核查清单](07-ROBOT-READINESS.md) 分开核对双槽电池、急停、运控与同图连续定位。资料缺失时保持未知和本机阻断。现场授权、监护、实际停稳及运动验收均独立记录。
