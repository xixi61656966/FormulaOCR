"""
公式处理工具函数（纯 Python，不依赖 Qt，便于单元测试）

- LaTeX 多行拆分 / 预处理
- LaTeX → PNG 渲染（matplotlib mathtext）
- LaTeX → MathML 本地转换（latex2mathml）
- MathML 清理（兼容 Word 粘贴）
- 解析大模型返回的识别结果

本文件由 AI 编写，详见 README 中的「AI 生成声明」。
"""

from __future__ import annotations

import html
import io
import json
import logging
import re

log = logging.getLogger(__name__)

MATHML_NS = "http://www.w3.org/1998/Math/MathML"

# LaTeX 换行符 \\（可带可选间距参数，如 \\[2pt]）
_LINE_BREAK_RE = re.compile(r"\\\\(?:\s*\[[^\]]*\])?")
# \begin{env} / \end{env}
_ENV_RE = re.compile(r"\\(begin|end)\s*\{([^}]*)\}")


# ============================================================
# LaTeX 预处理
# ============================================================

def strip_math_delimiters(latex: str) -> str:
    """去掉公式首尾的数学定界符：$$...$$、$...$、\\[...\\]、\\(...\\)"""
    s = latex.strip()
    for left, right in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
        if len(s) >= len(left) + len(right) and s.startswith(left) and s.endswith(right):
            return s[len(left):len(s) - len(right)].strip()
    return s


def split_top_level_lines(tex: str) -> list[str]:
    """
    按「顶层」换行拆分公式：真实换行符和 LaTeX 的 \\\\ 都视为换行。

    位于 \\begin{...} ... \\end{...} 环境内部的 \\\\ 和换行不拆分
    （例如矩阵、cases 中的换行属于环境本身），环境内的换行符替换为空格。
    """
    lines: list[str] = []
    buf: list[str] = []
    depth = 0
    i = 0
    n = len(tex)

    while i < n:
        m = _ENV_RE.match(tex, i)
        if m:
            depth = depth + 1 if m.group(1) == "begin" else max(depth - 1, 0)
            buf.append(m.group(0))
            i = m.end()
            continue

        if depth == 0:
            m = _LINE_BREAK_RE.match(tex, i)
            if m:
                lines.append("".join(buf))
                buf = []
                i = m.end()
                continue
            if tex[i] == "\n":
                lines.append("".join(buf))
                buf = []
                i += 1
                continue
            if tex[i] == "\r":
                i += 1
                continue
        else:
            if tex.startswith("\\\\", i):
                buf.append("\\\\")
                i += 2
                continue
            if tex[i] in "\r\n":
                buf.append(" ")
                i += 1
                continue

        # 转义字符（如 \{ \% \\ 已在上面处理）作为整体复制，避免被误判
        if tex[i] == "\\" and i + 1 < n and not tex[i + 1].isalpha():
            buf.append(tex[i:i + 2])
            i += 2
            continue

        buf.append(tex[i])
        i += 1

    lines.append("".join(buf))
    return [line.strip() for line in lines if line.strip()]


# matplotlib mathtext 不支持的「对齐类」环境：渲染预览时去掉外壳，按行堆叠
_ALIGN_ENVS = (
    "align", "align*", "aligned", "alignat", "alignat*", "alignedat",
    "gather", "gather*", "gathered", "equation", "equation*",
    "split", "multline", "multline*", "eqnarray", "eqnarray*",
    "flalign", "flalign*",
)
_ALIGN_ENV_RE = re.compile(
    r"\\(?:begin|end)\s*\{(?:%s)\}(?:\{\d+\})?" % "|".join(re.escape(e) for e in _ALIGN_ENVS)
)


def latex_lines_for_render(latex: str) -> list[str]:
    """把 LaTeX 预处理为适合 matplotlib mathtext 渲染的若干行"""
    tex = strip_math_delimiters(latex)
    tex = _ALIGN_ENV_RE.sub(" ", tex)
    tex = re.sub(r"\\(?:label|tag)\*?\s*\{[^}]*\}", "", tex)
    tex = re.sub(r"\\(?:nonumber|notag|displaystyle|textstyle)\b", "", tex)
    lines = split_top_level_lines(tex)
    # 去掉对齐符 &（保留转义的 \&）
    lines = [re.sub(r"(?<!\\)&", " ", line).strip() for line in lines]
    return [line for line in lines if line]


# ============================================================
# LaTeX → PNG（matplotlib）
# ============================================================

