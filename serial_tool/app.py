"""程序入口：装配 QApplication 与主窗口。

运行方式：
    python -m serial_tool.app
    python serial_tool/app.py
"""
from __future__ import annotations

import sys
from multiprocessing import freeze_support
from pathlib import Path


def _bootstrap_path() -> Path:
    """确定运行基目录（data/config.json 等相对它存放）：

    - 打包后（exe）：exe 所在目录——数据固定在 ``<exe旁>\\data\\``，便携可备份；
    - 开发运行：工程根目录。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    root = Path(__file__).resolve().parent.parent
    if not __package__ and str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return root


def main() -> int:
    root = _bootstrap_path()
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication

    import serial_tool
    from serial_tool.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("SerialTool")
    app.setOrganizationName("SerialTool")
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 9)
    app.setFont(font)

    icon_path = Path(serial_tool.__file__).resolve().parent / "resources" / "app.ico"
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))

    window = MainWindow(root)
    window.show()
    return app.exec()


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
