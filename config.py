"""
配置管理模块

- 多个模型提供商，各自独立保存 API Key / 端点 / 模型 ID
- 配置与历史记录保存在用户数据目录（见 get_data_dir），不会写进程序目录
- 开机自启动（仅 Windows，写入当前用户注册表 Run 项）
- 历史记录

本文件由 AI 编写，详见 README 中的「AI 生成声明」。
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv 是可选依赖
    load_dotenv = None

__version__ = "1.4.0"

APP_NAME = "FormulaOCR"
MAX_HISTORY = 100
REQUEST_TIMEOUT = 60  # 秒；视觉模型较慢，给足时间

log = logging.getLogger(__name__)


# 预定义的模型提供商（均为 OpenAI 兼容的 /chat/completions 接口）
MODEL_PROVIDERS: dict[str, dict] = {
    "doubao": {
        "name": "火山引擎/豆包",
        "endpoint": "https://ark.cn-beijing.volces.com/api/v3/chat/completions",
        "models": {
            "doubao-1-5-vision-pro-32k-250115": "豆包 1.5 Vision Pro 32K",
        },
        "env_key": "VOLC_ACCESS_KEY",
        "env_endpoint": "VOLC_MODEL_ENDPOINT",
        "env_model": "VOLC_MODEL_ID",
        "hint": "API Key 可在火山引擎方舟控制台获取。",
    },
    "qwen": {
        "name": "阿里/通义千问",
        "endpoint": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "models": {
            "qwen3-vl-plus": "Qwen3 VL Plus",
        },
        "env_key": "QWEN_API_KEY",
        "env_endpoint": "QWEN_MODEL_ENDPOINT",
        "env_model": "QWEN_MODEL_ID",
        "hint": "API Key 可在阿里云百炼平台获取（https://bailian.console.aliyun.com）。",
    },
    "custom": {
        "name": "其他 OpenAI 兼容接口",
        "endpoint": "",
        "models": {},
        "env_key": "CUSTOM_API_KEY",
        "env_endpoint": "CUSTOM_MODEL_ENDPOINT",
        "env_model": "CUSTOM_MODEL_ID",
        "hint": "填写任意兼容 OpenAI /chat/completions 格式、支持图片输入的接口地址，"
                "例如 https://api.openai.com/v1/chat/completions；模型 ID 请手动输入。",
    },
}
DEFAULT_PROVIDER = "doubao"


# ============================================================
# 路径
# ============================================================

def get_app_dir() -> str:
    """程序所在目录（源码目录，或打包后 exe 所在目录）"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_resource_path(name: str) -> str:
    """资源文件路径（兼容 PyInstaller 打包）"""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def get_data_dir() -> str:
    """
    配置与历史记录的保存目录，优先级：
    1. 环境变量 FORMULAOCR_HOME
    2. 便携模式：程序目录下已存在 settings.json 时，直接使用程序目录
    3. 系统用户数据目录：
       Windows: %APPDATA%\\FormulaOCR
       macOS:   ~/Library/Application Support/FormulaOCR
       Linux:   $XDG_CONFIG_HOME/FormulaOCR 或 ~/.config/FormulaOCR
    """
    env_home = os.environ.get("FORMULAOCR_HOME")
    if env_home:
        return env_home

    app_dir = get_app_dir()
    if os.path.isfile(os.path.join(app_dir, "settings.json")):
        return app_dir

    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    elif sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Application Support")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, APP_NAME)


