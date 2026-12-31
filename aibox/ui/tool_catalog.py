"""Navigation routes describe views only; opening a route never runs a device action."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Route:
    key: str
    root: str
    title: str
    section: str
    group: str = ''
    panel: str = ''
    keywords: str = ''


ROUTES = [
    Route('serial','serial','数据收发','serial',keywords='UART COM tty HEX 发送 接收 筛选 过滤 屏蔽 串口占用 自动重连'),
    Route('dual_serial','dual_serial','双串口同屏','serial',keywords='UART COM tty 并排 同屏 双路 共享 只读 监听'),
    Route('plot','plot','数据曲线','serial',keywords='波形 数值 绘图 游标 触发 抓取 故障 HardFault 心跳 CSV'),
    Route('panel','panel','设备面板','serial',keywords='自定义 设备控制面板 上位机 电机 滑块 仪表 JSON'),
    Route('forward','forward','网络透传','serial',keywords='串口 TCP UDP 虚拟机 AI 双向转发'),
    Route('serial_options','serial_options','高级选项','serial',keywords='数据位 停止位 校验 定时 快捷 历史 字号 DTR RTS'),
    Route('simulator','simulator','虚拟设备','serial',keywords='虚拟串口 模拟器 UART simulator 离线 录制 回包 延迟 分包 超时 断线'),
    Route('network','network','TCP / UDP','network',keywords='客户端 服务器 socket 收发'),
    Route('iot','iot','HTTP / MQTT','network',keywords='请求 订阅 发布 TLS'),
    Route('http','iot','HTTP 请求','network',panel='http',keywords='GET POST PUT DELETE 上传'),
    Route('mqtt','iot','MQTT 消息','network',panel='mqtt',keywords='主题 订阅 发布 QoS TLS'),
    Route('scpi','debug','SCPI 仪器','network',panel='scpi',keywords='仪表 IDN 测量'),
    Route('netdiag','stm32','连接诊断','network',panel='network',keywords='网卡 路由 DNS TCP 连通性'),
    Route('connections','connections','共享连接','ai','共享连接',keywords='CLI 会话 设备 绑定 归属 蓝牙 BLE SSH GDB'),
    Route('stm32','stm32','STM32 工作台','ai','STM32','build',keywords='AI MCU 一站式'),
    Route('stm32_target','devices','工程与目标','ai','STM32',keywords='板卡 芯片 设备 配置'),
    Route('stm32_build','stm32','编译','ai','STM32','build',keywords='CMake Make Ninja CubeIDE Keil'),
    Route('stm32_artifacts','stm32','外部产物跟踪','ai','STM32','artifacts',keywords='编译目录 BIN HEX ELF AXF 哈希 Keil CubeIDE'),
    Route('stm32_flash','flash','烧录','ai','STM32',keywords='下载 探头 Boot 固件'),
    Route('stm32_serial','serial','启动与验证','ai','STM32',keywords='串口 日志 指令'),
    Route('stm32_gdb','stm32','现场调试','ai','STM32','gdb',keywords='GDB Keil Watch 变量监视 读写变量 断点 单步 寄存器 内存 调用栈'),
    Route('stm32_fault','stm32','故障分析','ai','STM32','crash',keywords='ELF HardFault PC LR 地址 源码'),
    Route('stm32_rtt','debug','RTT 日志','ai','STM32','rtt',keywords='JLink OpenOCD 调试日志'),
    Route('stm32_task','automation','任务与结果','ai','STM32',keywords='步骤 验证 断言 报告'),
    Route('stm32_snapshot','stm32','调试快照','ai','STM32','snapshot',keywords='上下文 哈希 证据'),
    Route('stm32_reports','reports','历史报告','ai','STM32',keywords='运行记录 JSON HTML'),
    Route('linux','linux','Linux 工作台','ai','Linux','terminal',keywords='SSH SFTP AI 开发板 虚拟机'),
    Route('linux_terminal','linux','SSH 终端','ai','Linux','terminal',keywords='SSH Shell ANSI VT'),
    Route('terminal','terminal','串口终端','ai','Linux',keywords='UART COM tty Shell ANSI VT Tab Ctrl+C 控制台'),
    Route('linux_connection','linux','连接与目标','ai','Linux','connection',keywords='SSH 密码 私钥 指纹'),
    Route('linux_files','linux','文件传输','ai','Linux','files',keywords='SFTP 上传 下载 权限'),
    Route('linux_command','linux','部署与执行','ai','Linux','command',keywords='命令 stdout stderr 退出码'),
    Route('linux_logs','linux','日志查看','ai','Linux','logs',keywords='跟随 内核 服务'),
    Route('linux_diagnostics','linux','系统诊断','ai','Linux','diagnostics',keywords='远端 CPU 内存 磁盘 网络'),
    Route('linux_task','automation','任务与结果','ai','Linux',keywords='部署 步骤 验证'),
    Route('linux_reports','reports','历史报告','ai','Linux',keywords='运行记录 JSON HTML'),
    Route('build','stm32','固件编译','tools','固件工具','build',keywords='CMake Make Ninja PlatformIO Keil CubeIDE'),
    Route('artifacts','stm32','外部产物跟踪','tools','固件工具','artifacts',keywords='目录监视 编译 BIN HEX ELF AXF 哈希 Keil CubeIDE'),
    Route('flash','flash','烧录器 / 串口 Boot','tools','固件工具',
          keywords='烧录 探头 pyOCD DAPLink CMSIS-DAP ST-Link STLink J-Link JLink Picoprobe XMODEM YMODEM'),
    Route('esp','esp','ESP 烧录','tools','固件工具',keywords='ESP32 ESP8266 esptool'),
    Route('library','library','固件版本库','tools','固件工具',keywords='烧录历史 版本 比较 重烧 Git SHA256 BIN HEX 板卡'),
    Route('firmware','firmware','固件文件','tools','固件工具',keywords='BIN HEX 转换 合并 裁剪 填充 比较'),
    Route('gdb','stm32','GDB 调试','tools','MCU 调试','gdb',keywords='Keil Watch 变量监视 读写变量 AXF ELF 断点 单步 寄存器 内存'),
    Route('fault','stm32','ELF / HardFault','tools','MCU 调试','crash',keywords='故障 地址定位 PC LR 源码'),
    Route('rtt','debug','RTT 日志','tools','MCU 调试','rtt',keywords='JLink OpenOCD'),
    Route('itm','debug','ITM 数据解析','tools','MCU 调试','itm',keywords='SWO 离线 原始数据'),
    Route('debug','debug','RTT / ITM / SCPI','tools','MCU 调试',keywords='兼容入口 调试接口'),
    Route('modbus','modbus','Modbus','tools','设备与协议',keywords='RTU TCP 寄存器'),
    Route('hid','hid','USB HID','tools','设备与协议',keywords='接口 调试 VID PID Report ID Feature 输入 输出 收发 HEX'),
    Route('ble','ble','蓝牙 BLE','tools','设备与协议',keywords='GATT 通知 扫描 读写'),
    Route('lora','lora','LoRa / LoRaWAN','tools','设备与协议',keywords='解码 组帧 空中时间 串口模块'),
    Route('can','can','CAN / DBC 离线工具','tools','设备与协议',keywords='CAN FD J1939 回放 信号'),
    Route('analysis','analysis','协议分析助手','tools','设备与协议',keywords='自动分析 帧长 帧头 样本 校验 CRC 字段 大小端 录制 JSONL HEX'),
    Route('protocol','protocol','通用协议','tools','设备与协议',keywords='组帧 字段 校验 录制 回放'),
    Route('data','data','数据转换与校验','tools','数据解析与校验',keywords='进制 大小端 浮点 CRC SUM XOR 哈希'),
    Route('codec','codec','Matter TLV / CBOR','tools','数据解析与校验',keywords='离线 解码 编码'),
    Route('calc','calc','工程计算','tools','工程计算',keywords='PWM ADC 电路 波特率 电源 电池 续航'),
    Route('resources','resources','显示资源','tools','显示资源',keywords='图片 字库 RGB565 LVGL 颜色'),
    Route('automation','automation','任务编辑与进度','automation',keywords='步骤 取消 断言 模板'),
    Route('production','production','固件清单 / 逐台测试','automation',keywords='批次 序列号 测试'),
    Route('timeline','timeline','统一时间线','automation',keywords='事件 检索 证据'),
    Route('reports','reports','历史报告','automation',keywords='JSON HTML 运行结果 固件回归 基线 对比'),
    Route('diagnostics','diagnostics','工具健康与自检','diagnostics',keywords='本机 依赖 队列 稳定性 板卡 长稳 监测 回放 重启 掉线 静默'),
    Route('snapshot','stm32','调试快照','diagnostics',panel='snapshot',keywords='上下文 日志 哈希 报告'),
    Route('settings','settings','设置','settings',keywords='告警 帧解析 日志清理'),
    Route('devices','devices','设备档案','project',keywords='工程 板卡 配置'),
]
CATALOG = {r.key:r for r in ROUTES}
SECTIONS = {'home':'概览','ai':'AI 工作台','serial':'串口','network':'网络','tools':'工具中心','automation':'自动化',
            'diagnostics':'诊断与报告','settings':'设置','project':'工程与设备'}
DEFAULT_FAVORITES = ['serial','forward','stm32','linux','flash','automation']


def canonical_route(key):
    # Migrate V3.4 favorites, recent views and direct links to the Linux workspace.
    return 'terminal' if key == 'stm32_terminal' else key


def section_routes(section, target='STM32', group=''):
    if section == 'ai':
        return [r for r in ROUTES if r.section=='ai' and r.group==target and r.key not in ('stm32','linux')]
    if section == 'tools':
        return [r for r in ROUTES if r.section=='tools' and r.group==group and r.key!='debug']
    if section == 'network':
        return [CATALOG[k] for k in ('network','http','mqtt','scpi','netdiag')]
    if section == 'diagnostics':
        return [CATALOG[k] for k in ('diagnostics','snapshot','reports')]
    return [r for r in ROUTES if r.section==section]


def search(query):
    tokens = query.casefold().split()
    return [r for r in ROUTES if r.key!='debug' and all(t in ' '.join((r.title,r.group,SECTIONS[r.section],r.key,r.keywords)).casefold() for t in tokens)]
