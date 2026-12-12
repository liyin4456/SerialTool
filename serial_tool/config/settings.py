"""config.json / commands.json 读写、版本迁移、坏文件备份（G1/G2）。

- 配置损坏：备份为 ``<name>.corrupt-<时间戳>`` 后使用默认值，不丢弃用户数据；
- 旧版本：按 ``migrate`` 链逐级升级，不许直接丢弃；
- 命令表：编辑即存 + 退出保存双保险由 UI 负责调用本模块。
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import json
from dataclasses import fields
from pathlib import Path

from serial_tool.config.schema import (
    CONFIG_VERSION,
    AppearanceCfg,
    AppSettings,
    DisplayCfg,
    PageData,
    RowData,
    RttCfg,
    SendCfg,
    SerialCfg,
    WindowCfg,
)

__all__ = ["SettingsStore", "default_pages"]


def default_pages() -> list[PageData]:
    """默认命令表：一页空白。"""
    return [PageData()]


class SettingsStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "config.json"
        self.commands_path = self.data_dir / "commands.json"

    # -- 公共接口 ---------------------------------------------------------

    def load_settings(self) -> AppSettings:
        raw = self._read_json(self.config_path)
        if raw is None:
            return AppSettings()
        raw = self._migrate_config(raw)
        return self._dict_to_settings(raw)

    def save_settings(self, settings: AppSettings) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._write_json(self.config_path, settings.to_dict())

    def load_commands(self) -> list[PageData]:
        raw = self._read_json(self.commands_path)
        if raw is None:
            return default_pages()
        raw = self._migrate_commands(raw)
        pages = [self._dict_to_page(p) for p in raw.get("pages", [])]
        return pages or default_pages()

    def save_commands(self, pages: list[PageData]) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": CONFIG_VERSION,
            "pages": [self._page_to_dict(p) for p in pages],
        }
        self._write_json(self.commands_path, payload)

    def export_pages(self, pages: list[PageData], path: str | Path, *, page_index: int | None = None) -> None:
        """导出全部页或单页为 JSON。"""
        selected = pages if page_index is None else [pages[page_index]]
        payload = {
            "version": CONFIG_VERSION,
            "pages": [self._page_to_dict(p) for p in selected],
        }
        self._write_json(Path(path), payload)

    def export_pages_txt(self, pages: list[PageData], path: str | Path, *, page_index: int | None = None) -> None:
        """导出为 txt 便于人工审阅。"""
        selected = pages if page_index is None else [pages[page_index]]
        lines: list[str] = []
        for page in selected:
            lines.append(f"# {page.name}")
            for row in page.rows:
                mark = "√" if row.enabled else "×"
                mode = "HEX" if row.is_hex else "ASC"
                lines.append(
                    f"[{row.idx:>3}] {mark} {mode} delay={row.delay_ms}ms crc={row.crc} "
                    f"expect={row.expect or '-'} | {row.data} | {row.comment}"
                )
            lines.append("")
        Path(path).write_text("\n".join(lines), encoding="utf-8")

    def import_pages(self, path: str | Path) -> list[PageData]:
        """从 JSON 导入（单页或全部页），失败抛 ValueError。"""
        raw = self._read_json(Path(path), backup_on_corrupt=False)
        if raw is None:
            raise ValueError(f"无法读取文件: {path}")
        raw = self._migrate_commands(raw)
        pages = [self._dict_to_page(p) for p in raw.get("pages", [])]
        if not pages:
            raise ValueError("文件中没有命令页")
        return pages

    # -- 版本迁移 ---------------------------------------------------------

    def _migrate_config(self, raw: dict) -> dict:
        version = int(raw.get("version", 1))
        if version > CONFIG_VERSION:
            raise ValueError(f"配置版本 {version} 过新（当前支持 {CONFIG_VERSION}）")
        # v1 为当前版本；未来升级在此逐级迁移
        raw.setdefault("version", CONFIG_VERSION)
        return raw

    def _migrate_commands(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("命令表格式非法")
        raw.setdefault("version", CONFIG_VERSION)
        raw.setdefault("pages", [])
        return raw

    # -- dict <-> dataclass ----------------------------------------------

    def _dict_to_settings(self, raw: dict) -> AppSettings:
        def build(cls, data):
            if not isinstance(data, dict):
                data = {}
            kwargs = {}
            for f in fields(cls):
                if f.name not in data:
                    continue
                value = data[f.name]
                try:
                    if f.type in ("int", int):
                        value = int(value)
                    elif f.type in ("float", float):
                        value = float(value)
                    elif f.type in ("bool", bool):
                        value = bool(value)
                    elif f.type in ("str", str):
                        value = str(value)
                except (TypeError, ValueError):
                    continue
                kwargs[f.name] = value
            try:
                return cls(**kwargs)
            except TypeError:
                return cls()

        rtt_data = raw.get("rtt", {})
        rtt = build(RttCfg, rtt_data)
        if isinstance(rtt_data, dict) and "device_history" not in rtt_data and rtt.device.strip():
            rtt.device_history = [rtt.device.strip()]
        elif not isinstance(rtt.device_history, list):
            rtt.device_history = []

        settings = AppSettings(
            version=int(raw.get("version", CONFIG_VERSION)),
            serial=build(SerialCfg, raw.get("serial", {})),
            display=build(DisplayCfg, raw.get("display", {})),
            send=build(SendCfg, raw.get("send", {})),
            window=build(WindowCfg, raw.get("window", {})),
            appearance=build(AppearanceCfg, raw.get("appearance", {})),
            commands_file=str(raw.get("commands_file", "commands.json")),
            current_page=int(raw.get("current_page", 0)),
            connection_mode="rtt" if raw.get("connection_mode") == "rtt" else "serial",
            rtt=rtt,
        )
        return settings

    def _dict_to_page(self, raw: dict) -> PageData:
        rows = []
        known = {f.name for f in fields(RowData)}
        for item in raw.get("rows", []):
            rows.append(RowData(**{k: v for k, v in item.items() if k in known}))
        return PageData(
            name=str(raw.get("name", PageData.name)), rows=rows, default_hex=raw.get("default_hex") is True,
        )

    @staticmethod
    def _page_to_dict(page: PageData) -> dict:
        # 只存有内容的行（第七节）
        rows = [dataclasses.asdict(r) for r in page.rows if not r.is_empty()]
        page_data = {"name": page.name, "rows": rows}
        if page.default_hex:
            page_data["default_hex"] = True
        return page_data

    # -- JSON IO ----------------------------------------------------------

    def _read_json(self, path: Path, backup_on_corrupt: bool = True) -> dict | None:
        if not path.exists():
            return None
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("根节点必须是对象")
            return data
        except (OSError, ValueError, json.JSONDecodeError):
            if backup_on_corrupt:
                self._backup_corrupt(path)
            return None

    @staticmethod
    def _write_json(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @staticmethod
    def _backup_corrupt(path: Path) -> None:
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            path.replace(path.with_name(f"{path.name}.corrupt-{stamp}"))
        except OSError:
            pass
