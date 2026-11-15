<div align="center">

# 沉浸式 AI 学习教练

**Immersive AI Learning Coach**

把看过的内容，变成讲得清、练得会、记得住的知识。

[![许可：MIT](https://img.shields.io/badge/许可-MIT-64748b?style=flat-square)](LICENSE)
[![Agent：LangGraph](https://img.shields.io/badge/Agent-LangGraph-0f766e?style=flat-square)](#agent-架构)
[![后端：FastAPI](https://img.shields.io/badge/后端-FastAPI-009688?style=flat-square)](backend)
[![前端：React 19](https://img.shields.io/badge/前端-React_19-149eca?style=flat-square)](BillNote_frontend)
[![桌面：Tauri 2](https://img.shields.io/badge/桌面-Tauri_2-92400e?style=flat-square)](BillNote_frontend/src-tauri)

[核心能力](#核心能力) · [Agent 架构](#agent-架构) · [快速开始](#快速开始) · [开发导航](#开发导航) · [演进方向](#演进方向)

</div>

---

沉浸式 AI 学习教练是一款围绕个人学习过程构建的 Agent 应用。它将视频笔记、学习规划、交互教学、知识整理和间隔复习连接起来，让资料从一次阅读，逐步沉淀为可以调用的知识。

项目采用 **LangGraph 状态图 + 业务工具调用 + 本地知识检索**。模型负责理解与教学，应用负责状态、资料、权限与结果的一致性；用户可以在学习过程中确认路线、参与练习、审阅知识笔记，并继续未完成的学习。

## 核心能力

| 学习环节 | 能力 |
| --- | --- |
| 获取资料 | 解析 Bilibili、YouTube、抖音、快手及本地媒体，结合字幕或语音转写生成结构化 Markdown 笔记，支持截图、时间戳与思维导图。 |
| 理清目标 | 围绕已有资料和用户目标进行引导，分析内容、组织课程单元，生成可确认的学习路线。 |
| 边学边练 | 通过讲解、示例、选择题、练习、总结与反馈推进教学，结合回答调整后续学习。 |
| 找到依据 | 检索笔记与转录内容，结合来源版本和行号定位证据；普通笔记问答支持围绕资料继续追问。 |
| 整理知识 | 将学习过程沉淀为知识笔记，支持变更对比、疑点审阅与确认发布，持续积累个人知识。 |
| 巩固记忆 | 管理经验、方法、知识与推断四类长期记忆，结合掌握证据和间隔复习安排后续任务。 |
| 管理过程 | 提供任务状态、历史记录、模型配置、调用费用与运行观测，支持桌面端资料管理和浏览器扩展采集。 |

> **运行形态**：基础 Web 模式用于视频笔记与资料问答；完整学习教练通过 Windows 桌面集成连接独立 Agent 服务、文件 MCP 和本地资料库。对应的环境准备见[快速开始](#快速开始)。

## 从资料到掌握

```mermaid
flowchart LR
    A[视频 / 本地媒体] --> B[转写与结构化笔记]
    B --> C[目标引导与路线确认]
    C --> D[讲解 · 示例 · 练习]
    D --> E[回答与反馈]
    E --> D
    E --> F[知识笔记审阅]
    F --> G[长期记忆与间隔复习]
    G --> D
```

学习路线、教学活动和知识笔记均有明确状态。Agent 在需要用户选择或确认时等待输入，后续从对应状态继续，形成持续的学习过程。

## Agent 架构

```mermaid
flowchart TB
    UI[React 学习界面 / Tauri 桌面端] --> API[FastAPI 业务接口]
    EXT[Vue 浏览器扩展] --> API
    API --> MEDIA[下载 · 转写 · 笔记生成]
    API --> BRIDGE[学习服务桥接]
    BRIDGE --> GRAPH[LangGraph 学习主图]
    GRAPH --> FLOW[引导 · 备课 · 教学 · 整理 · 复习]
    FLOW --> LOOP[规划 → 模型 → 工具执行 → 校正]
    LOOP --> MODEL[用途模型：引导 / 分析 / 路线 / 教学]
    LOOP --> TOOLS[业务工具 / 检索 / 文件 MCP]
    TOOLS --> RAG[向量与词法混合检索]
    TOOLS --> NOTES[本地笔记资料库]
    GRAPH --> STATE[Checkpoint / Store / 长期记忆]
    GRAPH --> OBS[调用观测 / 资源预算 / 费用证据]
```

### 让模型能力成为可持续运行的业务流程

- **显式状态与动态路由**：主图连接初始化、调度、引导、备课、教学、整理、等待与复习；业务子图执行规划、模型调用、工具应用与有限校正，按当前状态决定下一步。
- **按用途配置模型**：引导、内容分析、路线生成和教学分别配置模型；提示词结合当前活动、资料范围与工具契约组织上下文，使用结构化结果驱动业务动作。
- **人在回路中**：通过 LangGraph `interrupt` 和检查点衔接用户回答、路线确认与审阅动作，支持暂停后的状态恢复。
- **工具形成业务闭环**：以阅读来源、检索笔记、讲解、练习、反馈、完成单元等工具连接教学行为；文件 MCP 在授权工作区内读写，校验工具身份与执行回执。
- **检索结果可追溯**：学习检索使用多语言 E5 嵌入、ChromaDB、词法检索和 RRF 融合，关联来源版本与引用位置；按课程范围约束资料，检查索引与来源的一致性。
- **记忆随学习演进**：持久化经验、方法、知识与推断，结合来源作用域、修订版本和掌握证据更新；复习按 1 / 3 / 7 / 21 天间隔组织。
- **请求与费用可核对**：保存请求状态、结果和回执，结合资源预算以及费用预留、发送、结算状态处理调用；收费结果不确定时交由显式恢复流程处理。
- **过程可观察**：记录节点、模型和工具调用，支持 LangSmith 观测与数据脱敏，辅助定位失败、耗时和资源使用。

<details>
<summary><strong>核心实现入口</strong></summary>

| 关注点 | 源码 |
| --- | --- |
| 主图与业务循环 | [graph.py](backend/app/services/learning/agent/graph.py) |
| 工具与结构契约 | [tools.py](backend/app/services/learning/agent/tools.py)、[contracts.py](backend/app/services/learning/agent/contracts.py) |
| 混合检索与资料版本 | [retrieval.py](backend/app/services/learning/agent/retrieval.py)、[sources.py](backend/app/services/learning/agent/sources.py) |
| 教学活动与上下文 | [course_framework.py](backend/app/services/learning/agent/course_framework.py)、[input_projection.py](backend/app/services/learning/agent/input_projection.py) |
| 长期记忆与复习 | [memory.py](backend/app/services/learning/agent/memory.py)、[review.py](backend/app/services/learning/agent/review.py) |
| 知识笔记整理 | [note_tasks.py](backend/app/services/learning/agent/note_tasks.py)、[knowledge_summary.py](backend/app/services/learning/agent/knowledge_summary.py) |
| 文件 MCP | [mcp_tools.py](backend/app/services/learning/agent/mcp_tools.py) |
| 预算与费用证据 | [resource_budget.py](backend/app/services/learning/agent/resource_budget.py)、[cost_evidence.py](backend/app/services/learning/agent/cost_evidence.py) |
| 模型流式处理与观测 | [model_stream.py](backend/app/services/learning/agent/model_stream.py)、[observation.py](backend/app/services/learning/agent/observation.py) |
| 桌面资料持久化 | [note_repository](backend/bilinote_runtime/note_repository) |

</details>

## 技术栈

| 层次 | 技术 |
| --- | --- |
| Agent 编排 | Python、LangGraph、LangChain、结构化工具调用、MCP |
| 检索与记忆 | ChromaDB、FastEmbed / ONNX Runtime、多语言 E5、词法检索、RRF、Checkpoint / Store |
| 后端服务 | FastAPI、Pydantic、SQLAlchemy、SQLite、异步任务处理 |
| 媒体处理 | yt-dlp、FFmpeg、Faster-Whisper 及可切换转写引擎 |
| 前端体验 | React 19、TypeScript、Vite、Tailwind CSS、shadcn/ui、Zustand、Markdown、Markmap |
| 桌面与扩展 | Tauri 2、Rust、Vue 3、Manifest V3 |
| 工程与观测 | LangSmith、Docker、PyInstaller、独立运行时装配与发布清单校验 |

## 快速开始

### 1. 获取源码

```powershell
git clone https://github.com/Cai66lin/Immersive-AI-Learning-Coach.git
cd Immersive-AI-Learning-Coach
Copy-Item .env.example .env
```

### 2. 基础 Web 开发

准备 Python 3.11、Node.js 20 或 22、pnpm 9，以及可用的 FFmpeg / ffprobe。后端基础依赖见 [requirements.txt](backend/requirements.txt)，前端依赖使用目录内的锁文件。

在第一个终端启动后端：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

在第二个终端启动前端：

```powershell
cd BillNote_frontend
pnpm install --frozen-lockfile
pnpm dev
```

浏览器访问 `http://localhost:3015`，后端接口文档位于 `http://localhost:8483/docs`。在设置中添加模型供应商和 API Key，再选择转写方式，即可提交视频或媒体资料生成笔记。

首次使用本地转写时，按所选引擎准备或下载相应模型；FFmpeg 可通过 `.env` 中的 `FFMPEG_BIN_PATH` 指定。平台登录信息通过对应设置录入。

### 3. 完整学习教练与桌面运行

完整链路以 **Windows 桌面集成** 为当前实现基线，包括 Tauri 窗口、主后端、独立 LangGraph Agent 服务、文件 MCP 和本地资料目录。

| 项目 | 准备内容 |
| --- | --- |
| 主程序 | 前端依赖、Rust / MSVC 工具链与 WebView2。 |
| Agent | Python 3.12 独立环境；直接依赖见 [requirements-learning-mcp.txt](backend/requirements-learning-mcp.txt)，完整约束见 [requirements-learning-release.lock](backend/requirements-learning-release.lock)。 |
| 检索与工具 | E5 / ONNX 模型资源、Node 文件 MCP、工具身份与运行时清单。 |
| 开发资料 | 独立的 `.local-data/development` 配置和数据目录，与安装版按身份隔离。 |
| 构建输入 | 本机组件清单、来源与摘要，以及与当前源码匹配的构建记录。 |

现有桌面脚本包含开发机路径和已登记的离线组件输入。首次在新环境运行时，需要先适配工具链路径、准备开发配置，并按脚本约定装配运行时。相关入口为 [project-desktop.ps1](tools/project-desktop.ps1)、[prepare-learning-runtime.py](tools/prepare-learning-runtime.py) 和 [learning_agent_entry.py](backend/learning_agent_entry.py)。

在环境准备完成后，可从 `BillNote_frontend` 执行：

```powershell
pnpm project:desktop
```

正式安装包按独立发布输入构建和校验，过程见 [production-release.ps1](tools/production-release.ps1) 与 [verify-release-input.ps1](tools/verify-release-input.ps1)。

### 4. 浏览器扩展

```powershell
cd BillNote_extension
pnpm install --frozen-lockfile
pnpm dev
```

在 Chrome / Edge 的扩展管理页开启开发者模式，加载 `BillNote_extension/extension` 目录；在扩展设置中填写后端地址，即可从当前视频页面提交笔记任务。

## 开发导航

```text
.
├── backend/
│   ├── app/services/learning/agent/  # 学习状态图、工具、检索与记忆
│   ├── app/routers/                 # 笔记、模型、问答与学习接口
│   ├── app/downloaders/             # 多平台媒体采集
│   ├── app/transcriber/             # 可切换转写引擎
│   ├── bilinote_runtime/            # 运行身份、资料库与持久化
│   ├── learning_agent_entry.py      # 独立 Agent 服务入口
│   └── tests/                      # 后端与学习链路测试
├── BillNote_frontend/               # React 界面与 Tauri 桌面壳
├── BillNote_extension/              # Vue 浏览器扩展
└── tools/                          # 资料迁移、运行时装配与发布工具
```

**后端与 Agent**：从 [主图](backend/app/services/learning/agent/graph.py) 阅读业务调度，从 [测试目录](backend/tests) 查看教学、检索、MCP、费用、恢复与持久化的行为约定。

**界面与交互**：前端位于 [BillNote_frontend/src](BillNote_frontend/src)，扩展位于 [BillNote_extension/src](BillNote_extension/src)。

在对应环境中按修改范围执行检查：

```powershell
# 后端：在 backend 目录、测试依赖已就绪时执行
python -m pytest tests

# 前端：在 BillNote_frontend 目录执行
pnpm build
pnpm lint

# 扩展：在 BillNote_extension 目录执行
pnpm typecheck
pnpm test
```

部分 Agent 集成测试需要独立运行时、MCP 或本地模型资源；测试会使用各自的临时资料目录。涉及真实模型的验证，先确认模型配置和调用预算。

## 演进方向

- **费曼讲解练习**：结合语音输入和转写，围绕知识点进行口头讲解，以评分维度分析完整性、准确性与表达清晰度，并生成补学建议。
- **更便捷的环境准备**：统一开发工具链路径与运行时输入，降低新环境启动完整学习链路的配置成本。
- **学习效果评估**：积累检索、教学反馈和知识掌握评估集，持续改进引用质量、练习设计与复习节奏。

## 许可

本项目采用 [MIT 许可证](LICENSE)。随附组件遵循各自的许可条款。
