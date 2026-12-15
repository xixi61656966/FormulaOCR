"""
FormulaOCR - 桌面端公式识别工具

从剪贴板 / 图片文件读取公式截图，调用视觉大模型识别为 LaTeX 与 MathML（可粘贴进 Word），
并提供 LaTeX 渲染预览、历史记录、系统托盘、开机自启动等功能。

本文件由 AI 编写，详见 README 中的「AI 生成声明」。
"""

from __future__ import annotations

import hashlib
import logging
import os
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, Qt, Signal
from PySide6.QtGui import (
    QAction, QColor, QFont, QIcon, QImage, QKeySequence, QPainter, QPixmap, QShortcut,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter,
    QSystemTrayIcon, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from api_handler import MathMLWorker, RecognizeWorker
from config import MODEL_PROVIDERS, APP_NAME, Config, __version__, get_resource_path
from formula_utils import clean_mathml_for_word, latex_to_mathml, render_latex_to_png

log = logging.getLogger(__name__)

ICON_PATH = get_resource_path("icon.png")
SINGLE_INSTANCE_KEY = "FormulaOCR-single-instance"
MAX_UPLOAD_SIDE = 2000  # 上传前把超大截图缩小到此边长以内
IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff)"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff")

STATUS_COLORS = {"info": "#2196F3", "ok": "#4CAF50", "warn": "#ff9800", "error": "#f44336"}


# ============================================================
# 工具函数
# ============================================================

def button(text: str, color: str, hover: str, tooltip: str = "") -> QPushButton:
    btn = QPushButton(text)
    btn.setStyleSheet(
        f"QPushButton {{ background-color: {color}; color: white; border: none;"
        f" border-radius: 4px; padding: 6px 14px; }}"
        f"QPushButton:hover {{ background-color: {hover}; }}"
        f"QPushButton:disabled {{ background-color: #ccc; color: #888; }}"
    )
    if tooltip:
        btn.setToolTip(tooltip)
    return btn


def image_to_png_bytes(image: QImage) -> bytes:
    """把 QImage 转为上传用的 PNG：透明背景铺白（避免黑字透明图变成全黑），超大图缩小"""
    if image.width() > MAX_UPLOAD_SIDE or image.height() > MAX_UPLOAD_SIDE:
        image = image.scaled(MAX_UPLOAD_SIDE, MAX_UPLOAD_SIDE,
                             Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    if image.hasAlphaChannel():
        flat = QImage(image.size(), QImage.Format.Format_RGB32)
        flat.fill(QColor("white"))
        painter = QPainter(flat)
        painter.drawImage(0, 0, image)
        painter.end()
        image = flat

    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buf, "PNG")
    buf.close()
    return bytes(data.data())


def set_clipboard_mathml(mathml: str) -> None:
    """复制 MathML：同时放入纯文本和 Windows 的 MathML 剪贴板格式，Word 可直接粘贴为公式"""
    mime = QMimeData()
    mime.setText(mathml)
    if sys.platform == "win32":
        payload = mathml.encode("utf-8")
        for fmt in ("MathML", "MathML Presentation"):
            mime.setData(f'application/x-qt-windows-mime;value="{fmt}"', payload)
    QApplication.clipboard().setMimeData(mime)


# ============================================================
# 控件
# ============================================================

