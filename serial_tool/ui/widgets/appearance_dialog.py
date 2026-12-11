"""工作区与日志外观设置。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QSpinBox,
)

from serial_tool.config.schema import AppearanceCfg

THEMES = (("跟随系统", "system"), ("浅色", "light"), ("深色", "dark"))
LAYOUTS = (("左右分栏", "split"), ("上下分栏", "stacked"), ("收发专注", "console"))


class AppearanceDialog(QDialog):
    def __init__(self, appearance: AppearanceCfg, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("界面设置")
        self.setMinimumWidth(380)

        self._theme = QComboBox()
        for text, value in THEMES:
            self._theme.addItem(text, value)
        self._layout = QComboBox()
        for text, value in LAYOUTS:
            self._layout.addItem(text, value)
        self._layout.setToolTip("收发专注布局隐藏命令表，可随时切回分栏。")
        self._font_size = QSpinBox()
        self._font_size.setRange(8, 24)
        self._font_size.setSuffix(" pt")
        self._wrap = QCheckBox("长行自动换行")
        self._follow = QCheckBox("自动滚动到最新记录")

        buttons = QDialogButtonBox()
        buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        reset = buttons.addButton("恢复默认", QDialogButtonBox.ButtonRole.ResetRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        reset.clicked.connect(lambda: self._set_values(AppearanceCfg()))

        form = QFormLayout(self)
        form.setContentsMargins(18, 18, 18, 18)
        form.setSpacing(10)
        form.addRow("主题", self._theme)
        form.addRow("工作区布局", self._layout)
        form.addRow("收发字体大小", self._font_size)
        form.addRow("收发记录", self._wrap)
        form.addRow("", self._follow)
        form.addRow(buttons)
        self._set_values(appearance)

    def _set_values(self, appearance: AppearanceCfg) -> None:
        self._theme.setCurrentIndex(max(0, self._theme.findData(appearance.theme)))
        self._layout.setCurrentIndex(max(0, self._layout.findData(appearance.layout)))
        self._font_size.setValue(appearance.console_font_size)
        self._wrap.setChecked(appearance.wrap_lines)
        self._follow.setChecked(appearance.auto_scroll)

    def values(self) -> AppearanceCfg:
        return AppearanceCfg(
            theme=self._theme.currentData(),
            layout=self._layout.currentData(),
            console_font_size=self._font_size.value(),
            wrap_lines=self._wrap.isChecked(),
            auto_scroll=self._follow.isChecked(),
        )
