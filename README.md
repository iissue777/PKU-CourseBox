<div align="center">

<img src="assets/燕园课匣_icon.jpg" alt="燕园课匣 Logo" width="128" height="128" style="border-radius: 26px;" />

# 燕园课匣 · PKU-CourseBox

**北京大学教学网（`course.pku.edu.cn`）课件与课堂回放视频增量同步工具**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-PyWebView-009688?style=flat-square)](https://fastapi.tiangolo.com/)
[![Platform](https://img.shields.io/badge/Platform-Windows%2064--bit-0078D6?style=flat-square)](https://github.com/)
[![License](https://img.shields.io/badge/License-MIT-9B0014?style=flat-square)](#免责声明与许可)

</div>

---

## ✨ 核心特性

- **安全 IAAA 内置登录**：内置 WebView 原生完成北京大学统一身份认证（兼容二次验证），仅提取内存会话 Cookie，**绝不保存明文密码**；支持会话过期自动暂停与续传。
- **按学期筛选与课程内精细挑选**：
  - 按学期分组筛选课程，支持整学期批量增量同步；
  - 进入单门课程即可按 **所有 / PDF / PPT / Word / 其他 / 仅未下载** 分类筛选，自动并发探测无后缀课件的真实文件类型，支持 **多选批量下载** 与 **单文件单独下载**。
- **教学视频回放高速下载与本地封装**：
  - 完整对接北大教学网 `videoList.action` 与智云课堂回放接口；
  - 优先直连校园网绕过代理限速，支持 **6 线程并发拉取 HLS 分片** 与 **4 线程 HTTP Range 分块下载**，内置 FFmpeg 本地极速无损封装为 `.mp4`；
  - 可选开启 **自动提取 MP3 音轨**，方便配合 AI 工具进行语音转写与课程笔记整理。
- **纯净本地归档**：自动清洗课程冗长编号前缀，按 `学期 / 课程名 / 栏目` 归档，通过 SQLite 记录增量状态，断点续传与 `.part` 原子写入杜绝损坏文件。
- **现代学术风桌面 UI**：燕园红 + 暖灰纸感设计，支持亮色 / 深色主题一键切换与 WebSocket 实时网速/进度展示。

---

## 🚀 快速使用（绿色免安装版）

1. 前往本仓库右侧 **[Releases](../../releases)** 页面，下载最新版本的 **`燕园课匣_PKU-CourseBox_v1.0_Win64绿色版.zip`**；
2. 将压缩包完整解压至任意本地文件夹（无需安装 Python 或 FFmpeg）；
3. 双击运行 **`燕园课匣.exe`**；
4. 点击右上角 **「内置窗口登录 IAAA」** 完成登录 → 点击 **「刷新课程」** → 挑选学期/课程及课件视频即可开始下载。

---

## 🛠️ 源码运行与本地打包

```powershell
# 1. 创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. 启动原生桌面窗口（默认）
.\.venv\Scripts\python.exe run_app.py

# 或：以浏览器 WebUI 启动
.\.venv\Scripts\python.exe run_app.py --web

# 3. 运行单元测试
.\.venv\Scripts\pytest.exe -v

# 4. 打包 Windows 绿色免安装版压缩包（输出至 release/）
.\build_exe.ps1
```

---

## 📂 项目结构

```text
PKU-CourseBox/
├── run_app.py                 # 统一启动入口（桌面窗 / WebUI / CLI）
├── build_exe.ps1              # 一键打包绿色免安装压缩包脚本
├── assets/                    # 应用图标（1024px JPG & 多尺寸 ICO）
├── web/                       # 零构建现代学术风前端（亮/暗色主题）
├── pku_sync/
│   ├── config.py              # 配置模型与持久化
│   ├── infra/                 # 校园网直连 HTTP 客户端、限流器、FFmpeg 封装
│   ├── providers/             # IAAA 会话校验、Blackboard 课件树、智云课堂回放
│   ├── engine/                # 断点续传下载器、并发 HLS/Range 下载、任务调度器
│   ├── storage/               # SQLite 增量状态库、路径清洗与后缀推断
│   ├── server/                # FastAPI REST API + WebSocket 实时推送
│   └── desktop/               # PyWebView 原生窗口与内置 IAAA 登录窗
└── tests/                     # 16 项自动化单元测试
```

---

## ⚖️ 免责声明与许可

- 本工具仅用于同步**本人已选修课程**的个人离线学习备份，不存储明文密码，不绕过任何权限控制或 DRM 加密（遇受保护流自动跳过）。
- 所有教学课件与课堂实录视频版权归北京大学及授课教师所有，请严格遵守学校相关规定，**禁止二次传播或商业用途**。
- 本项目源码基于 MIT License 开源。
