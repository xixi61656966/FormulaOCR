# FormulaOCR 📐

一个桌面端数学公式识别工具：**复制公式截图 → 一键识别为 LaTeX 和 Word 公式（MathML）**。

基于 PySide6 构建，调用视觉大模型（火山引擎/豆包、阿里/通义千问，或任意 OpenAI 兼容接口）识别印刷体和手写公式，并在本地渲染预览。

> [!IMPORTANT]
> ## 🤖 AI 生成声明
>
> **本项目的代码由 AI 编写和重构**，包括程序源码、单元测试、打包脚本和本文档。
> 项目发起人负责需求、试用和发布。
>
> AI 编写的代码可能有尚未发现的缺陷。请在使用前自行审阅，尤其是涉及 API Key 存储和注册表（开机自启动）的部分。
> 欢迎通过 Issue / PR 反馈问题。

---

## ✨ 功能

- **多种输入方式**：自动读取剪贴板截图，也支持 `Ctrl+V` 粘贴、拖入图片文件或点击「打开图片」
- **识别为 LaTeX + MathML**：MathML 复制后可在 Word 中直接 `Ctrl+V` 粘贴为可编辑公式
- **实时渲染预览**：用 matplotlib 渲染 LaTeX，支持多行公式（回车或 `\\` 换行）
- **手动修正**：编辑 LaTeX 后可重新渲染，并通过以下两种方式同步 MathML：
  - 🔁 本地转换（latex2mathml，瞬时、免费）
  - 🤖 API 精修（调用模型，更准确）
- **多模型提供商**：豆包、通义千问，或其他 OpenAI 兼容的 `/chat/completions` 接口（需支持图片输入）
- **效率选项**：复制图片后自动识别、识别完成后自动复制 LaTeX（默认关闭）
- **历史记录**：保存最近 100 条结果，双击可载入
- **系统托盘 + 开机自启动**（开机自启动仅支持 Windows），单实例运行

## 🚀 快速开始

需要 **Python 3.10+**（建议 3.12）。

先克隆或下载本仓库（GitHub 页面上的「Code → Download ZIP」），然后在项目目录中运行：

```bash
python -m pip install -r requirements.txt
python main.py
```

首次运行时，点右上角「⚙️ 设置」，选择模型提供商并填写 API Key：

| 提供商 | 获取 API Key | 默认模型 |
|---|---|---|
| 火山引擎/豆包 | 火山引擎方舟控制台 | `doubao-1-5-vision-pro-32k-250115` |
| 阿里/通义千问 | [阿里云百炼](https://bailian.console.aliyun.com) | `qwen3-vl-plus` |
| 其他 OpenAI 兼容接口 | 对应服务商 | 手动填写（需支持图片输入） |

模型 ID 下拉框可以直接输入，换成服务商提供的其他视觉模型。

### 使用流程

1. 用任意截图工具截取公式（截图会进入剪贴板），程序自动显示截图
2. 点「🔍 开始识别」（或按 `Ctrl+Enter`）
3. 在「LaTeX 源码」框中检查结果，需要时手动修改，再点「🔄 重新渲染」
4. 点「📋 复制 LaTeX」，或点「📋 复制公式」后在 Word 中粘贴

### 快捷键

| 快捷键 | 作用 |
|---|---|
| `Ctrl+V` | 从剪贴板粘贴图片（焦点在文本框时为普通粘贴） |
| `Ctrl+O` | 打开图片文件 |
| `Ctrl+Enter` | 开始识别 |

## 🔒 配置与隐私

- API Key 以**明文**保存在本机配置文件中，不会上传到任何地方（只发给你选择的模型服务商）
- 配置和历史记录的保存位置：
  - Windows：`%APPDATA%\FormulaOCR\`
  - macOS：`~/Library/Application Support/FormulaOCR/`
  - Linux：`~/.config/FormulaOCR/`
  - **便携模式**：如果程序目录下已有 `settings.json`，就直接使用程序目录
  - 也可以用环境变量 `FORMULAOCR_HOME` 指定保存目录
- 也支持通过环境变量 / `.env` 文件配置，详见 [`.env.example`](.env.example)
- `settings.json`、`history.json`、`.env` 已加入 `.gitignore`，**请勿提交到公开仓库**
- 识别时，截图会发送给你选择的模型服务商

## 📦 打包为 exe（Windows）

```bash
python -m pip install pyinstaller
python build.py        # 或双击 build.bat
```

打包结果在 `dist/FormulaOCR/FormulaOCR.exe`。

## 🧪 测试

```bash
python -m unittest discover -s tests -v
```

测试覆盖不依赖界面的部分：LaTeX 多行拆分、渲染、MathML 转换与清理，以及模型返回结果的解析。

## 📁 项目结构

```
FormulaOCR/
├── main.py            # 界面：主窗口、设置对话框、托盘、单实例
├── api_handler.py     # API 请求（QThread）：图片识别、LaTeX→MathML
├── config.py          # 配置、模型提供商、开机自启动、历史记录
├── formula_utils.py   # 纯函数：LaTeX 预处理/渲染、MathML 转换与清理、结果解析
├── tests/             # 单元测试
├── build.py / build.bat
├── icon.png / icon.ico
├── requirements.txt
└── .env.example
```

## ⚠️ 已知限制

- 渲染预览使用 matplotlib mathtext，只支持 LaTeX 的一个子集。`\begin{pmatrix}` 等环境无法预览，会以原文显示，但不影响 LaTeX 本身的正确性
- 本地 latex2mathml 转换不支持部分复杂语法，此时可用「🤖 API 精修」
- 识别准确率取决于所选模型

## 📝 更新日志

见 [CHANGELOG.md](CHANGELOG.md)。

## 📄 许可证

[MIT](LICENSE)