def render_latex_to_png(latex: str, dpi: int = 150, fontsize: int = 16,
                        line_spacing: float = 0.6) -> tuple[bytes | None, list[str]]:
    """
    使用 matplotlib mathtext 将 LaTeX 渲染为 PNG。

    支持多行（回车或 \\\\ 换行）。某一行 mathtext 无法解析时，该行会以纯文本形式
    显示，不会让整张图渲染失败。

    Args:
        latex: LaTeX 公式
        dpi: 渲染分辨率
        fontsize: 字号（pt）
        line_spacing: 行间距，相对字号的倍数

    Returns:
        (png 字节, 渲染失败而降级为纯文本的行列表)；完全无法渲染时 png 为 None
    """
    lines = latex_lines_for_render(latex)
    if not lines:
        return None, []

    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as e:  # pragma: no cover - 依赖缺失
        log.error("matplotlib 不可用: %s", e)
        return None, lines

    failed: list[str] = []
    try:
        fig = Figure(figsize=(6, 2), dpi=dpi, facecolor="white")
        canvas = FigureCanvasAgg(fig)
        renderer = canvas.get_renderer()

        measured = []  # [(artist, height_px)]
        max_w = 0.0
        for line in lines:
            t = fig.text(0.5, 0.5, f"${line}$", fontsize=fontsize,
                         ha="center", va="center")
            try:
                bbox = t.get_window_extent(renderer)
            except Exception as e:  # mathtext 解析失败 -> 降级为纯文本
                log.info("mathtext 无法解析 %r: %s", line, e)
                t.remove()
                failed.append(line)
                t = fig.text(0.5, 0.5, line, fontsize=fontsize * 0.8,
                             ha="center", va="center", family="monospace",
                             color="#b00020", parse_math=False)
                bbox = t.get_window_extent(renderer)
            measured.append((t, bbox.height))
            max_w = max(max_w, bbox.width)

        gap = fontsize * line_spacing * dpi / 72.0
        content_h = sum(h for _, h in measured) + gap * (len(measured) - 1)
        pad = 0.15 * dpi
        fig_w = max(max_w + 2 * pad, 2 * dpi)
        fig_h = max(content_h + 2 * pad, 0.6 * dpi)
        fig.set_size_inches(fig_w / dpi, fig_h / dpi)

        # 从上到下逐行放置（Figure 坐标为 0~1 的比例）
        top = fig_h - (fig_h - content_h) / 2.0
        for t, h in measured:
            t.set_y((top - h / 2.0) / fig_h)
            top -= h + gap

        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi, facecolor="white")
        return buf.getvalue(), failed
    except Exception as e:
        log.exception("LaTeX 渲染失败: %s", e)
        return None, lines


# ============================================================
# LaTeX → MathML（本地）
# ============================================================

_MATH_OPEN_RE = re.compile(r"^\s*<math\b[^>]*>", re.IGNORECASE)
_MATH_CLOSE_RE = re.compile(r"</math>\s*$", re.IGNORECASE)


def _strip_math_root(mathml: str) -> str:
    return _MATH_CLOSE_RE.sub("", _MATH_OPEN_RE.sub("", mathml.strip()))


def latex_to_mathml(latex: str) -> str:
    """
    使用 latex2mathml 在本地把 LaTeX 转为 MathML。

    多行公式逐行转换后用 <mtable> 堆叠。

    Raises:
        ValueError: 公式为空或无法转换
    """
    import latex2mathml.converter as converter

    tex = strip_math_delimiters(latex)
    lines = split_top_level_lines(tex)
    if not lines:
        raise ValueError("公式为空")

    try:
        if len(lines) == 1:
            return converter.convert(lines[0])
        rows = "".join(
            f"<mtr><mtd>{_strip_math_root(converter.convert(line))}</mtd></mtr>"
            for line in lines
        )
    except Exception as e:  # latex2mathml 会抛出各种异常
        raise ValueError(f"latex2mathml 无法解析该公式：{e}") from e

    return (
        f'<math xmlns="{MATHML_NS}" display="block">'
        f'<mtable columnalign="left">{rows}</mtable>'
        "</math>"
    )


# ============================================================
# MathML 清理
# ============================================================

_XML_ENTITIES = {"lt", "gt", "amp", "quot", "apos"}


def _replace_named_entity(m: re.Match) -> str:
    name = m.group(1)
    if name in _XML_ENTITIES:
        return m.group(0)
    decoded = html.unescape(m.group(0))
    return decoded if decoded != m.group(0) else m.group(0)


def clean_mathml_for_word(mathml: str) -> str:
    """
    清理 MathML 以便粘贴到 Word：
    - 整体被 HTML 转义（&lt;math...）时反转义
    - 去掉 mml: 命名空间前缀
    - 去掉模型输出里多余的 \\" 转义
    - 把 HTML 命名实体（如 &alpha;）转成字符，保留 XML 必需的 &lt; &gt; &amp;
    - 确保根元素带有 MathML 命名空间
    """
    s = mathml.strip()
    if not s:
        return s
    s = s.replace('\\"', '"')
    if s.lower().startswith("&lt;math"):
        s = html.unescape(s)
    s = re.sub(r"<(/?)mml:", r"<\1", s)
    s = re.sub(r"\bxmlns:mml=", "xmlns=", s)
    s = re.sub(r"&([A-Za-z][A-Za-z0-9]*);", _replace_named_entity, s)
    if re.match(r"<math\b(?![^>]*\bxmlns=)", s):
        s = s.replace("<math", f'<math xmlns="{MATHML_NS}"', 1)
    return s


