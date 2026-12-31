# aibox

> YYYLLL嵌入式 · 源码 V5.0.0 · Python + PySide6 · Windows / Linux

aibox 汇集串口、蓝牙、网络、固件烧录、协议分析、开发板终端和工程计算。通过图形界面手动操作，或让有本机命令执行权限的 AI 使用 `aibox-cli`。无需模型 API。

## 安装与启动

首次使用可以按[源码运行步骤](#从源码运行与开发)启动。预编译包发布后可在 [Releases](https://github.com/YIKL-Study/aibox/releases) 下载并核对校验文件。下列文件名以 4.9.0 为例。

- **Windows 离线安装版**。运行 `aibox-Setup-4.9.0-Windows-x64.exe`，默认安装到 `%LOCALAPPDATA%\Programs\aibox`，可选桌面快捷方式和用户 PATH。安装包内置运行依赖、当前使用指南、示例和 4.9.0 aibox Skill，无需下载服务器。安装后在新终端运行 `aibox-cli --version`。
- **Windows 便携版**。完整解压 `aibox-4.9.0-Windows.zip`，双击 `aibox.exe`，或在解压目录执行 `.\aibox-cli.exe --help`。
- **Linux 便携版**。解压 `aibox-4.9.0-Linux.tar.gz`，进入 aibox 目录运行 `./aibox` 或 `./aibox-cli --help`。GUI 需要图形环境及 Qt 系统库。

安装版全局配置在 `%APPDATA%\aibox\config.json`，默认日志在 `%LOCALAPPDATA%\aibox\logs`。便携版与源码版沿用工作目录的 `config.json` 和 `logs`。工程的独立日志路径及显式 `--log-dir` 仍有效。换用安装版时请保留原便携目录，按需用工程菜单导入配置。覆盖安装或卸载前先关闭窗口，用 `aibox-cli session list` 查看会话并用 `session stop ID` 结束自己的会话。卸载保留用户配置和日志。

自定义安装路径且未加入 PATH 时，安装完成后即可从 `%APPDATA%\aibox\install.json` 读取 `cli_path`，无需先打开 GUI。多个窗口共享同一日志根目录时，额外窗口会使用独立子目录。用 `aibox-cli where` 核对 PID 和实际日志目录。

请保留与两个程序相邻的 `_internal`。使用硬件时仍需对应设备、驱动与权限。交叉编译、IDE、GDB 与外部调试服务器按工程需要另行准备。

## 让 AI 使用 aibox

3.5 统一使用 CLI，移除了 MCP 服务和 SDK。旧客户端的启动配置应停用。安装目录中的 [aibox Skill](.agents/skills/aibox/SKILL.md) 和 [AI 使用指南](docs/AI使用指南.md) 已更新。使用 Codex 时可把整个 `.agents/skills/aibox` 复制到用户的 `~/.codex/skills/aibox`，包括 references 子目录。安装程序不会覆盖 AI 客户端内已有的 Skill。

```powershell
aibox-cli diagnose environment
aibox-cli session tools
aibox-cli session tools task_start
aibox-cli session guide task
```

一般操作直接使用原命令。持续 BLE 通知、SSH 终端、GDB 调试、指定 GUI 进程和后台任务通过 `session start` 创建会话，再用 `session call ID 操作名` 调用。参数支持 `--args`、`--file` 和 `--stdin`。每个会话由本机独立进程持有，结束时运行 `session stop ID`。无需单独启动网络服务。示例与回包断言见 [AI 使用指南](docs/AI使用指南.md)。

## 常用入口

### 5.0.0 · Watch 变量读写与应用内更新

打开「AI 工作台 → STM32 → 现场调试 → Watch 变量」。选择与板上固件匹配的 ELF / AXF，连接已启动的 GDB Server，暂停后按名称读取变量。支持设置整数、布尔和常见浮点变量，写入前检查范围，写入后回读。整数和布尔变量可快捷写 0 或 1，当前值为 0 或 1 时可取反。CLI 可在同一会话中操作。详见[功能说明](docs/功能说明.md#watch-变量)。

Windows 在「关于 → 检查更新」检测到更新的正式版后，可直接下载安装包并查看进度。SHA-256 校验通过后，可打开安装向导或稍后安装。安装前请保存工作、关闭 aibox 窗口并结束 CLI 会话。详见[更新指南](docs/AI使用指南.md#在应用内下载安装包)。

### 4.9.0 · 更新检查与性能优化

在左下角「关于 → 检查更新」或运行 `aibox-cli update check`，查看公开正式版、发布时间、说明和下载入口。只在手动检查时查询更新，不自动下载或安装。优化串口终端、BLE、协议录制与时间线的空闲轮询，保留后台收发和终端滚动历史。详见[使用指南](docs/AI使用指南.md)。

从 5.0 起，更新查询失败时仍可点「前往 GitHub 下载页」。GitHub 返回限流等待时间或额度重置时间时，界面会显示相应提示。

### 4.8.0 · 通信协议分析

打开「工具中心 → 设备与协议 → 协议分析助手」，导入 HEX 或录制 JSONL，在本地分析帧头、长度、变化字段、字节序、通信校验和时间间隔。可编辑候选模板并逐帧验证。用[七帧示例](examples/protocol/measurements.txt)或[离线任务](examples/tasks/analyze-frames.json)试跑。

### 4.7.0 · USB HID 调试

打开「工具中心 → 设备与协议 → USB HID」，可枚举调试接口、按 VID / PID 和具体接口选择设备，预览并收发 HEX、读写 Feature Report。支持在同一接口发送后接收，以及在自动化任务中使用。先试[离线报告练习](examples/tasks/hid-reports.json)，再按[使用指南](docs/AI使用指南.md)配置设备。

### 4.6.0 · 固件版本与烧录记录

「工具中心 → 固件版本库」保存 BIN / Intel HEX 副本、文件时间、大小、SHA-256 和可用的 Git 提交号，支持按地址比较、按板卡查询历史、预检后确认重烧。ESP 烧录记录保留整组 BIN 和写入地址。只有读回校验通过的写入会更新板卡的最后成功记录，串口 Boot 单独显示传输结果。详见[操作指南](docs/AI使用指南.md)。

### 4.5.0 · 多设备任务联动

在「自动化 → 任务编辑与进度」里添加并行设备、定次循环、条件分支或异常记录，选中后点「编辑子步骤」。[离线练习](examples/tasks/flow-offline.json) 不需要设备。[双串口和 SCPI 电流验收](examples/tasks/multi-device.json) 展示如何等启动日志、测电流、超限后保存快照并停止，请先修改示例端口、地址和指令。

### 4.4.0 · 自定义设备面板

打开「串口 → 设备面板」试用[电机示例](examples/panels/motor.json)。可直接用表单添加仪表、曲线、指示灯、数值显示、滑块、数值输入框和按钮，也可导入 AI 生成的 JSON。默认只读，只有启用控制并点击发送才会写入主串口。

### 4.3.0 · 曲线测量与故障抓取

「串口 → 数据曲线」支持按主机时间绘图、滚轮缩放、双游标、阈值触发和 CSV 导出。用「开始抓取」记录 HardFault、ERROR、频繁重启或心跳超时前后的收发。CLI 可用 `plot` 量测日志，用 `capture replay` 重建故障现场。

### 4.2.0 · 烧录器参数、枚举和预检

在「烧录器 / 串口 Boot」点「枚举」选择完整 ID，按板卡设置目标芯片、SWD 频率、设备包和 BIN 基址。先用 `aibox-cli probes` 查看列表，用 `aibox-cli flash --firmware app.bin --check` 离线核对地址和文件摘要。改用 `--check-target` 会连接目标检查 Flash 范围，两种检查均不写入。

### 4.1.0 · 串口共享、占用和自动重连

1. 在「串口 → 数据收发」打开 COM3。在「双串口同屏」的 A 栏选 COM3，点「共享查看」。从这时起可以看到主连接的 RX 和 TX。B 栏可以同时独立打开 COM4。点「解除共享」后 COM3 照常工作。
2. 点「串口占用」查看本机各 aibox 窗口的端口、使用位置、状态、波特率、只读共享者和 PID。选中本窗口的记录可直接前往对应页面。命令行用 `aibox-cli where` 和 `aibox-cli ctrl status --pid PID` 查看。
3. 需要在拔插后恢复监听时，在「数据收发」勾选「自动重连」。只有能按 USB VID、PID 和序列号唯一识别的原设备才会重连，端口号可以变化。默认关闭，重连不会重发指令，也不会恢复定时发送、透传或烧录。详见[实操教程](docs/quickstart.md)。

### 其他常用操作

**外观与彩色数据**　右上角可选跟随系统、浅色或深色。左上角按钮可收起导航，按 Ctrl+K 搜索工具。「概览」显示主串口最近 60 秒的收发速率。打开「串口 → 数据收发」可切换「彩色数据」，查看字段、数值、单位和 HEX 分组。没有接设备时，可在「串口 → 数据曲线」点击「示例波形」，移动鼠标查看三路模拟电压。

**其他工作台**　网络、STM32、Linux、设备协议和自动化工具按操作区与结果区分组。带分隔条的区域可以拖动调整大小，结果区右上角提供换行和复制显示内容。HTTP 可切换摘要、正文原文、JSON、响应头和 HEX。时间线可点选事件查看完整数据。打开「工具中心 → CAN / DBC 离线工具」，选用 [示例日志](examples/can/capture.log) 和 [DBC 文件](examples/can/vehicle.dbc)，曲线信号填 `Vehicle.Speed` 后点击「加载日志」，可暂停并点选任意一帧。

**无板卡试跑**　打开「串口 → 虚拟设备」，直接试发 `AT` 或运行内置的 5 轮场景。支持从通用协议录制提取串口交互、编辑分包与延迟、模拟超时和断线，再用独立的任务检查回复。全部收发在应用内完成，无需虚拟 COM 驱动。详见 [虚拟串口设备与离线验收](docs/虚拟串口设备.md)。

在源码目录执行以下命令即可试发、运行示例和检查录制。输出请使用新文件名。

```powershell
python -m aibox simulate send examples/simulator/at.json --text AT --crlf
python -m aibox simulate run examples/simulator/at.json
python -m aibox simulate import examples/simulator/at.jsonl --channel lab/A --out uart.json
python -m aibox simulate run uart.json --task examples/simulator/check-at.json
```

**执行前检查**　自动化页的「预检任务」或 `python -m aibox task preflight 任务.json` 可检查已解析的任务和本地输入文件。生成板卡流程时，启动和版本默认匹配完整行，版本查询默认追加 CRLF。设备只输出片段时，请明确选择「包含」。已有独立任务未指定 `match` 时仍按包含匹配。

**4.0.2**　「检测芯片」和 `aibox-cli detect` 使用 pyOCD 附加模式，跳过工程用户脚本，不请求暂停、复位或在断开时恢复运行。检测和烧录都关闭了 pyOCD 自动解锁。若设备报告已锁定或读取保护状态失败，工具会停止操作。检测仍会连接目标，请留意芯片初始化对运行状态的影响。

**4.0.1**　打开「工具中心 → 固件工具 → 烧录器 / 串口 Boot」，点击「检测芯片」。日志会区分「未检测到烧录器」和「已检测到烧录器，但无法连接目标芯片」，并显示设备报告的型号。支持 DAPLink（CMSIS-DAP）、ST-Link V2/V3、J-Link（需 SEGGER 驱动）和 Picoprobe。芯片支持取决于 pyOCD 和本机设备包。原有工程、任务和 `--flasher daplink` 命令可继续使用。详见[烧录步骤](docs/quickstart.md#8-烧录按芯片和下载协议选入口)。

**4.0**　从「概览 → 共享连接」选择本机 CLI 会话，复用已连接的 BLE、SSH 或 GDB。解除绑定或关闭窗口后，CLI 仍持有设备。

**3.9**　用 `task compare` 对比任务报告。用 `diagnose monitor` 被动监测板卡串口日志，或用 `diagnose replay` 回放日志，统计重复启动、异常、掉线、静默和响应时间。

**3.8**　任务编辑器支持拖动编排与 JSON 双向编辑。用 `device workflow` 预览板卡编译、烧录、启动和版本验证任务。

**3.7**　设备档案可关联构建产物、烧录和启动验证参数。用 `device scan` 按 USB 标识查找板卡，再确认使用哪个端口。

**3.6**　概览新增 AI 协作面板，查看会话、串口归属与任务进度。用 `activity list` 查看操作，用 `activity export` 导出当前调试上下文。

概览支持常用工具、工程、最近使用和本窗口状态。按 Ctrl+K 搜索工具。STM32 与 Linux 工作台和单项工具复用同一窗口内的连接与配置。串口高级选项独立成页，筛选仅影响显示，日志仍保留原始记录。

## 我现在应该打开哪个工具

| 你想做的事 | 打开这里 | 一个例子 |
| --- | --- | --- |
| 和 AI 一起使用已连接的设备 | AI 工作台 → 共享连接 | 查看 `aibox-cli session call ID connections`，绑定目标后从窗口打开独立 SSH 终端，或复用蓝牙与 GDB。 |
| 看 MCU 日志、发 AT 指令或 HEX | 串口 → 数据收发 | 给模块发 `AT`，查它为什么没回复 |
| 没有板卡，想重现现场回复 | 串口 → 虚拟设备 | 导入 JSONL，核对请求和回复，用已有任务检查错误版本、分包或超时 |
| 对照两路串口收发 | 串口 → 双串口同屏 | A/B 可独立收发，也可只读共享主串口，两栏使用同一计时起点。 |
| 定位外部 IDE 输出的固件 | AI 工作台 → STM32 → 外部产物跟踪 | 选择 Keil/CubeIDE 输出目录，查看稳定产物的更新时间、大小和 SHA256，将所选文件带入烧录或 ELF 调试。 |
| 像 MobaXterm 一样操作开发板终端 | AI 工作台 → Linux → 串口终端 | 登录 Linux，使用 Tab、方向键、Ctrl+C、vi/top |
| 暂停后查看变量、写 0 或写 1 | AI 工作台 → STM32 → 现场调试 → Watch 变量 | 加载带调试符号的 AXF，修改 buf[3]，再核对回读值 |
| 通过网络管理 Linux 开发板 | AI 工作台 → Linux | SSH 登录、传程序、运行命令、跟随日志和采集系统信息 |
| 看温度、电压等数值怎样变化 | 串口 → 数据曲线 | 从 `temp=25.3` 提取温度并画曲线 |
| 连 BLE 传感器或无线模块 | 工具中心 → 设备与协议 → 蓝牙 BLE | 扫描、查看特征、读写数据、订阅通知 |
| 查网口、HTTP 或 MQTT 通信 | 网络 → TCP / UDP、HTTP 请求、MQTT 消息 | 测 TCP 回包，订阅设备遥测主题 |
| 读工业传感器寄存器 | 工具中心 → 设备与协议 → Modbus | 按设备手册读 RS485 温湿度寄存器 |
| 从样本推测帧结构 | 工具中心 → 设备与协议 → 协议分析助手 | 对比多帧数据，生成并验证可编辑的模板 |
| 看懂自定义二进制报文 | 工具中心 → 设备与协议 → 通用协议 | 把 `AA 55 ...` 解析成温度、状态和 CRC |
| 看 LoRaWAN 或 CAN 报文 | 工具中心 → 设备与协议 → LoRa / LoRaWAN、CAN / DBC 离线工具 | 解析已有报文、计算 LoRa 空中时间、用 DBC 还原信号 |
| 烧固件、处理 BIN/HEX | 工具中心 → 固件工具 → 烧录器 / 串口 Boot、ESP 烧录、固件文件 | 给 STM32/ESP 下载固件，比较新旧镜像 |
| 给小屏幕生成图片或字库 | 工具中心 → 显示资源 | PNG 转 RGB565 / LVGL，生成指定汉字字库 |
| 算电阻、定时器、走线等 | 工具中心 → 工程计算 | 算 PWM 分频、分压电阻、LDO 发热 |
| 反复执行一套板卡检查 | 自动化 → 任务编辑与进度 / 固件清单 / 逐台测试 | 烧录→查版本→断言结果→按序列号出报告 |

完整清单、术语和限制见 [功能说明](docs/功能说明.md)。其中 CAN 当前主要用于离线文件处理；RTT 需要外部服务器；SCPI 需要支持原始 TCP 命令的仪器。它们不是插上任意设备就能自动识别。

## 五分钟上手：看日志和登录开发板

1. 用 USB 转串口连接开发板，确认电平、接线和设备实际波特率。
2. 打开“串口 → 数据收发”，选择 `COM9` 或 `/dev/ttyUSB0` 等真实端口。常见设置为 115200、8N1，具体以板端为准。
3. 点击“打开”，观察启动日志；需要时发送文本/HEX。日志自动写入当前工作区，不必手动复制屏幕内容。
4. 要输入 Linux 命令，进入“AI 工作台 → Linux → 串口终端”，点击终端区域，按 Enter。两页共享同一个串口连接。
5. 新建工程，把连接、固件、协议模板等保存起来；不同板卡可建立设备档案，避免每次重填。

串口终端支持 ANSI/VT、颜色、中文、历史回滚和 vi/top 常见文本操作。SSH / SFTP 在独立的 Linux 工作台使用。串口窗口尺寸不会自动传给开发板，登录 Shell 后可用“复制板端尺寸命令”设置，详见 [终端说明](docs/功能说明.md#串口终端直接操作开发板)；SSH 终端会同步 PTY 窗口尺寸。

## 从源码运行与开发

需要 Python ≥ 3.10，建议 3.12。以下命令在对应版本源码根目录执行：

```bash
python -m venv .venv
```

Windows PowerShell 激活 `.venv\Scripts\Activate.ps1`；Linux 执行 `source .venv/bin/activate`。随后：

```bash
python -m pip install -e .
python -m aibox.ui
python -m aibox --help
```

需要 LVGL 字体转换时，再安装 Node.js 并执行 `npm ci --prefix tools/lvgl`。仅启动 GUI、读日志、数据计算不要求 Node。CLI 使用已安装环境的 `python -m aibox`，或该环境提供的 `aibox` 命令。

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
npm ci --prefix tools/lvgl
python -m PyInstaller build_exe.spec --noconfirm
```

Windows / Linux 分别原生构建，输出目录 `dist/aibox/`，其中包含 GUI、CLI 和共享的 `_internal`。运行 `python -m tools.check_bundle dist/aibox --output package-check.json` 验证成品，再用 `python -m tools.package_bundle dist/aibox` 生成压缩包及 SHA256。可显式运行 `程序 --self-check 输出.json` 做冻结包自检；普通启动不执行自检。图标母版为 `aibox/ui/app.png`，运行 `python tools/make_icon.py` 更新 ICO，之后重新打包生效。

### 从已验证的 Windows 便携包生成离线安装包

安装 Inno Setup 6.7 后，将 `ISCC` 指向 ISCC.exe，或使用自动发现的位置。在源码根目录运行以下命令，选择空的输出目录以免覆盖已有文件。

```powershell
python -m tools.check_bundle dist/aibox --output package-check.json
python -m tools.package_bundle dist/aibox --output artifacts
python -m tools.build_installer artifacts/aibox-5.0.0-Windows.zip --output artifacts
python -m tools.check_installer artifacts/aibox-Setup-5.0.0-Windows-x64.exe --output artifacts/installer-check.json
```

最后一条命令在临时目录验证安装、覆盖安装、成品运行、卸载和数据保留，跳过快捷方式、注册表登记与 PATH 写入。构建工具与编译环境不随安装包分发。

## 文档、示例与验证范围

- [功能说明与入门顺序](docs/功能说明.md)：每个功能的用途、场景、需要的设备和当前限制。
- [实操教程与 HEX 0x05 排障](docs/quickstart.md)：HTTP 本地练习、BLE/LoRa/协议等点击步骤，以及烧录协议与 HEX 记录类型的区别。
- [AI 接入指南](docs/AI使用指南.md)：安装 skill、CLI 配置、发现工具、命令桥和调试闭环。
- [虚拟串口设备与离线验收](docs/虚拟串口设备.md)介绍如何模拟串口应答、注入故障和验证任务。
- [任务示例](examples/tasks/) · [协议模板](examples/protocol/) · [CAN 示例](examples/can/) · [逐台测试](examples/production/)：需要真实设备的示例应先替换端口、地址、UUID 和固件路径。

自动化测试覆盖标准向量、本地服务、Linux PTY、模拟串口与驱动阻塞、GUI 生命周期及 CLI 会话。实际开发板、探头、BLE/LoRa 链路和仪器仍需按型号实测。

代码按 `aibox/core`（共享逻辑）、`aibox/ui`（界面）、`aibox/cli`（命令行）、`aibox/cli/session.py`（本地会话）、`aibox/flash`（烧录后端）组织。没有内置模型 API。

## License

MIT