class ImageLabel(QLabel):
    """显示图片并随控件大小自动缩放的标签，可点击"""

    clicked = Signal()

    def __init__(self, placeholder: str, max_upscale: float = 1.5, parent=None):
        super().__init__(placeholder, parent)
        self._source: QPixmap | None = None
        self._max_upscale = max_upscale
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(120)
        self.setWordWrap(True)
        # Ignored：不让图片尺寸反过来撑大布局，避免缩放 <-> 布局的循环
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

    def set_source(self, pixmap: QPixmap | None) -> None:
        self._source = pixmap if pixmap and not pixmap.isNull() else None
        self._update_scaled()

    def show_message(self, text: str) -> None:
        self._source = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def _update_scaled(self) -> None:
        if self._source is None:
            self.setPixmap(QPixmap())
            return
        avail_w = max(self.width() - 16, 1)
        avail_h = max(self.height() - 16, 1)
        src = self._source
        ratio = self.devicePixelRatioF()
        scale = min(avail_w * ratio / src.width(), avail_h * ratio / src.height(), self._max_upscale)
        scaled = src.scaled(max(int(src.width() * scale), 1), max(int(src.height() * scale), 1),
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        scaled.setDevicePixelRatio(ratio)
        self.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_scaled()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


# ============================================================
# 设置对话框
# ============================================================

class SettingsDialog(QDialog):
    """设置：API 配置 / 通用设置 / 历史记录"""

    history_selected = Signal(dict)  # 双击历史记录时发出，主窗口载入该记录

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"{APP_NAME} 设置")
        self.setMinimumSize(600, 520)
        self.setModal(True)
        # 对话框内暂存的各提供商配置（切换提供商时不丢失未保存的修改）
        self._drafts = {key: Config.get_provider_config(key) for key in MODEL_PROVIDERS}
        self._current_provider: str | None = None
        self._init_ui()

    # ---------- UI ----------

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 20, 20, 20)

        self.tabs = QTabWidget()
        self.tabs.setStyleSheet(
            "QTabWidget::pane { border: 1px solid #ddd; border-radius: 4px; }"
            "QTabBar::tab { padding: 8px 16px; }"
            "QTabBar::tab:selected { background: #e3f2fd; font-weight: bold; }"
        )
        self.tabs.addTab(self._build_api_tab(), "🔑 API 配置")
        self.tabs.addTab(self._build_general_tab(), "🔧 通用设置")
        self.tabs.addTab(self._build_history_tab(), "")
        self._refresh_history()
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("💾 保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._on_save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        # 选中当前提供商（会触发 _on_provider_changed 填充表单）
        current = Config.get_provider()
        index = max(self.provider_combo.findData(current), 0)
        self.provider_combo.setCurrentIndex(index)
        self._on_provider_changed(index)

    def _build_api_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)

        form = QFormLayout()
        form.setSpacing(10)

        self.provider_combo = QComboBox()
        for key, info in MODEL_PROVIDERS.items():
            self.provider_combo.addItem(info["name"], key)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        form.addRow("模型提供商:", self.provider_combo)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.lineEdit().setPlaceholderText("选择或输入模型 ID（需支持图片输入）")
        form.addRow("模型 ID:", self.model_combo)

        key_row = QHBoxLayout()
        self.api_key_input = QLineEdit()
        self.api_key_input.setPlaceholderText("请输入 API Key")
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        key_row.addWidget(self.api_key_input)
        self.toggle_key_btn = QPushButton("👁")
        self.toggle_key_btn.setFixedWidth(36)
        self.toggle_key_btn.setToolTip("显示/隐藏 API Key")
        self.toggle_key_btn.clicked.connect(self._toggle_key_visibility)
        key_row.addWidget(self.toggle_key_btn)
        form.addRow("API Key:", key_row)

        self.endpoint_input = QLineEdit()
        self.endpoint_input.setPlaceholderText("https://.../chat/completions")
        form.addRow("接口地址:", self.endpoint_input)
        layout.addLayout(form)

        self.hint_label = QLabel()
        self.hint_label.setWordWrap(True)
        self.hint_label.setStyleSheet("color: #666; font-size: 11px; background: #f8f9fa; padding: 10px; border-radius: 6px;")
        layout.addWidget(self.hint_label)
        layout.addStretch()
        return tab

    def _build_general_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(10)
        layout.setContentsMargins(16, 16, 16, 16)

        self.auto_start_checkbox = QCheckBox("开机自启动（启动后最小化到系统托盘）")
        self.auto_start_checkbox.setChecked(Config.get_auto_start())
        if not Config.auto_start_supported():
            self.auto_start_checkbox.setEnabled(False)
            self.auto_start_checkbox.setToolTip("目前仅支持 Windows")
        layout.addWidget(self.auto_start_checkbox)

        self.auto_recognize_checkbox = QCheckBox("复制图片后自动识别（会消耗 API 额度）")
        self.auto_recognize_checkbox.setChecked(Config.get_auto_recognize())
        layout.addWidget(self.auto_recognize_checkbox)

        self.auto_copy_checkbox = QCheckBox("识别完成后自动复制 LaTeX 到剪贴板")
        self.auto_copy_checkbox.setChecked(Config.get_auto_copy_latex())
        layout.addWidget(self.auto_copy_checkbox)

        hint = QLabel(
            "💡 提示：\n"
            "• 关闭窗口时程序会最小化到系统托盘，右键托盘图标可退出\n"
            "• 快捷键：Ctrl+V 粘贴图片，Ctrl+O 打开图片，Ctrl+Enter 开始识别\n"
            "• 也可以把图片文件直接拖进窗口\n"
            f"• 配置文件位置：{Config.config_file()}"
        )
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hint.setStyleSheet("color: #666; font-size: 11px; background: #f8f9fa; padding: 10px; border-radius: 6px;")
        layout.addWidget(hint)
        layout.addStretch()
        return tab

    def _build_history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(16, 16, 16, 16)

        row = QHBoxLayout()
        self.history_count_label = QLabel()
        self.history_count_label.setStyleSheet("color: #666;")
        row.addWidget(self.history_count_label)
        row.addStretch()
        clear_btn = button("🗑️ 清空历史记录", "#f44336", "#d32f2f")
        clear_btn.clicked.connect(self._on_clear_history)
        row.addWidget(clear_btn)
        layout.addLayout(row)

        tip = QLabel("双击某条记录可载入到主窗口")
        tip.setStyleSheet("color: #888; font-size: 11px;")
        layout.addWidget(tip)

        self.history_table = QTableWidget(0, 3)
        self.history_table.setHorizontalHeaderLabels(["时间", "LaTeX 公式", "复制"])
        header = self.history_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.history_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.history_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.cellDoubleClicked.connect(self._on_history_double_clicked)
        layout.addWidget(self.history_table)
        return tab

    # ---------- 历史记录 ----------

    def _refresh_history(self):
        self._history = Config.get_history()
        count = len(self._history)
        self.history_count_label.setText(f"共 {count} 条记录")
        self.tabs.setTabText(2, f"📜 历史记录 ({count})")

        self.history_table.setRowCount(count)
        for row, record in enumerate(self._history):
            latex = record.get("latex", "")
            word = record.get("word", "")
            self.history_table.setItem(row, 0, QTableWidgetItem(record.get("timestamp", "")))
            shown = latex if len(latex) <= 80 else latex[:80] + "…"
            item = QTableWidgetItem(shown.replace("\n", " "))
            item.setToolTip(latex)
            self.history_table.setItem(row, 1, item)

            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(4, 2, 4, 2)
            latex_btn = QPushButton("LaTeX")
            latex_btn.clicked.connect(lambda _=False, t=latex: self._copy(t, "LaTeX"))
            cell_layout.addWidget(latex_btn)
            mathml_btn = QPushButton("MathML")
            mathml_btn.setEnabled(bool(word))
            mathml_btn.clicked.connect(lambda _=False, t=word: self._copy(t, "MathML"))
            cell_layout.addWidget(mathml_btn)
            self.history_table.setCellWidget(row, 2, cell)

    def _copy(self, text: str, label: str):
        if label == "MathML":
            set_clipboard_mathml(clean_mathml_for_word(text))
        else:
            QApplication.clipboard().setText(text)
        self.history_count_label.setText(f"✅ 已复制 {label}")

    def _on_history_double_clicked(self, row: int, _column: int):
        if 0 <= row < len(self._history):
            self.history_selected.emit(self._history[row])

    def _on_clear_history(self):
        reply = QMessageBox.question(
            self, "确认清空", "确定要清空所有历史记录吗？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            Config.clear_history()
            self._refresh_history()

    # ---------- API 配置 ----------

    def _store_draft(self, provider: str | None):
        if provider:
            self._drafts[provider] = {
                "api_key": self.api_key_input.text().strip(),
                "endpoint": self.endpoint_input.text().strip(),
                "model_id": self._selected_model_id(),
            }

    def _selected_model_id(self) -> str:
        """可编辑下拉框：选中预设项时取其 ID，手动输入时取输入的文本"""
        text = self.model_combo.currentText().strip()
        index = self.model_combo.findText(text)
        if index >= 0 and self.model_combo.itemData(index):
            return self.model_combo.itemData(index)
        return text

    def _on_provider_changed(self, _index: int):
        provider = self.provider_combo.currentData()
        if not provider or provider == self._current_provider:
            return
        self._store_draft(self._current_provider)
        self._current_provider = provider

        info = MODEL_PROVIDERS.get(provider, {})
        draft = self._drafts.get(provider, {})

        self.model_combo.clear()
        for model_id, model_name in info.get("models", {}).items():
            self.model_combo.addItem(f"{model_name} ({model_id})", model_id)
        model_id = draft.get("model_id", "")
        index = self.model_combo.findData(model_id)
        if index >= 0:
            self.model_combo.setCurrentIndex(index)
        else:
            self.model_combo.setEditText(model_id)

        self.api_key_input.setText(draft.get("api_key", ""))
        self.endpoint_input.setText(draft.get("endpoint", "") or info.get("endpoint", ""))
        self.hint_label.setText(
            "💡 " + info.get("hint", "") + "\nAPI Key 仅保存在本机配置文件中，请勿把配置文件上传到公开仓库。"
        )

    def _toggle_key_visibility(self):
        hidden = self.api_key_input.echoMode() == QLineEdit.EchoMode.Password
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self.toggle_key_btn.setText("🙈" if hidden else "👁")

    def _on_save(self):
        provider = self.provider_combo.currentData()
        self._store_draft(provider)
        draft = self._drafts[provider]

        if draft["api_key"] and not draft["endpoint"]:
            QMessageBox.warning(self, "提示", "请填写接口地址！")
            self.tabs.setCurrentIndex(0)
            self.endpoint_input.setFocus()
            return
        if draft["api_key"] and not draft["model_id"]:
            QMessageBox.warning(self, "提示", "请选择或输入模型 ID！")
            self.tabs.setCurrentIndex(0)
            self.model_combo.setFocus()
            return

        for key, cfg in self._drafts.items():
            Config.set_provider_config(key, cfg.get("api_key", ""), cfg.get("endpoint", ""), cfg.get("model_id", ""))
        Config.set_provider(provider)
        Config.set_auto_recognize(self.auto_recognize_checkbox.isChecked())
        Config.set_auto_copy_latex(self.auto_copy_checkbox.isChecked())

        want_auto_start = self.auto_start_checkbox.isChecked()
        if want_auto_start != Config.get_auto_start() and not Config.set_auto_start(want_auto_start):
            QMessageBox.warning(self, "提示", "开机自启动设置失败（写入注册表出错），其余配置已保存。")

        try:
            Config.save()
        except OSError as e:
            QMessageBox.critical(self, "保存失败", f"无法写入配置文件：\n{e}")
            return
        self.accept()


# ============================================================
# 主窗口
# ============================================================

class FormulaOCRApp(QMainWindow):
    """公式识别主窗口"""

    def __init__(self):
        super().__init__()
        self.recognize_worker: RecognizeWorker | None = None
        self.mathml_worker: MathMLWorker | None = None
        self.current_image_png: bytes | None = None
        self._last_clipboard_digest: str | None = None
        self.tray_icon: QSystemTrayIcon | None = None
        self._tray_hint_shown = False

        self._init_ui()
        self._init_shortcuts()
        self._init_tray()
        self.setAcceptDrops(True)

        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)
        self._load_clipboard_image(user_initiated=False)

    # ---------- UI ----------

    def _init_ui(self):
        self.setWindowTitle(f"{APP_NAME} - 公式识别工具")
        self.setMinimumSize(900, 650)
        self.resize(1000, 720)
        if os.path.exists(ICON_PATH):
            self.setWindowIcon(QIcon(ICON_PATH))

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setSpacing(10)
        main_layout.setContentsMargins(16, 16, 16, 16)

        # 标题栏
        title_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title = QLabel("📐 FormulaOCR")
        title.setFont(QFont("Microsoft YaHei", 16, QFont.Weight.Bold))
        title_col.addWidget(title)
        subtitle = QLabel("复制公式截图 → 识别为 LaTeX 和 Word 公式（MathML）")
        subtitle.setStyleSheet("color: #666; font-size: 12px;")
        title_col.addWidget(subtitle)
        title_row.addLayout(title_col, 1)

        self.settings_btn = button("⚙️ 设置", "#607D8B", "#546E7A")
        self.settings_btn.clicked.connect(self._open_settings)
        title_row.addWidget(self.settings_btn, alignment=Qt.AlignmentFlag.AlignTop)
        main_layout.addLayout(title_row)

        self.api_status_label = QLabel()
        self.api_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.api_status_label)
        self._update_api_status()

        # 图片预览 + 渲染预览
        preview_group = QGroupBox("📷 公式图片")
        preview_layout = QVBoxLayout(preview_group)
        self.preview_label = ImageLabel("复制公式截图后会自动显示在这里\n也可以 Ctrl+V 粘贴、拖入图片，或点击此处刷新剪贴板",
                                        max_upscale=2.0)
        self.preview_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview_label.clicked.connect(lambda: self._load_clipboard_image(user_initiated=True))
        self._style_preview("empty")
        preview_layout.addWidget(self.preview_label)
        open_btn = button("📂 打开图片", "#78909C", "#607D8B", "从文件选择公式图片（Ctrl+O）")
        open_btn.clicked.connect(self._open_image_file)
        preview_layout.addWidget(open_btn, alignment=Qt.AlignmentFlag.AlignRight)

        render_group = QGroupBox("🖼️ 公式渲染预览")
        render_layout = QVBoxLayout(render_group)
        self.render_label = ImageLabel("识别后将在此处显示公式渲染效果")
        self._style_render("empty")
        render_layout.addWidget(self.render_label)
        self.render_status = QLabel("")
        self.render_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.render_status.setWordWrap(True)
        self.render_status.setStyleSheet("color: #888; font-size: 11px;")
        render_layout.addWidget(self.render_status)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(preview_group)
        splitter.addWidget(render_group)
        splitter.setSizes([480, 480])
        main_layout.addWidget(splitter, 1)

        # 识别按钮
        self.recognize_btn = QPushButton("🔍 开始识别")
        self.recognize_btn.setMinimumSize(170, 42)
        self.recognize_btn.setFont(QFont("Microsoft YaHei", 12, QFont.Weight.Bold))
        self.recognize_btn.setToolTip("Ctrl+Enter")
        self.recognize_btn.setStyleSheet(
            "QPushButton { background-color: #4CAF50; color: white; border: none; border-radius: 6px; padding: 8px 24px; }"
            "QPushButton:hover { background-color: #45a049; }"
            "QPushButton:pressed { background-color: #3d8b40; }"
            "QPushButton:disabled { background-color: #ccc; color: #999; }"
        )
        self.recognize_btn.clicked.connect(self._on_recognize)
        main_layout.addWidget(self.recognize_btn, alignment=Qt.AlignmentFlag.AlignCenter)

        self.status_label = QLabel("")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        main_layout.addWidget(self.status_label)

        # LaTeX 输出
        latex_group = QGroupBox("📝 LaTeX 源码（可编辑）")
        latex_layout = QVBoxLayout(latex_group)
        latex_btns = QHBoxLayout()
        latex_btns.addStretch()
        rerender_btn = button("🔄 重新渲染", "#FF9800", "#F57C00", "编辑 LaTeX 后点击，刷新右上方的渲染预览")
        rerender_btn.clicked.connect(self._on_rerender)
        latex_btns.addWidget(rerender_btn)
        copy_latex_btn = button("📋 复制 LaTeX", "#2196F3", "#1976D2")
        copy_latex_btn.clicked.connect(self._copy_latex)
        latex_btns.addWidget(copy_latex_btn)
        latex_layout.addLayout(latex_btns)

        self.latex_output = QPlainTextEdit()
        self.latex_output.setPlaceholderText(
            "识别结果将显示在此处，可手动修改后点击「🔄 重新渲染」。\n换行：直接回车，或使用 LaTeX 的 \\\\。")
        self.latex_output.setFont(QFont("Consolas", 11))
        self.latex_output.setMaximumHeight(110)
        latex_layout.addWidget(self.latex_output)
        main_layout.addWidget(latex_group)

        # MathML 输出
        self.word_group = QGroupBox()
        self._word_base_title = "📄 Word 公式（MathML）— 复制后在 Word 中 Ctrl+V 粘贴"
        self.word_group.setTitle(self._word_base_title)
        word_layout = QVBoxLayout(self.word_group)
        word_btns = QHBoxLayout()
        word_btns.addStretch()
        gen_local_btn = button("🔁 从 LaTeX 生成", "#8E24AA", "#7B1FA2", "用当前 LaTeX 在本地生成 MathML（瞬时、不调用 API）")
        gen_local_btn.clicked.connect(self._on_generate_mathml_local)
        word_btns.addWidget(gen_local_btn)
        self.gen_api_btn = button("🤖 API 精修", "#00897B", "#00695C", "把当前 LaTeX 发给模型重新生成 MathML（更准确，但消耗额度）")
        self.gen_api_btn.clicked.connect(self._on_generate_mathml_api)
        word_btns.addWidget(self.gen_api_btn)
        copy_word_btn = button("📋 复制公式", "#2196F3", "#1976D2")
        copy_word_btn.clicked.connect(self._copy_mathml)
        word_btns.addWidget(copy_word_btn)
        word_layout.addLayout(word_btns)

        self.word_stale_label = QLabel(
            "⚠️ LaTeX 已被修改，下方 MathML 可能与之不一致。"
            "可点「🔁 从 LaTeX 生成」（本地）或「🤖 API 精修」同步。")
        self.word_stale_label.setWordWrap(True)
        self.word_stale_label.setVisible(False)
        self.word_stale_label.setStyleSheet(
            "QLabel { color: #856404; font-size: 11px; background: #fff3cd;"
            " border: 1px solid #ffc107; border-radius: 4px; padding: 6px 10px; }")
        word_layout.addWidget(self.word_stale_label)

        self.word_output = QPlainTextEdit()
        self.word_output.setPlaceholderText("识别结果将显示在此处，可手动编辑……")
        self.word_output.setFont(QFont("Consolas", 10))
        self.word_output.setMaximumHeight(110)
        word_layout.addWidget(self.word_output)
        main_layout.addWidget(self.word_group)

        # LaTeX 被手动修改后标记 MathML 过期（程序写入时会临时屏蔽）
        self._suppress_stale = False
        self.latex_output.textChanged.connect(self._on_latex_edited)

        footer = QLabel(f"FormulaOCR v{__version__} · 开源项目，代码由 AI 辅助编写")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        footer.setStyleSheet("color: #aaa; font-size: 11px;")
        main_layout.addWidget(footer)

    def _init_shortcuts(self):
        bindings = [
            (QKeySequence(QKeySequence.StandardKey.Paste), lambda: self._load_clipboard_image(user_initiated=True)),
            (QKeySequence(QKeySequence.StandardKey.Open), self._open_image_file),
            (QKeySequence("Ctrl+Return"), self._on_recognize),
            (QKeySequence("Ctrl+Enter"), self._on_recognize),
        ]
        # 文本框获得焦点时，Ctrl+V 仍由文本框自己处理（粘贴文字）
        for sequence, slot in bindings:
            QShortcut(sequence, self).activated.connect(slot)

    def _init_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon = QIcon(ICON_PATH) if os.path.exists(ICON_PATH) else \
            self.style().standardIcon(self.style().StandardPixmap.SP_ComputerIcon)
        self.tray_icon = QSystemTrayIcon(icon, self)
        self.tray_icon.setToolTip(f"{APP_NAME} - 公式识别工具")

        menu = QMenu(self)
        show_action = QAction("📂 显示主窗口", self)
        show_action.triggered.connect(self.show_window)
        menu.addAction(show_action)
        settings_action = QAction("⚙️ 设置", self)
        settings_action.triggered.connect(self._open_settings)
        menu.addAction(settings_action)
        menu.addSeparator()
        quit_action = QAction("❌ 退出", self)
        quit_action.triggered.connect(self._quit_app)
        menu.addAction(quit_action)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.show()

    # ---------- 样式辅助 ----------

    def _set_status(self, text: str, kind: str = "info"):
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {STATUS_COLORS[kind]}; font-size: 12px; padding: 2px;")

    def _style_preview(self, state: str):
        styles = {
            "empty": "background-color: #f8f9fa; border: 2px dashed #ccc; color: #999;",
            "loaded": "background-color: #ffffff; border: 2px solid #4CAF50;",
            "warn": "background-color: #fff3cd; border: 2px dashed #ffc107; color: #856404;",
        }
        self.preview_label.setStyleSheet(f"QLabel {{ {styles[state]} border-radius: 8px; padding: 8px; font-size: 13px; }}")

    def _style_render(self, state: str):
        styles = {
            "empty": "background-color: #fafafa; border: 2px dashed #ddd; color: #999;",
            "loaded": "background-color: #ffffff; border: 2px solid #4CAF50;",
            "warn": "background-color: #fff3cd; border: 2px dashed #ffc107; color: #856404;",
        }
        self.render_label.setStyleSheet(f"QLabel {{ {styles[state]} border-radius: 8px; padding: 8px; font-size: 13px; }}")

    def _update_api_status(self):
        if Config.is_configured():
            self.api_status_label.setText(
                f"✅ 当前模型：{Config.get_provider_name()} · {Config.get_model_display_name()}")
            self.api_status_label.setStyleSheet(
                "color: #2e7d32; font-size: 11px; padding: 4px; background: #e8f5e9; border-radius: 4px;")
        else:
            self.api_status_label.setText("⚠️ API 未配置 — 请点击右上角「⚙️ 设置」填写 API Key")
            self.api_status_label.setStyleSheet(
                "color: #e65100; font-size: 11px; padding: 6px; background: #fff3e0; border-radius: 4px;")

    # ---------- 窗口 / 托盘 ----------

    def show_window(self):
        self.showNormal()
        self.activateWindow()
        self.raise_()

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.DoubleClick, QSystemTrayIcon.ActivationReason.Trigger):
            self.show_window()

    def _quit_app(self):
        for worker in (self.recognize_worker, self.mathml_worker):
            if worker is not None and worker.isRunning():
                worker.wait(3000)
        if self.tray_icon:
            self.tray_icon.hide()
        QApplication.instance().quit()

    def closeEvent(self, event):
        if self.tray_icon and self.tray_icon.isVisible():
            self.hide()
            if not self._tray_hint_shown:
                self.tray_icon.showMessage(APP_NAME, "程序已最小化到系统托盘，右键托盘图标可退出。",
                                           QSystemTrayIcon.MessageIcon.Information, 2000)
                self._tray_hint_shown = True
            event.ignore()
        else:
            self._quit_app()
            event.accept()

    def _open_settings(self):
        self.show_window()
        dialog = SettingsDialog(self)
        dialog.history_selected.connect(self._load_history_record)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._update_api_status()

    # ---------- 图片输入 ----------

    def _set_image(self, image: QImage, source: str) -> None:
        self.current_image_png = image_to_png_bytes(image)
        self.preview_label.set_source(QPixmap.fromImage(image))
        self._style_preview("loaded")
        self._set_status(f"✅ 已从{source}加载图片", "ok")

    def _on_clipboard_changed(self):
        """剪贴板出现新图片时自动加载（可选自动识别）"""
        if (self._load_clipboard_image(user_initiated=False)
                and Config.get_auto_recognize() and Config.is_configured()):
            self._on_recognize()

    def _load_clipboard_image(self, user_initiated: bool) -> bool:
        """
        读取剪贴板图片。
        user_initiated=False 时只在出现「新」图片时加载，剪贴板里是文字时不打扰用户。

        Returns: 是否加载了新图片
        """
        mime = QApplication.clipboard().mimeData()
        image = QImage()
        if mime is not None and mime.hasImage():
            image = QApplication.clipboard().image()
        elif mime is not None and mime.hasUrls():
            for url in mime.urls():
                path = url.toLocalFile()
                if path.lower().endswith(IMAGE_EXTS) and QImage(path).width() > 0:
                    image = QImage(path)
                    break

        if image.isNull():
            if user_initiated:
                self.preview_label.show_message("⚠️ 剪贴板中没有图片\n请先复制一张公式图片，然后点击此处刷新")
                self._style_preview("warn")
                self._set_status("⚠️ 未检测到剪贴板图片", "warn")
            return False

        bits = image.constBits()
        digest = hashlib.sha1(bytes(bits)).hexdigest() if bits is not None else None
        if not user_initiated and digest is not None and digest == self._last_clipboard_digest:
            return False
        self._last_clipboard_digest = digest
        self._set_image(image, "剪贴板")
        return True

    def _open_image_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择公式图片", "", IMAGE_FILTER)
        if path:
            self._load_image_file(path)

    def _load_image_file(self, path: str):
        image = QImage(path)
        if image.isNull():
            QMessageBox.warning(self, "提示", f"无法读取图片：\n{path}")
            return
        self._set_image(image, "文件")

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasImage() or any(u.toLocalFile().lower().endswith(IMAGE_EXTS) for u in mime.urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        mime = event.mimeData()
        for url in mime.urls():
            path = url.toLocalFile()
            if path.lower().endswith(IMAGE_EXTS):
                self._load_image_file(path)
                event.acceptProposedAction()
                return
        if mime.hasImage():
            image = QImage(mime.imageData())
            if not image.isNull():
                self._set_image(image, "拖放")
                event.acceptProposedAction()

    # ---------- 识别 ----------

    def _on_recognize(self):
        if self.recognize_worker is not None and self.recognize_worker.isRunning():
            return
        if not Config.is_configured():
            QMessageBox.warning(self, "未配置 API", "请先在「设置」中填写 API Key 和模型信息。")
            self._open_settings()
            return
        if self.current_image_png is None and not self._load_clipboard_image(user_initiated=True):
            QMessageBox.warning(self, "提示", "请先复制一张公式图片到剪贴板，或打开图片文件。")
            return

        self.recognize_btn.setEnabled(False)
        self.recognize_btn.setText("⏳ 识别中…")
        self._set_status("🔄 正在调用 API 识别公式，请稍候…", "info")
        self.render_label.show_message("⏳ 正在识别中…")
        self._style_render("empty")
        self.render_status.setText("")

        self.recognize_worker = RecognizeWorker(self.current_image_png, Config.snapshot(), self)
        self.recognize_worker.succeeded.connect(self._on_recognize_success)
        self.recognize_worker.failed.connect(self._on_recognize_error)
        self.recognize_worker.start()

    def _reset_recognize_btn(self):
        self.recognize_btn.setEnabled(True)
        self.recognize_btn.setText("🔍 开始识别")

    def _set_outputs(self, latex: str, word: str):
        self._suppress_stale = True
        self.latex_output.setPlainText(latex)
        self._suppress_stale = False
        self.word_output.setPlainText(word)
        self._set_word_stale(False)
        self._render_latex_preview(latex)

    def _on_recognize_success(self, result: dict):
        self._reset_recognize_btn()
        latex, word = result.get("latex", ""), result.get("word", "")
        self._set_outputs(latex, word)
        Config.add_history(latex, word)

        if Config.get_auto_copy_latex():
            QApplication.clipboard().setText(latex)
            self._set_status("✅ 识别完成，LaTeX 已复制到剪贴板", "ok")
        else:
            self._set_status("✅ 识别完成！", "ok")
        if not word:
            self._set_status("✅ 识别完成（未能生成 MathML，可点「🤖 API 精修」）", "warn")

        if self.tray_icon and not self.isVisible():
            self.tray_icon.showMessage(APP_NAME, "✅ 公式识别完成", QSystemTrayIcon.MessageIcon.Information, 2000)

    def _on_recognize_error(self, message: str):
        self._reset_recognize_btn()
        self._set_status("❌ 识别失败", "error")
        self.render_label.show_message("❌ 识别失败")
        self._style_render("warn")
        if self.isVisible():
            QMessageBox.critical(self, "识别失败", message)
        elif self.tray_icon:
            self.tray_icon.showMessage(APP_NAME, "❌ 识别失败，打开主窗口查看详情",
                                       QSystemTrayIcon.MessageIcon.Warning, 3000)

    def _load_history_record(self, record: dict):
        self._set_outputs(record.get("latex", ""), record.get("word", ""))
        self._set_status(f"✅ 已载入历史记录（{record.get('timestamp', '')}）", "ok")

    # ---------- 渲染 / MathML ----------

    def _on_latex_edited(self):
        if not self._suppress_stale and self.word_output.toPlainText().strip():
            self._set_word_stale(True)

    def _on_rerender(self):
        latex = self.latex_output.toPlainText().strip()
        if not latex:
            QMessageBox.information(self, "提示", "LaTeX 源码为空，请先识别或输入公式！")
            return
        self._render_latex_preview(latex)
        self._set_status("✅ 已根据当前 LaTeX 重新渲染预览", "ok")

    def _set_word_stale(self, stale: bool):
        self.word_stale_label.setVisible(stale)
        self.word_group.setTitle(self._word_base_title + ("  ⚠️ 已过期" if stale else ""))

    def _render_latex_preview(self, latex: str):
        if not latex.strip():
            self.render_label.show_message("无公式可渲染")
            self._style_render("empty")
            self.render_status.setText("")
            return

        png, failed = render_latex_to_png(latex)
        pixmap = QPixmap()
        if png:
            pixmap.loadFromData(png, "PNG")

        if not pixmap.isNull():
            self.render_label.set_source(pixmap)
            self._style_render("loaded")
            if failed:
                self.render_status.setText(
                    f"⚠️ 有 {len(failed)} 行超出预览器（matplotlib）支持范围，已按原文显示；"
                    "这通常不影响 LaTeX 本身的正确性")
                self.render_status.setStyleSheet("color: #ff9800; font-size: 11px;")
            else:
                self.render_status.setText("✅ 渲染完成")
                self.render_status.setStyleSheet("color: #4CAF50; font-size: 11px;")
        else:
            self.render_label.show_message("⚠️ 公式渲染失败\n请检查 LaTeX 语法")
            self._style_render("warn")
            self.render_status.setText("⚠️ 渲染失败")
            self.render_status.setStyleSheet("color: #ff9800; font-size: 11px;")

    def _on_generate_mathml_local(self):
        latex = self.latex_output.toPlainText().strip()
        if not latex:
            QMessageBox.information(self, "提示", "LaTeX 源码为空，无法生成 MathML！")
            return
        try:
            mathml = latex_to_mathml(latex)
        except Exception as e:
            self._set_status("⚠️ 本地转换失败，可改用「🤖 API 精修」", "warn")
            QMessageBox.warning(self, "本地转换失败",
                                f"本地库 latex2mathml 无法解析该 LaTeX：\n{e}\n\n建议点「🤖 API 精修」用模型生成。")
            return
        self.word_output.setPlainText(mathml)
        self._set_word_stale(False)
        self._set_status("✅ 已用本地库从 LaTeX 生成 MathML", "ok")

    def _on_generate_mathml_api(self):
        if self.mathml_worker is not None and self.mathml_worker.isRunning():
            return
        if not Config.is_configured():
            QMessageBox.warning(self, "未配置 API", "请先在「设置」中配置 API Key 和模型信息。")
            self._open_settings()
            return
        latex = self.latex_output.toPlainText().strip()
        if not latex:
            QMessageBox.information(self, "提示", "LaTeX 源码为空，无法生成 MathML！")
            return

        self.gen_api_btn.setEnabled(False)
        self.gen_api_btn.setText("🤖 精修中…")
        self._set_status("🔄 正在调用 API 把 LaTeX 转换为 MathML…", "info")
        self.mathml_worker = MathMLWorker(latex, Config.snapshot(), self)
        self.mathml_worker.succeeded.connect(self._on_mathml_api_success)
        self.mathml_worker.failed.connect(self._on_mathml_api_error)
        self.mathml_worker.start()

    def _on_mathml_api_success(self, mathml: str):
        self.gen_api_btn.setEnabled(True)
        self.gen_api_btn.setText("🤖 API 精修")
        self.word_output.setPlainText(mathml)
        self._set_word_stale(False)
        self._set_status("✅ 已用 API 从 LaTeX 重新生成 MathML", "ok")

    def _on_mathml_api_error(self, message: str):
        self.gen_api_btn.setEnabled(True)
        self.gen_api_btn.setText("🤖 API 精修")
        self._set_status("❌ API 转换 MathML 失败", "error")
        QMessageBox.critical(self, "转换失败", message)

    # ---------- 复制 ----------

    def _copy_latex(self):
        text = self.latex_output.toPlainText().strip()
        if not text:
            QMessageBox.information(self, "提示", "没有可复制的 LaTeX 内容")
            return
        QApplication.clipboard().setText(text)
        self._set_status("✅ LaTeX 已复制到剪贴板", "ok")

    def _copy_mathml(self):
        text = clean_mathml_for_word(self.word_output.toPlainText())
        if not text:
            QMessageBox.information(self, "提示", "没有可复制的 MathML 内容")
            return
        set_clipboard_mathml(text)
        self._set_status("✅ Word 公式（MathML）已复制，可在 Word 中直接 Ctrl+V 粘贴", "ok")


# ============================================================
# 单实例 & 入口
# ============================================================

def _notify_running_instance() -> bool:
    """若已有实例在运行，通知它显示窗口并返回 True"""
    socket = QLocalSocket()
    socket.connectToServer(SINGLE_INSTANCE_KEY)
    if socket.waitForConnected(300):
        socket.write(b"show")
        socket.flush()
        socket.waitForBytesWritten(300)
        socket.disconnectFromServer()
        return True
    return False


def _start_instance_server(window: FormulaOCRApp) -> QLocalServer:
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)  # 清理上次异常退出残留
    server = QLocalServer(window)

    def on_new_connection():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
        window.show_window()

    server.newConnection.connect(on_new_connection)
    server.listen(SINGLE_INSTANCE_KEY)
    return server


def main():
    if sys.stderr is not None:  # 打包成无控制台 exe 时 stderr 为 None
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei", 10))
    if os.path.exists(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))

    if _notify_running_instance():
        return 0

    window = FormulaOCRApp()
    _start_instance_server(window)

    start_minimized = "--minimized" in sys.argv[1:]
    if not (start_minimized and window.tray_icon is not None):
        window.show()

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