def extract_mathml(content: str) -> str:
    """从模型回复中提取 <math>...</math>，找不到返回空字符串"""
    if not content:
        return ""
    text = strip_code_fences(strip_think_blocks(content))
    m = re.search(r"<(?:mml:)?math\b[\s\S]*?</(?:mml:)?math>", text, re.IGNORECASE)
    if m:
        return m.group(0).strip()
    m = re.search(r"&lt;math\b[\s\S]*?&lt;/math&gt;", text, re.IGNORECASE)
    if m:
        return html.unescape(m.group(0)).strip()
    return ""


# ============================================================
# 解析模型返回
# ============================================================

def strip_think_blocks(text: str) -> str:
    """去掉推理模型输出的 <think>...</think> 段落"""
    return re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()


def strip_code_fences(text: str) -> str:
    """若文本中含有 ``` 代码块，取第一个代码块的内容；否则原样返回"""
    m = re.search(r"```[\w-]*\s*\n?([\s\S]*?)```", text)
    return m.group(1).strip() if m else text.strip()


# JSON 中被误解析的 LaTeX 命令：模型没有把 \ 写成 \\ 时，\frac 会变成「换页符+rac」
_CORRUPT_CTRL_RE = re.compile(r"[\x08\x0c\t\r]")
_CORRUPT_NL_RE = re.compile(
    r"\n(?:abla|eq|eg|e|ot|ewline|exists|ni|i|u|leq|geq|mid|subseteq|supseteq|"
    r"parallel|cong|sim|rightarrow|leftarrow|Rightarrow|Leftarrow|leftrightarrow|"
    r"earrow|warrow|vdash|ormalsize)(?![A-Za-z])"
)


def _looks_corrupted(latex: str) -> bool:
    return bool(_CORRUPT_CTRL_RE.search(latex) or _CORRUPT_NL_RE.search(latex))


def _escape_latex_backslashes(json_text: str) -> str:
    """把 JSON 文本中「单个反斜杠 + 字母」改成双反斜杠（\\uXXXX 除外）"""
    return re.sub(r"(?<!\\)\\(?=[A-Za-z])(?!u[0-9a-fA-F]{4})", r"\\\\", json_text)


def _loads_object(text: str) -> dict | None:
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


def _from_obj(obj: dict | None) -> dict | None:
    if not obj or "latex" not in obj:
        return None
    latex = obj.get("latex")
    word = obj.get("word", obj.get("mathml", ""))
    return {
        "latex": "" if latex is None else str(latex),
        "word": "" if word is None else str(word),
    }


def _parse_json_candidate(text: str) -> dict | None:
    result = _from_obj(_loads_object(text))
    if result is not None and not _looks_corrupted(result["latex"]):
        return result
    # 严格解析失败或结果疑似被转义破坏 -> 补全反斜杠后重试
    fixed = _from_obj(_loads_object(_escape_latex_backslashes(text)))
    return fixed or result


def _json_string_field(text: str, key: str) -> str | None:
    m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % re.escape(key), text, re.S)
    if not m:
        return None
    raw = m.group(1)
    for candidate in (raw, _escape_latex_backslashes(raw)):
        try:
            value = json.loads(f'"{candidate}"')
        except (json.JSONDecodeError, ValueError):
            continue
        if not _looks_corrupted(value):
            return value
    return raw.replace("\\\\", "\\").replace('\\"', '"')


def parse_recognition_response(content: str) -> dict | None:
    """
    解析识别接口返回的文本，提取 {"latex": ..., "word": ...}。

    兼容：markdown 代码块包裹、前后多余文字、<think> 推理段落、
    模型未正确转义 LaTeX 反斜杠等情况。word 字段缺失时返回空字符串，
    由调用方用本地转换补齐。

    Returns:
        {"latex": str, "word": str}；无法解析返回 None
    """
    if not content or not content.strip():
        return None

    text = strip_code_fences(strip_think_blocks(content))

    candidates = [text]
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        candidates.append(text[first:last + 1])

    for cand in candidates:
        result = _parse_json_candidate(cand)
        if result is not None and result["latex"].strip():
            return result

    # 兜底：逐字段正则提取（JSON 整体不合法时，如 MathML 中有未转义的引号）
    latex = _json_string_field(text, "latex")
    if latex and latex.strip():
        word = _json_string_field(text, "word") or ""
        return {"latex": latex, "word": word}

    return None