def _atomic_write_json(path: str, data) -> None:
    """先写临时文件再替换，避免写到一半崩溃导致文件损坏"""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _read_json(path: str, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.warning("读取 %s 失败: %s", path, e)
        return default


# ============================================================
# 配置
# ============================================================

@dataclass(frozen=True)
class ApiSettings:
    """一次请求所需的 API 配置快照（在主线程生成后交给工作线程，避免跨线程读写）"""
    provider: str
    api_key: str
    endpoint: str
    model_id: str
    timeout: int = REQUEST_TIMEOUT


class Config:
    """应用配置（类级单例）"""

    _provider: str = DEFAULT_PROVIDER
    _providers: dict[str, dict] = {}
    _auto_start: bool = False
    _auto_recognize: bool = False
    _auto_copy_latex: bool = False

    PROMPT_TEMPLATE: str = (
        "你是一个专业的数学公式识别助手。请仔细识别图片中的数学公式（包括手写公式），"
        "并严格按照以下 JSON 格式返回结果：\n"
        '{"latex": "LaTeX源码", "word": "MathML源码"}\n'
        "重要要求：\n"
        "1. latex 字段：完整的 LaTeX 公式代码，使用标准 LaTeX 语法，不要包含 $ 定界符；"
        "多行公式用 \\\\ 分隔\n"
        "2. word 字段：完整的 MathML 公式，以 <math> 为根元素（不要使用 mml: 前缀），"
        "例如：<math xmlns=\"http://www.w3.org/1998/Math/MathML\"><mfrac><mi>a</mi><mi>b</mi></mfrac></math>\n"
        "3. 这是 JSON 字符串，LaTeX 中的每个反斜杠都必须写成两个（例如 \\\\frac）\n"
        "4. 仔细辨认手写字迹，区分相似字符（如 l 和 1、O 和 0、x 和 ×）\n"
        "5. 注意上下标、分数、根号、希腊字母等结构的正确识别\n"
        "6. 只返回一个 JSON 对象，不要包含任何其他文字、解释或 markdown 标记"
    )

    MATHML_PROMPT_TEMPLATE: str = (
        "请把下面给出的 LaTeX 公式转换为 MathML 格式。\n"
        "重要要求：\n"
        "1. 只返回 MathML 源码，以 <math> 作为根元素，不要使用 mml: 前缀\n"
        "2. 不要包含任何解释文字、markdown 标记或代码块包裹\n"
        "3. 保持公式语义与给定 LaTeX 完全一致（上下标、分数、根号、希腊字母、求和积分等）\n"
        "4. 根元素示例：<math xmlns=\"http://www.w3.org/1998/Math/MathML\">...</math>\n\n"
        "LaTeX 公式：\n{latex}"
    )

    # ---------- 路径 ----------

    @staticmethod
    def config_file() -> str:
        return os.path.join(get_data_dir(), "settings.json")

    @staticmethod
    def history_file() -> str:
        return os.path.join(get_data_dir(), "history.json")

    # ---------- 读写 ----------

    @classmethod
    def _env_defaults(cls, provider: str) -> dict:
        info = MODEL_PROVIDERS.get(provider, {})
        default_model = next(iter(info.get("models", {})), "")
        return {
            "api_key": os.getenv(info.get("env_key", ""), "") if info else "",
            "endpoint": os.getenv(info.get("env_endpoint", ""), "") or info.get("endpoint", ""),
            "model_id": os.getenv(info.get("env_model", ""), "") or default_model,
        }

    @classmethod
    def load(cls) -> None:
        """加载配置：settings.json 优先，缺失的字段由环境变量 / .env / 默认值补齐"""
        if load_dotenv is not None:
            load_dotenv(os.path.join(get_app_dir(), ".env"))
            load_dotenv()  # 当前工作目录

        data = _read_json(cls.config_file(), {})
        if not isinstance(data, dict):
            data = {}

        providers: dict[str, dict] = {}
        saved = data.get("providers")
        if isinstance(saved, dict):
            for key, value in saved.items():
                if isinstance(value, dict):
                    providers[key] = {
                        "api_key": str(value.get("api_key", "")),
                        "endpoint": str(value.get("endpoint", "")),
                        "model_id": str(value.get("model_id", "")),
                    }
        else:
            # 兼容 v1.3 及更早的格式：provider_keys + 全局 model_endpoint/model_id
            old_provider = data.get("provider", DEFAULT_PROVIDER)
            for key, api_key in (data.get("provider_keys") or {}).items():
                providers[key] = {"api_key": str(api_key), "endpoint": "", "model_id": ""}
            if data.get("api_key") and old_provider not in providers:
                providers[old_provider] = {"api_key": str(data["api_key"]), "endpoint": "", "model_id": ""}
            if old_provider in providers:
                providers[old_provider]["endpoint"] = str(data.get("model_endpoint", ""))
                providers[old_provider]["model_id"] = str(data.get("model_id", ""))

        # 空字段用环境变量 / 默认值补齐
        for key in MODEL_PROVIDERS:
            entry = providers.setdefault(key, {"api_key": "", "endpoint": "", "model_id": ""})
            defaults = cls._env_defaults(key)
            for field, value in defaults.items():
                if not entry.get(field):
                    entry[field] = value

        provider = data.get("provider") or os.getenv("MODEL_PROVIDER", DEFAULT_PROVIDER)
        cls._provider = provider if provider in providers else DEFAULT_PROVIDER
        cls._providers = providers
        cls._auto_start = bool(data.get("auto_start", False))
        cls._auto_recognize = bool(data.get("auto_recognize", False))
        cls._auto_copy_latex = bool(data.get("auto_copy_latex", False))

    @classmethod
    def save(cls) -> None:
        """保存当前配置到 settings.json"""
        data = {
            "version": 2,
            "provider": cls._provider,
            "providers": cls._providers,
            "auto_start": cls._auto_start,
            "auto_recognize": cls._auto_recognize,
            "auto_copy_latex": cls._auto_copy_latex,
        }
        _atomic_write_json(cls.config_file(), data)

    # ---------- 提供商 ----------

    @classmethod
    def get_provider(cls) -> str:
        return cls._provider

    @classmethod
    def set_provider(cls, provider: str) -> None:
        cls._provider = provider

    @classmethod
    def get_provider_config(cls, provider: str | None = None) -> dict:
        provider = provider or cls._provider
        return dict(cls._providers.get(provider) or cls._env_defaults(provider))

    @classmethod
    def set_provider_config(cls, provider: str, api_key: str, endpoint: str, model_id: str) -> None:
        cls._providers[provider] = {
            "api_key": api_key.strip(),
            "endpoint": endpoint.strip(),
            "model_id": model_id.strip(),
        }

    @classmethod
    def get_provider_name(cls, provider: str | None = None) -> str:
        provider = provider or cls._provider
        return MODEL_PROVIDERS.get(provider, {}).get("name", provider)

    @classmethod
    def get_model_display_name(cls) -> str:
        model_id = cls.get_provider_config().get("model_id", "")
        models = MODEL_PROVIDERS.get(cls._provider, {}).get("models", {})
        return models.get(model_id, model_id)

    @classmethod
    def is_configured(cls) -> bool:
        cfg = cls.get_provider_config()
        return bool(cfg.get("api_key") and cfg.get("endpoint") and cfg.get("model_id"))

    @classmethod
    def snapshot(cls) -> ApiSettings:
        cfg = cls.get_provider_config()
        return ApiSettings(
            provider=cls._provider,
            api_key=cfg.get("api_key", ""),
            endpoint=cfg.get("endpoint", ""),
            model_id=cfg.get("model_id", ""),
        )

    # ---------- 行为选项 ----------

    @classmethod
    def get_auto_recognize(cls) -> bool:
        return cls._auto_recognize

    @classmethod
    def set_auto_recognize(cls, enabled: bool) -> None:
        cls._auto_recognize = bool(enabled)

    @classmethod
    def get_auto_copy_latex(cls) -> bool:
        return cls._auto_copy_latex

    @classmethod
    def set_auto_copy_latex(cls, enabled: bool) -> None:
        cls._auto_copy_latex = bool(enabled)

    # ---------- 开机自启动 ----------

    @staticmethod
    def auto_start_supported() -> bool:
        return sys.platform == "win32"

    @classmethod
    def get_auto_start(cls) -> bool:
        return cls._auto_start

    @classmethod
    def set_auto_start(cls, enabled: bool) -> bool:
        """
        设置开机自启动（写入 HKCU\\...\\Run）。
        Returns: 是否成功
        """
        if not cls.auto_start_supported():
            cls._auto_start = False
            return not enabled
        ok = cls._update_registry(enabled)
        if ok:
            cls._auto_start = enabled
        return ok

    @staticmethod
    def _startup_command() -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}" --minimized'
        # 源码运行：优先用 pythonw.exe，避免开机弹出黑色控制台窗口
        python = sys.executable
        pythonw = os.path.join(os.path.dirname(python), "pythonw.exe")
        if os.path.isfile(pythonw):
            python = pythonw
        script = os.path.join(get_app_dir(), "main.py")
        return f'"{python}" "{script}" --minimized'

    @classmethod
    def _update_registry(cls, enabled: bool) -> bool:
        import winreg  # 仅 Windows 可用

        reg_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_SET_VALUE) as key:
                if enabled:
                    winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cls._startup_command())
                else:
                    try:
                        winreg.DeleteValue(key, APP_NAME)
                    except FileNotFoundError:
                        pass
            return True
        except OSError as e:
            log.error("更新注册表失败: %s", e)
            return False

    # ---------- 历史记录 ----------

    @classmethod
    def get_history(cls) -> list[dict]:
        history = _read_json(cls.history_file(), [])
        return [r for r in history if isinstance(r, dict)] if isinstance(history, list) else []

    @classmethod
    def add_history(cls, latex: str, word: str) -> None:
        if not latex.strip():
            return
        history = cls.get_history()
        history.insert(0, {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "latex": latex,
            "word": word,
        })
        try:
            _atomic_write_json(cls.history_file(), history[:MAX_HISTORY])
        except OSError as e:
            log.error("保存历史记录失败: %s", e)

    @classmethod
    def clear_history(cls) -> None:
        _atomic_write_json(cls.history_file(), [])

    @classmethod
    def get_history_count(cls) -> int:
        return len(cls.get_history())


Config.load()
