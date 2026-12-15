"""
API 请求模块

在 QThread 中调用 OpenAI 兼容的 /chat/completions 接口，避免界面卡顿：
- RecognizeWorker：图片 -> LaTeX + MathML
- MathMLWorker：LaTeX 文本 -> MathML

本文件由 AI 编写，详见 README 中的「AI 生成声明」。
"""

from __future__ import annotations

import base64
import logging

import requests
from PySide6.QtCore import QThread, Signal

from config import ApiSettings, Config
from formula_utils import extract_mathml, latex_to_mathml, parse_recognition_response

log = logging.getLogger(__name__)


class ApiError(Exception):
    """可直接展示给用户的 API 错误"""


def _short(text: str, limit: int = 500) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + " …"


_HTTP_HINTS = {
    400: "请求参数有误，请确认所选模型支持图片输入。",
    401: "API Key 无效或已过期，请在设置中检查。",
    403: "没有访问该模型的权限，请确认已在控制台开通该模型。",
    404: "接口地址或模型 ID 不存在，请在设置中检查。",
    429: "请求过于频繁或额度不足，请稍后重试或检查账户余额。",
}


def chat_completion(settings: ApiSettings, messages: list, max_tokens: int = 4096) -> str:
    """
    调用 OpenAI 兼容的 chat/completions 接口，返回回复文本。

    Raises:
        ApiError: 任何失败都会转换为带中文说明的 ApiError
    """
    if not (settings.api_key and settings.endpoint and settings.model_id):
        raise ApiError("API 未配置完整，请在「设置」中填写 API Key、接口地址和模型 ID。")

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.api_key}",
    }
    payload = {
        "model": settings.model_id,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": max_tokens,
    }

    try:
        resp = requests.post(settings.endpoint, headers=headers, json=payload,
                             timeout=settings.timeout)
    except requests.exceptions.Timeout:
        raise ApiError(f"请求超时（{settings.timeout} 秒），请检查网络或稍后重试。") from None
    except requests.exceptions.ConnectionError:
        raise ApiError("网络连接失败，请检查网络设置或接口地址。") from None
    except requests.exceptions.RequestException as e:
        raise ApiError(f"请求失败：{e}") from None

    if resp.status_code >= 400:
        hint = _HTTP_HINTS.get(resp.status_code, "")
        if resp.status_code >= 500:
            hint = "服务端错误，请稍后重试。"
        raise ApiError(f"HTTP {resp.status_code}：{hint}\n\n服务器返回：{_short(resp.text)}")

    try:
        data = resp.json()
    except ValueError:
        raise ApiError(f"接口返回的不是 JSON：\n{_short(resp.text)}") from None

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ApiError(f"接口返回格式异常：\n{_short(str(data))}") from None

    # 部分接口会把 content 返回为分段列表
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    if not content or not str(content).strip():
        raise ApiError("模型返回了空内容，请重试或更换模型。")
    return str(content)


class RecognizeWorker(QThread):
    """图片识别线程：图片 -> {"latex", "word"}"""

    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, image_png: bytes, settings: ApiSettings, parent=None):
        super().__init__(parent)
        self.image_png = image_png
        self.settings = settings

    def run(self):
        try:
            image_b64 = base64.b64encode(self.image_png).decode("ascii")
            messages = [{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
                    {"type": "text", "text": Config.PROMPT_TEMPLATE},
                ],
            }]
            content = chat_completion(self.settings, messages)

            result = parse_recognition_response(content)
            if result is None:
                raise ApiError(f"无法从模型回复中解析出公式。\n\n原始回复：\n{_short(content, 1000)}")

            # 模型没给 MathML（或给的不是 MathML）时，用本地库从 LaTeX 生成
            word = extract_mathml(result["word"]) if result["word"] else ""
            if not word:
                try:
                    word = latex_to_mathml(result["latex"])
                except Exception as e:
                    log.info("本地生成 MathML 失败: %s", e)
                    word = ""
            result["word"] = word
            self.succeeded.emit(result)
        except ApiError as e:
            self.failed.emit(str(e))
        except Exception as e:  # 兜底，避免线程异常静默丢失
            log.exception("识别失败")
            self.failed.emit(f"识别失败：{e}")


class MathMLWorker(QThread):
    """LaTeX -> MathML 线程（用于手动编辑 LaTeX 后让模型重新生成 MathML）"""

    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, latex: str, settings: ApiSettings, parent=None):
        super().__init__(parent)
        self.latex = latex
        self.settings = settings

    def run(self):
        try:
            prompt = Config.MATHML_PROMPT_TEMPLATE.replace("{latex}", self.latex)
            content = chat_completion(self.settings, [{"role": "user", "content": prompt}])
            mathml = extract_mathml(content)
            if not mathml:
                raise ApiError(f"模型未返回有效的 MathML。\n\n原始回复：\n{_short(content, 1000)}")
            self.succeeded.emit(mathml)
        except ApiError as e:
            self.failed.emit(str(e))
        except Exception as e:
            log.exception("MathML 生成失败")
            self.failed.emit(f"MathML 生成失败：{e}")
