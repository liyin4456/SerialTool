"""调试工作台的浅色、深色配色和通用样式。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QWidget


@dataclass(frozen=True)
class Theme:
    canvas: str
    surface: str
    console: str
    subtle: str
    border: str
    text: str
    muted: str
    disabled: str
    accent: str
    accent_hover: str
    focus: str
    active: str
    success: str
    danger: str
    run_row: str
    ok_row: str
    fail_row: str
    tx: str
    rx: str


LIGHT = Theme(
    canvas="#EAF0F7", surface="#FFFFFF", console="#F8FAFD", subtle="#F1F5FA",
    border="#CBD7E5", text="#17263A", muted="#475B72", disabled="#65758A",
    accent="#2158B9", accent_hover="#18489F", focus="#2C66C8", active="#E1ECFE",
    success="#166E4F", danger="#A53142",
    run_row="#FFF1C2", ok_row="#E4F4E9", fail_row="#FBE4E7",
    tx="#365F9A", rx="#16664C",
)
DARK = Theme(
    canvas="#0F1622", surface="#1A2535", console="#121C2A", subtle="#202D40",
    border="#384A62", text="#E7EFF9", muted="#B0C0D5", disabled="#8A9AB0",
    accent="#255ABB", accent_hover="#2A65CB", focus="#8EBBFF", active="#243D62",
    success="#83DFB5", danger="#FFAAB6",
    run_row="#493B23", ok_row="#1D4038", fail_row="#482C38",
    tx="#A0C5FF", rx="#8DE3BB",
)


def apply_theme(mode: str, *, previous: Theme | None = None) -> Theme:
    app = QApplication.instance()
    dark = mode == "dark" or (
        mode == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    )
    theme = DARK if dark else LIGHT
    if theme is previous:
        return theme
    palette = QPalette()
    role = QPalette.ColorRole
    for key, color in {
        role.Window: theme.canvas,
        role.WindowText: theme.text,
        role.Base: theme.surface,
        role.AlternateBase: theme.subtle,
        role.Text: theme.text,
        role.PlaceholderText: theme.muted,
        role.Button: theme.surface,
        role.ButtonText: theme.text,
        role.Light: theme.subtle,
        role.Midlight: theme.subtle,
        role.Mid: theme.border,
        role.Dark: theme.border,
        role.Shadow: theme.canvas,
        role.Highlight: theme.accent,
        role.Accent: theme.accent,
        role.HighlightedText: "#FFFFFF",
        role.Link: theme.focus,
        role.ToolTipBase: theme.surface,
        role.ToolTipText: theme.text,
    }.items():
        palette.setColor(key, QColor(color))
    for key in (role.WindowText, role.Text, role.ButtonText, role.PlaceholderText):
        palette.setColor(QPalette.ColorGroup.Disabled, key, QColor(theme.disabled))
    app.setPalette(palette)
    app.setStyleSheet(_stylesheet(theme))
    return theme


def label(text: str, role: str) -> QLabel:
    widget = QLabel(text)
    widget.setProperty("role", role)
    return widget


def set_role(widget: QWidget, role: str) -> None:
    if widget.property("role") != role:
        widget.setProperty("role", role)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def _stylesheet(t: Theme) -> str:
    resources = Path(__file__).resolve().parent.parent / "resources"
    mode = "dark" if t is DARK else "light"
    chevron = (resources / f"chevron-{mode}.png").as_posix()
    disabled_chevron = (resources / f"chevron-{mode}-disabled.png").as_posix()
    return f"""
        QMainWindow {{ background: {t.canvas}; }}
        QDialog {{ background: {t.surface}; }}
        QMenuBar, QMenu, QStatusBar {{
            background: {t.surface};
            color: {t.text};
        }}
        QMenuBar::item {{ padding: 5px 10px; }}
        QMenu {{ border: 1px solid {t.border}; padding: 4px; }}
        QMenu::item {{ padding: 5px 27px 5px 24px; border-radius: 3px; }}
        QMenuBar::item:selected {{
            background: {t.active};
            color: {t.text};
        }}
        QMenu::item:selected:enabled {{ background: {t.accent}; color: white; }}
        QMenu::item:disabled {{ color: {t.disabled}; }}
        QToolTip {{ color: {t.text}; background: {t.surface}; border: 1px solid {t.border}; }}
        QStatusBar {{ border-top: 1px solid {t.border}; }}
        QStatusBar::item {{ border: 0; }}
        QFrame[panel="true"] {{
            background: {t.surface};
            border: 1px solid {t.border};
            border-radius: 8px;
        }}
        QLabel[role="heading"] {{ font-size: 11pt; font-weight: bold; }}
        QLabel[role="muted"], QLabel[role="idle"] {{ color: {t.muted}; }}
        QLabel[role="online"] {{ color: {t.success}; font-weight: bold; }}
        QLabel[role="warning"] {{ color: {t.danger}; }}
        QPushButton {{
            background: {t.surface};
            color: {t.text};
            border: 1px solid {t.border};
            border-radius: 5px;
            padding: 5px 10px;
        }}
        QPushButton:hover, QPushButton:checked {{ background: {t.active}; }}
        QPushButton:focus, QLineEdit:focus, QPlainTextEdit:focus,
        QComboBox:focus, QSpinBox:focus {{ border-color: {t.focus}; }}
        QPushButton:disabled {{
            background: {t.subtle};
            color: {t.disabled};
        }}
        QPushButton[role="primary"]:enabled {{
            background: {t.accent};
            border-color: {t.accent};
            color: white;
            font-weight: bold;
        }}
        QPushButton[role="primary"]:hover {{ background: {t.accent_hover}; }}
        QPushButton[role="primary"]:focus {{ border-color: {t.focus}; }}
        QPushButton[role="danger"]:enabled {{ color: {t.danger}; }}
        QPushButton[compact="true"] {{ padding: 1px 5px; }}
        QPushButton::menu-indicator {{
            image: url("{chevron}");
            subcontrol-origin: padding;
            subcontrol-position: right center;
            right: 7px;
            width: 12px;
            height: 8px;
        }}
        QPushButton::menu-indicator:disabled {{ image: url("{disabled_chevron}"); }}
        QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{
            background: {t.surface};
            border: 1px solid {t.border};
            border-radius: 5px;
        }}
        QLineEdit, QComboBox, QSpinBox {{ padding: 4px 5px; }}
        QComboBox {{
            color: {t.text};
            padding: 4px 34px 4px 8px;
            combobox-popup: 0;
        }}
        QComboBox:disabled {{ color: {t.disabled}; }}
        QComboBox QLineEdit {{ background: transparent; border: 0; padding: 0; }}
        QComboBox::drop-down {{
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 29px;
            background: {t.subtle};
            border-left: 1px solid {t.border};
            border-top-right-radius: 4px;
            border-bottom-right-radius: 4px;
        }}
        QComboBox::drop-down:hover, QComboBox::drop-down:on {{ background: {t.active}; }}
        QComboBox::down-arrow {{ image: url("{chevron}"); width: 12px; height: 8px; }}
        QComboBox::down-arrow:disabled {{ image: url("{disabled_chevron}"); }}
        QComboBox QAbstractItemView, QAbstractItemView[completionPopup="true"] {{
            background: {t.surface};
            color: {t.text};
            border: 1px solid {t.border};
            selection-background-color: {t.accent};
            selection-color: white;
            outline: 0;
        }}
        QComboBox QAbstractItemView::item, QAbstractItemView[completionPopup="true"]::item {{
            padding: 4px 7px;
            min-height: 18px;
        }}
        QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{
            background: {t.subtle};
        }}
        QPlainTextEdit[console="true"] {{ background: {t.console}; padding: 3px; }}
        QCheckBox::indicator:unchecked, QTableView::indicator:unchecked {{
            background: {t.surface};
            border: 1px solid {t.disabled};
            border-radius: 2px;
        }}
        QSplitter::handle {{ background: {t.canvas}; }}
        QSplitter::handle:hover {{ background: {t.border}; }}
        QTableView {{
            border: 1px solid {t.border};
            gridline-color: {t.border};
        }}
        QFrame[commandGrid="true"] {{ background: {t.surface}; border: 1px solid {t.border}; }}
        QTableView[commandGridPart="true"] {{ border: 0; }}
        QWidget[commandGridDivider="true"] {{ background: {t.border}; }}
        QHeaderView::section {{
            background: {t.subtle};
            color: {t.muted};
            border: 0;
            border-right: 1px solid {t.border};
            border-bottom: 1px solid {t.border};
            padding: 4px 5px;
            font-weight: bold;
        }}
    """
