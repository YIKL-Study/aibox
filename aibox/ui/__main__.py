"""UI 启动入口：python -m aibox.ui 打开串口调试主窗口（T6-2 收尾）"""
import sys

from PySide6.QtWidgets import QApplication

from aibox.core.alert import AlertEngine
from aibox.core.config import ConfigStore
from aibox.core.log_writer import LogWriter
from aibox.ui.main_window import MainWindow

# 配置与日志目录（与 CLI read 默认目录一致，保证 AI 读到同一份数据）
from aibox.core.app_paths import default_logs, default_config

CONFIG_PATH = default_config()
LOG_DIR = default_logs()


def run():
    """创建主窗口并进入事件循环。

    - 启动时加载持久化的告警规则（AC-015）
    - 创建 LogWriter：串口数据落盘到 logs/（AC-014，AI 读取的数据根基）
    - 单文件 5MB 固定轮转（批6：清理不在界面配置）
    - 批20：启动时写运行时发现信息（%APPDATA%/aibox/runtime.json），
      退出时清除——AI 读它即可定位工具与日志目录，无需依赖 cwd
    """
    import sys as _sys
    from pathlib import Path as _Path

    from aibox.core.runtime_info import clear_runtime, write_install, write_runtime

    app = QApplication(_sys.argv)
    app.setApplicationName("aibox")
    app.setApplicationDisplayName("aibox")
    from PySide6.QtGui import QIcon

    from aibox.ui.main_window import APP_ICON_PATH

    if APP_ICON_PATH.exists():  # 批10：应用级图标（任务栏/进程图标）
        app.setWindowIcon(QIcon(str(APP_ICON_PATH)))
    store = ConfigStore(CONFIG_PATH)  # 存储句柄：MainWindow 关闭时经它保存/启动时恢复 UI 设置
    cfg = store.load()
    alert = AlertEngine(rules=cfg.get("alert_rules", []))  # 持久化规则（AC-015）
    writer = LogWriter(LOG_DIR)  # 默认 5MB 单文件轮转
    writer.reserve_window()
    # 批20 运行时发现：安装目录 = 源码项目根（ui/__main__ 上两级）或 exe 所在目录
    if getattr(_sys, "frozen", False):
        install_dir = _Path(_sys.executable).parent
    else:
        install_dir = _Path(__file__).resolve().parent.parent.parent
    try:
        write_runtime(writer.log_dir, install_dir=install_dir,
                      port=None, baud=None, connected=False)
        if getattr(_sys, "frozen", False):  # 批23.5：exe 每次启动登记最新路径（挪位置自动刷新）
            cli = install_dir / ('aibox-cli.exe' if _sys.platform == 'win32' else 'aibox-cli')
            write_install(_sys.executable, writer.log_dir, cli_path=cli if cli.is_file() else None)
    except OSError:
        pass  # 发现文件写失败不影响主功能
    win = MainWindow(writer=writer, alert=alert, cfg=store)  # cfg：关闭保存/启动恢复 UI 设置
    win.show()
    win._start_bridge()  # 批22：AI 命令桥（GUI 存活期间 CLI send 自动经此代发）
    code = app.exec()
    win.data_page.shutdown()
    win.firmware_page.shutdown()
    win.calculators_page.shutdown()
    win.modbus_page.shutdown()
    win.esp_page.shutdown()
    win.network_tools_page.shutdown()
    win.resources_page.shutdown()
    win.shared_connections.shutdown()
    win.library_page.shutdown()
    win.hid_page.shutdown()
    win.ble_page.shutdown()
    win.lora_page.shutdown()
    win.can_page.shutdown()
    win.analysis_page.shutdown()
    win.protocol_page.shutdown()
    win.codec_page.shutdown()
    win.debug_page.shutdown()
    win.production_page.shutdown()
    win.diagnostics_page.shutdown()
    win.terminal_page.shutdown()
    win.dual_serial_page.shutdown()
    win.simulator_page.shutdown()
    win.stm32_page.shutdown()
    win.linux_page.shutdown()
    win.forward_page.shutdown()
    win.reports_page.shutdown()
    win.toolbox.shutdown()
    win.devices_page.shutdown()
    win.automation_page.shutdown()
    win.timeline_page.shutdown()
    win.shutdown()
    win.close_workspace_resources()
    writer.close()
    clear_runtime()  # 批20：正常退出清除发现文件
    return code


if __name__ == "__main__":
    sys.exit(run())
