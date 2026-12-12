"""J-Link RTT 连接区和目标参数。"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, QStringListModel, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QCompleter, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QWidget,
)

from serial_tool.config.schema import RttCfg
from serial_tool.ui.appearance import label, set_role

DEVICE_HISTORY_LIMIT = 20
DEVICE_HINT = "下拉选择最近使用的芯片。也可输入型号片段搜索，例如 54L15。"


def _recent_devices(names: list[str]) -> list[str]:
    devices: dict[str, str] = {}
    for value in names:
        name = value.strip() if isinstance(value, str) else ""
        if name and name.isprintable():
            devices.setdefault(name.casefold(), name)
        if len(devices) == DEVICE_HISTORY_LIMIT:
            break
    return list(devices.values())


class RttBar(QWidget):
    open_clicked = Signal()
    settings_changed = Signal()
    device_catalog_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._config = RttCfg()
        self._catalog_path: str | None = None
        self._catalog_devices: list[str] = []
        self._device_combo = QComboBox()
        self._device_combo.setEditable(True)
        self._device_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._device_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._device_combo.setMaxVisibleItems(9)
        self._device_combo.setMinimumWidth(180)
        self._device_combo.setMaximumWidth(360)
        self._device_combo.setAccessibleName("J-Link 目标芯片")
        self._device_combo.setToolTip(DEVICE_HINT)
        self.device = self._device_combo.lineEdit()
        self.device.setAccessibleName("J-Link 目标芯片")
        self.device.setPlaceholderText("输入型号或关键词")
        self.device.editingFinished.connect(self.settings_changed)
        self._completion_model = QStringListModel(self)
        self._completer = QCompleter(self._completion_model, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.setMaxVisibleItems(10)
        self._device_combo.setCompleter(self._completer)
        self._completer.popup().setAccessibleName("匹配芯片")
        self._completer.popup().setProperty("completionPopup", True)
        self._device_combo.textActivated.connect(self.remember_device)
        self._completer.activated[str].connect(self.remember_device)
        self._parameters = QPushButton("RTT 参数…")
        self._parameters.clicked.connect(self.show_parameters)
        self._status = label("● 未连接", "idle")
        self._connect = QPushButton("连接 RTT")
        self._connect.setMinimumWidth(104)
        self._connect.setProperty("role", "primary")
        self._connect.setToolTip("连接或断开 J-Link RTT（F5）")
        self._connect.clicked.connect(self.open_clicked)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        caption = QLabel("目标芯片")
        caption.setBuddy(self._device_combo)
        row.addWidget(caption)
        row.addWidget(self._device_combo, 1)
        row.addWidget(self._parameters)
        row.addStretch(1)
        row.addWidget(self._status)
        row.addWidget(self._connect)

    def apply_config(self, config: RttCfg) -> None:
        self._config = config
        self._set_device_history(_recent_devices(config.device_history), config.device)

    def config(self) -> RttCfg:
        return replace(self._config, device=self.device.text().strip())

    def remember_device(self, name: str) -> None:
        name = name.strip()
        if not name or not name.isprintable():
            return
        history = _recent_devices([name, *self._config.device_history])
        if history != self._config.device_history:
            self._set_device_history(history, name)
        elif self.device.text() != name:
            self._device_combo.setEditText(name)
        self.settings_changed.emit()

    def _set_device_history(self, devices: list[str], current: str) -> None:
        self._config = replace(self._config, device_history=devices)
        with QSignalBlocker(self._device_combo):
            self._device_combo.clear()
            self._device_combo.addItems(devices)
            self._device_combo.setCurrentIndex(self._device_combo.findText(current))
            self._device_combo.setEditText(current)
        self._update_device_completions()

    def load_device_catalog(self) -> None:
        path = self._config.dll_path.strip()
        if self._catalog_path == path:
            return
        self._catalog_path = path
        self._catalog_devices = []
        self._update_device_completions()
        self._device_combo.setToolTip("正在读取 J-Link 芯片目录…")
        self.device_catalog_requested.emit(path)

    def set_device_catalog(self, path: str, devices: list[str]) -> None:
        if self._catalog_path != path:
            return
        self._catalog_devices = devices
        self._update_device_completions()
        if not devices:
            self._catalog_path = None
            self._device_combo.setToolTip("芯片目录暂不可用。可手动输入或从历史记录中选择。")
            return
        self._device_combo.setToolTip(DEVICE_HINT)
        if self.device.hasFocus() and self.device.isModified() and self.device.text():
            self._completer.setCompletionPrefix(self.device.text())
            self._completer.complete()

    def _update_device_completions(self) -> None:
        history = self._config.device_history
        recent = {name.casefold() for name in history}
        devices = [name for name in self._catalog_devices if name.casefold() not in recent]
        self._completion_model.setStringList(history + devices)

    def set_open_state(self, opened: bool, *, connecting: bool = False, read_only: bool = False) -> None:
        if connecting:
            status, action = "● 连接中", "取消连接"
        elif opened:
            status = "● 仅接收" if read_only else "● 已连接"
            action = "断开 RTT"
        else:
            status, action = "● 未连接", "连接 RTT"
        self._status.setText(status)
        self._connect.setText(action)
        set_role(self._status, "online" if opened else "idle")
        set_role(self._connect, "danger" if opened else "primary")
        for widget in (self._device_combo, self._parameters):
            widget.setEnabled(not (opened or connecting))

    def show_parameters(self) -> None:
        dialog = _RttParameters(self.config(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._config = dialog.config()
            self.load_device_catalog()
            self.settings_changed.emit()
        dialog.deleteLater()


class _RttParameters(QDialog):
    def __init__(self, config: RttCfg, parent=None) -> None:
        super().__init__(parent)
        self._config = config
        self.setWindowTitle("J-Link RTT 参数")
        self.setMinimumWidth(440)
        self._interface = QComboBox()
        self._interface.addItems(("SWD", "JTAG"))
        self._interface.setCurrentIndex(max(0, self._interface.findText(config.interface)))
        self._speed = QSpinBox()
        self._speed.setRange(5, 50000)
        self._speed.setSuffix(" kHz")
        self._speed.setValue(config.speed_khz)
        self._serial = QLineEdit(config.probe_serial)
        self._serial.setPlaceholderText("仅接入一个探针时可留空")
        self._up = QSpinBox()
        self._up.setRange(0, 255)
        self._up.setValue(config.up_channel)
        self._down = QSpinBox()
        self._down.setRange(-1, 255)
        self._down.setSpecialValueText("仅接收")
        self._down.setValue(config.down_channel)
        self._address = QLineEdit(config.block_address)
        self._address.setPlaceholderText("留空自动查找，可填十六进制地址")
        self._dll = QLineEdit(config.dll_path)
        self._dll.setPlaceholderText("自动查找已安装的 J-Link 驱动")
        pick = QPushButton("浏览…")
        pick.clicked.connect(self._pick_dll)
        dll_row = QHBoxLayout()
        dll_row.addWidget(self._dll, 1)
        dll_row.addWidget(pick)

        layout = QFormLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(10)
        layout.addRow("探针序列号", self._serial)
        layout.addRow("目标接口", self._interface)
        layout.addRow("接口速度", self._speed)
        layout.addRow("接收通道（Up）", self._up)
        layout.addRow("发送通道（Down）", self._down)
        layout.addRow("RTT 控制块地址", self._address)
        layout.addRow("J-Link DLL", dll_row)
        buttons = QDialogButtonBox()
        buttons.addButton("确定", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _pick_dll(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 J-Link DLL", self._dll.text(), "J-Link DLL (*.dll)")
        if path:
            self._dll.setText(path)

    def config(self) -> RttCfg:
        return replace(
            self._config, interface=self._interface.currentText(), speed_khz=self._speed.value(),
            probe_serial=self._serial.text().strip(), dll_path=self._dll.text().strip(),
            up_channel=self._up.value(), down_channel=self._down.value(), block_address=self._address.text().strip(),
        )
