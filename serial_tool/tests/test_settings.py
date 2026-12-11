"""配置持久化测试：往返、坏文件备份、导入导出。"""
from serial_tool.config.schema import AppSettings, AppearanceCfg, PageData, RowData, SerialCfg
from serial_tool.config.settings import SettingsStore, default_pages


def test_settings_roundtrip(tmp_path):
    store = SettingsStore(tmp_path)
    s = AppSettings()
    s.serial = SerialCfg(port="COM7", baud=921600, parity="E", stopbits=2, flow="rtscts")
    s.display.max_lines = 1234
    s.window.splitter_ratio = 0.5
    s.window.stacked_ratio = 0.63
    s.window.maximized = True
    s.window.command_columns = "compact"
    s.window.show_empty_command_rows = True
    s.appearance = AppearanceCfg(
        theme="dark", layout="stacked", console_font_size=14, wrap_lines=True, auto_scroll=False,
    )
    store.save_settings(s)
    loaded = store.load_settings()
    assert loaded.serial.port == "COM7"
    assert loaded.serial.baud == 921600
    assert loaded.serial.parity == "E"
    assert loaded.display.max_lines == 1234
    assert abs(loaded.window.splitter_ratio - 0.5) < 1e-9
    assert loaded.window.stacked_ratio == 0.63
    assert loaded.window.maximized
    assert loaded.window.command_columns == "compact"
    assert loaded.window.show_empty_command_rows
    assert loaded.appearance == s.appearance


def test_legacy_settings_keep_serial_and_window_with_default_appearance(tmp_path):
    store = SettingsStore(tmp_path)
    store.config_path.write_text(
        '{"version":1,"serial":{"port":"COM9","baud":460800},"window":{"splitter_ratio":0.65}}',
        encoding="utf-8",
    )
    settings = store.load_settings()
    assert settings.serial.port == "COM9"
    assert settings.serial.baud == 460800
    assert settings.window.splitter_ratio == 0.65
    assert settings.appearance == AppearanceCfg()


def test_commands_roundtrip_only_nonempty_rows(tmp_path):
    store = SettingsStore(tmp_path)
    pages = [
        PageData(
            name="老化-灯效",
            rows=[
                RowData(idx=1, data="ate ledfx paired", comment="配对", delay_ms=1000),
                RowData(idx=2, data="", comment=""),  # 空行不落盘
            ],
        )
    ]
    store.save_commands(pages)
    loaded = store.load_commands()
    assert loaded[0].name == "老化-灯效"
    assert len(loaded[0].rows) == 1
    assert loaded[0].rows[0].data == "ate ledfx paired"


def test_corrupt_config_backed_up_and_defaults(tmp_path):
    store = SettingsStore(tmp_path)
    store.config_path.write_text("{ this is not json", encoding="utf-8")
    settings = store.load_settings()
    assert settings.serial.baud == 115200  # 默认值
    backups = list(tmp_path.glob("config.json.corrupt-*"))
    assert len(backups) == 1  # 坏文件备份，不丢弃


def test_missing_files_give_defaults(tmp_path):
    store = SettingsStore(tmp_path)
    assert store.load_settings() == AppSettings()
    assert store.load_commands() == default_pages()


def test_export_import_json_and_txt(tmp_path):
    store = SettingsStore(tmp_path)
    pages = [PageData(name="P1", rows=[RowData(idx=1, data="A55A", is_hex=True)])]
    json_path = tmp_path / "out.json"
    txt_path = tmp_path / "out.txt"
    store.export_pages(pages, json_path)
    store.export_pages_txt(pages, txt_path)
    imported = store.import_pages(json_path)
    assert imported[0].rows[0].data == "A55A"
    assert "A55A" in txt_path.read_text(encoding="utf-8")


def test_single_page_export(tmp_path):
    store = SettingsStore(tmp_path)
    pages = [
        PageData(name="P1", rows=[RowData(data="11")]),
        PageData(name="P2", rows=[RowData(data="22")]),
    ]
    path = tmp_path / "one.json"
    store.export_pages(pages, path, page_index=1)
    imported = store.import_pages(path)
    assert len(imported) == 1 and imported[0].rows[0].data == "22"
