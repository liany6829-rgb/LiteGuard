import os
import socket
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from config import APP_NAME
from ui.main_window import MainWindow
from ui.theme import DARK_STYLESHEET


def acquire_single_instance(port: int = 58742, retries: int = 1):
    """防止重复启动多个实例；支持提权重启时短暂等待旧实例释放端口"""
    for attempt in range(max(1, retries)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            sock.listen(1)
            return sock
        except OSError:
            try:
                sock.close()
            except Exception:
                pass
            if attempt + 1 < retries:
                time.sleep(0.25)
    return None


def _install_exception_hook() -> None:
    """记录未捕获异常到本地日志，避免 pythonw.exe 静默吞错导致按钮无反应难排查"""
    log_dir = Path(os.environ.get("LOCALAPPDATA", ".")) / "LiteGuard"
    log_path = log_dir / "error.log"

    def _handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        try:
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"\n[{stamp}] Unhandled exception:\n{tb_text}\n")
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = _handle_exception


def main() -> int:
    _install_exception_hook()
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(DARK_STYLESHEET)

    is_elevated_handoff = "--elevated" in sys.argv
    allow_multi = "--allow-multi" in sys.argv
    lock_sock = None if allow_multi else acquire_single_instance(retries=18 if is_elevated_handoff else 1)
    if (not allow_multi) and lock_sock is None:
        QMessageBox.information(
            None,
            APP_NAME,
            "轻盾管家已在后台运行！请查看桌面悬浮加速球或右下角系统托盘图标。",
        )
        return 0

    def _release_lock() -> None:
        nonlocal lock_sock
        if lock_sock is not None:
            try:
                lock_sock.close()
            except Exception:
                pass
            lock_sock = None

    win = MainWindow(release_lock_cb=_release_lock)
    win.show()
    exit_code = app.exec()
    _release_lock()
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
