# BiliNote 2.5.0独立安装包规范与构建准入

## 当前批准与发布状态

2026-11-15 当前源码阶段：2.5.0生产接线、审阅反馈／证据分页及集中体验的源码与零费用合成验收已通过。本人已明确更正误选并批准R1～R3；4份既有产品完成反馈串行收尾、冲突显式恢复和迟到提示修正，增量Review／Audit无新增必修项，Debt无新增。精确结果见当前教学批production-250-verification-002及三份ponytail-002报告。真实发行组件取得／私有运行目录、正式构建、旧版归档卸载清理与新装尚未执行，仍按后续准确清单和执行授权承接。 Inno#error门禁保留，production-release.ps1当前仅校验并生成构建规格。

当前真实停点仍为第2单元58份完整结果、正式首篇、待审工作稿及待确认记忆；知识内容质量未通过、未发布。12文件308,605,446字节的原件与保护副本收尾摘要一致，项目EXE、HEAD和原暂存区保持。本批模型、Search／Fetch、转录、图片、Trace及真实索引新增业务请求0，正式构建、依赖安装、旧版操作及提交推送0。新增反馈恢复入口由实际组件测试核验，尚未用真实课程或新版EXE启用。

## 正式交付与目录规则

交付Windows x64版本2.5.0的完整独立安装包。继续使用Tauri、主后端冻结产物、独立LangGraph Agent、现成文件MCP及Inno Setup；开发与生产共用源码、按身份和数据根隔离，项目唯一入口不替代安装包。

默认安装根D:/software/BiliNote，向导允许改目录并核当前用户可写性；无D盘时由本人选择路径。安装根内按用途分配：

| 内容 | 位置规则 |
| --- | --- |
| Tauri、主后端与原生库 | 安装根内的程序和运行组件目录 |
| Agent私有CPython及固定依赖 | 安装根内独立运行组件，按验证清单重建 |
| Node、完整文件MCP与固定WebView2 | 安装根内固定受控目录及完整文件集合 |
| 随包E5及普通问答必要索引模型 | 安装根内只读资源 |
| 笔记、生成历史、课程、记忆、草稿、配置和凭据容器 | 安装根/data内 |
| 媒体、索引、转录模型下载、WebView用户数据 | 安装根/data内 |
| 缓存、日志及应用临时文件 | 安装根/data内 |

启动器在组件初始化和专属子进程启动前设置应用级根、模型／缓存及TEMP／TMP等路径，资源路径从实际安装位置解析。不可写或身份不明时提示处理；应用运行不能静默回退AppData或依赖开发机目录。保持系统全局PATH和环境设置原归属。

已认可的例外为Windows正常快捷方式、卸载登记和系统管理记录，以及标准安装器／卸载器短时系统TEMP。正常清理和小型卸载自复制文件待重启删除分别记录；例外不扩展为应用运行的持久模型／缓存目录。因此验收目标为应用可控持久文件及应用临时文件归集，不宣称Windows系统绝对零写入。

## 随包组件与独立性

主后端沿现有冻结构建收集实际依赖。Agent使用私有CPython 3.12及按已验证完整约束重建的依赖，承接两处已登记SDK保存修补；不复制带开发机绝对路径的venv。Node与文件MCP必须包含真实运行所需的完整依赖闭包，自动发现工具与参数的现成客户端保持。

固定版WebView2随应用更新，用户数据目录显式指向data。E5及普通问答所需索引资源随包，CPU／GPU转录能力、FFmpeg／ffprobe与必要原生运行库保持；转录模型按需下载到data。不能只携带E5就视为旧普通问答默认嵌入资源已完整。

实施批准前固定每个需取得组件的具体版本、公开官方来源、摘要、许可与落盘目录；原两处SDK补丁单独登记来源、前后摘要和版本。依赖锁和正式输入记录包含这些组件，安装后不以开发环境或系统Python／Node补齐缺失。依赖下载、分发目录生成与正式环境安装按各自范围授权。

## 构建与验收准入

本节列准入标准，本轮不执行构建步骤。后续批准以精确文件清单承接：先修生产路径／同源功能装配、反馈闭环及集中体验，再完成受影响定向合成、真实stdio、保存恢复、关闭与Computer Use检查。已通过且无新增变化的分组复用证据，变更后只复核受影响部分；原类型及lint诊断单列。

建立独立生产输入清单，记录源码修订、锁与补丁、工具链、组件来源／许可、全文件SHA256、版本与实际命令。排除凭据、私密.env、用户配置、真实课程／资料、开发环境、规划证据及合成材料；公开默认参数以经核验的内置资源承接。不能从混用的target/release直接拼接旧后端发布。

运行完整性至少覆盖：独立目录下屏蔽工作区和既有Agent环境；离线模拟状态装配主后端／生产图／MCP；实际模型及索引资源可加载；受管文件、锁、并发和失败恢复；端口冲突、迟到结果和退出；所有专属进程实际文件位置。随后构建真实Tauri前端与匹配后端／Agent、验证生产身份，再接通Inno门禁。不同于早期项目EXE，本包不得依赖工作区动态Python。

正式交付保留安装包、SHA256、组件及体积清单、验收证据和恢复位置。新代码交付执行只读Review；架构／数据边界变化执行Audit，最终Debt；新必修问题按项目规则确认修正。不得把合成或本机测试写成已在另一台电脑实测。

## 本机2.4.5完整归档与干净重装

本次个人选择为完整归档旧版后从空目录安装2.5.0。仅在新包通过必要检查后，先核旧版与项目进程、文件归属、重解析点、锁、停写一致性及空间峰值；保护旧D:/software/BiliNote、%LOCALAPPDATA%/com.jefferyhuang.bilinote和%APPDATA%/BiliNote，逐文件核大小与SHA256。建议首次归档到D:/software/BiliNote-archives/before-2.5.0-20261114-001，准确目录和清理清单仍须最终执行批准。本轮未创建该根。

完整归档核对通过后，按获批清单调用正确旧卸载器，清理已经保护且归属明确的旧目录，再安装2.5.0。未知文件／路径、摘要变化或归属异常时停下保留现场。项目目录、58份教学结果和D:/software/BiliNoteLearningAgent独立环境保持，旧资料不自动回灌。笔记资料包按本人选择导入，模型及Key在正式版本机设置。

正常覆盖升级保留data，正常卸载保留用户资料；本次归档后清理是单独批准的干净重装动作，不据此改成默认删除用户数据。完整归档在同一D盘仍占空间，不能把移出安装目录称作净释放。

安装后核版本、根路径、空态、主后端／Agent／MCP和固定WebView2；核资料包导入、运行／缓存／模型／日志实际落盘、窗口阅读和关闭重开。原知识增量、本人修改保护、跨课记忆及短课实测沿明确动作和费用／外发授权集中接续；质量未通过或未触发的项目继续列出。

## 相关规格与本轮证据

- [业务设计](superpowers/specs/2026-10-18-learning-agent-business-design.md)
- [架构设计](superpowers/specs/2026-10-18-learning-agent-architecture-design.md)
- [桌面集成设计](superpowers/specs/2026-10-22-project-desktop-integration-design.md)
- [七文档静态自审](../.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/reports/production-250-design-review-001.md)

## 历史构建记录（2.4.5及项目阶段，按当时事实保留）

以下为原构建链和当时诊断，含旧目录、版本和命令；当前发布标准以上文为准。历史记录中的未随包模型、系统缓存位置及旧操作命令，均不作为2.5.0当前执行指引。

### 2026-10-22当前门禁：开发入口统一，正式发布尚未准入

日常项目程序只有`artifacts/project-desktop/BiliNoteProject.exe`。从同一源码按项目配置构建，不再产生004／005候选；程序数据继续使用`.local-data/development`，安装版数据不混入。项目命令为`project:desktop`（完整桌面开发）及`project:build`（准备独立输入记录后的一次无bundle构建），普通`build`仍只构建前端。构建批次须有公开源码检查点及source-build.json，旧同批开始记录存在即拒绝重复构建；构建成功核验后旧入口送Windows系统回收站，再复制到固定入口，失败不能宣称原子回滚。

**以下安装包步骤均是旧批历史，不可直接照做发布。** 共享`target/release/app.exe`可能是项目壳，旁边冻结后端仍是旧版本。`tools/BiliNote_full_setup.iss`现直接拒绝编译，不能靠改输出名、传宏或旧EXE跳过。第一阶段不重建生产后端、不接生产Agent分发、不生成任何安装包。

后续必须单独完成生产Agent分发／启动、正式持久化、功能启用、旧配置及数据兼容、桌面验收，再从当前源码建立独立`artifacts/release`输入。`tools/verify-release-input.ps1 -Manifest <独立输入清单>`只读检查生产身份、准入项、完整文件摘要、来源修订、私有资料排除和未登记文件，缺失即拒绝；它不会生成或伪造生产准入证据。接通Inno仍需后续批次明确批准并验收，当前即使合成清单合法也不代表真实发布通过。

旧EXE回收工具默认只盘点；执行需人工桌面验收，且仅原58项精确路径／大小／摘要。新固定入口、依赖、占用、变化及不明项保留，失败停止，不永久删除或自动清空系统回收站。系统回收仍占空间，不等同净释放。它不处理笔记回收站、媒体、数据库或任何安装版文件。

> 本文记录“桌面端（Windows）安装包”的完整产出链路，供后续接手者照做。
> 关联脚本：`backend/build.sh`、`tools/BiliNote_full_setup.iss`。
> 结论速览：**正式交付用 Inno Setup 单文件大包（含 cuDNN）**；NSIS 小安装包仅作常规升级（不含 cuDNN）。

### 为什么有两类安装包

- 桌面端 = Tauri（Rust 壳 + React 前端）+ PyInstaller 打出的后端 sidecar（`BiliNoteBackend.exe` + `_internal`）。
- 本地 GPU 转写（fast-whisper / CTranslate2）依赖 **cuDNN 9 + cuBLAS**（约 1.9GB）。
- **NSIS 是 32 位打包器**，无法承载 >2GB 资源（实测 `Internal compiler error #12345: mmapping datablock`）。因此：
  - **NSIS 小包**（~94MB）：不含 cuDNN，仅用于不涉及 GPU 本地转写的常规升级/快速分发。
  - **Inno Setup 单文件大包**（~0.9GB，压缩后）：内嵌全套 cuDNN，是正式交付使用的安装包。

### 产物与源码位置
- Tauri 产物目录：`BillNote_frontend/src-tauri/target/release/`
  - `app.exe`（Tauri 主程序）
  - `BiliNoteBackend.exe` + `_internal/`（PyInstaller sidecar；正式大包要求 `_internal/ctranslate2/` 内含 cuDNN 全套）
- Inno 脚本：`tools/BiliNote_full_setup.iss`
- 大包输出：`D:\software\BiliNote_2.4.5_full_setup.exe`（文件名含版本）

### 前置工具
- Node + pnpm（前端）；Rust + MSVC（Tauri）
- Python 3.10+ venv + `backend/requirements.txt`
- **Inno Setup 6**（`ISCC.exe`）。安装后需补简体中文语言文件：
  `https://raw.githubusercontent.com/jrsoftware/issrc/main/Files/Languages/ChineseSimplified.isl`
  放入 `<Inno安装目录>/Languages/ChineseSimplified.isl`（官方安装器不自带该翻译）。
- **cuDNN 运行时库**（大包内嵌所需）：
  - 来源：`pip install nvidia-cudnn-cu12 nvidia-cublas-cu12`（装进后端 venv）
  - DLL 位于 `backend/.venv/Lib/site-packages/nvidia/{cudnn,cublas}/bin/`

### 完整构建步骤（产出单文件大包）

```bash
# 1) 前端产物（tauri 模式）
cd BillNote_frontend && pnpm install && pnpm build --mode tauri

# 2) 后端 sidecar（PyInstaller）
cd backend && ./build.sh
#    → 产出 BillNote_frontend/src-tauri/bin/BiliNoteBackend/{BiliNoteBackend-<triple>.exe, _internal}
#    PyInstaller 关键收集项（已写进 build.sh）：
#      --collect-all chromadb --collect-all onnxruntime 等，
#      保证 chromadb / onnxruntime（AI 问答向量索引）与动态依赖可用

# 3) 同步到 target/release（打包源），并放入 cuDNN
#    把 src-tauri/bin/BiliNoteBackend 的 BiliNoteBackend.exe 与 _internal/ 覆盖到 target/release
#    然后向 target/release/_internal/ctranslate2/ 复制 cuDNN/cuBLAS DLL：
#      cp backend/.venv/Lib/site-packages/nvidia/cudnn/bin/*.dll target/release/_internal/ctranslate2/
#      cp backend/.venv/Lib/site-packages/nvidia/cublas/bin/*.dll target/release/_internal/ctranslate2/
#    注意：不要删除 target/release 下的 data/config/note_results/static/logs（用户数据，安装包不含它们）

# 4) Inno 单文件大包
ISCC.exe tools/BiliNote_full_setup.iss
#    → D:\software\BiliNote_2.4.5_full_setup.exe
```

> 只做常规升级（不要求 GPU 本地转写）时，可跳过 cuDNN 放置并用
> `cd BillNote_frontend && pnpm tauri build --bundles nsis` 产出小安装包。

### 2026-10-04：持久队列版本的已验证交付链路

- 本轮继续使用完整 Inno 单文件包，不拆分运行库，也不自动安装；输出必须用未存在的日期／功能后缀，不能覆盖旧包。
- 本轮后端使用 `backend/BiliNoteBackend.spec` 构建。该规格只带 `backend/packaging/defaults/.env` 中的公开默认值，不收集用户安装目录或开发环境的私密 `.env`。公开默认文件不要写密钥、代理密码或 Cookie。
- 构建中间目录位于 `.planning/ffmpeg-event-queue-20261004/build`；隔离启动的数据库、日志和截图也在本任务目录，不能把这些验收数据复制进 `_internal` 或安装包。
- PyInstaller 成功后，将后端可执行文件及 `_internal` 同步到 Tauri 的 `bin/BiliNoteBackend` 和 `target/release`。复制程序文件时保留用户数据；补齐已安装 venv 的 cuDNN／cuBLAS DLL 和原有 exe 根 VC143 CRT。
- 必须执行真实 Tauri 构建，让新前端进入 `app.exe`。本仓库全量 TypeScript 尚有既有错误，本轮单独记录其失败，不伪造通过；桌面构建仅将 `beforeBuildCommand` 临时覆盖为 `node node_modules/vite/bin/vite.js build --mode tauri`，仍执行 Rust 编译及资源嵌入，不修改项目默认构建配置、不跳过真实前端构建。
- 桌面构建成功并核对原生库后，再调用 Inno 编译器，例如：

```powershell
# 在项目根目录执行；先确认同名输出不存在。
& 'D:\software\Inno Setup 6\ISCC.exe' '/FBiliNote_2.4.5_full_setup_20261004_ffmpeg_event_queue' '/OD:\software' '/Qp' 'tools\BiliNote_full_setup.iss'
```

- 只有编译真实退出成功、产物大小／时间／SHA256 核对后才能交付。新包不得自动运行安装；旧包的 SHA256 前后应保持不变。
- 新版用户数据目录新增 `data/task_queue.sqlite3` 和独占锁，保存尚未开始的生成／补图作业及暂停原因。旧未持久化任务不会自动迁移；中断的完整生成不自动重新调用大模型。
- 短时冻结启动和隔离回归不是多小时待机或真实大批量验证；系统提交内存不足、驱动或原生扩展崩溃仍须独立排查，不能据此宣布消失。

### 2026-10-04：启动 Path 与安全手动刷新的验证要求

- 本轮新包使用独立后缀 `BiliNote_2.4.5_full_setup_20261004_path_refresh.exe`；编译前须检查不存在，旧包保持不变，不自动安装。
- 桌面启动和重启均调用 `startup_environment.rs` 的同一合并函数。只设置一次 `PATH`，其他变量由系统原生继承；继承目录优先，备用目录追加，禁止复制大小写敏感映射后同时写入 `Path` 和 `PATH`。
- 手动检测在后端空闲独占窗口内读取该进程实际用户的最新 Windows Path。两个候选媒体工具均验证通过才应用；失败保持原环境并暂停媒体队列。不能写注册表，不能从旧进程 Path 补回已删除目录。
- 回归要求包括：忙时立即拒绝、认领前的活动租约、取消后真实收尾、刷新期任务仍可入队、向量操作等待及明确超时、旧成功不能解除本次刷新失败。
- 冻结后端验收脚本为 `.planning/ffmpeg-path-refresh-20261004/smoke_frozen.py`，使用独立端口、数据库、模型缓存和公开 `.env`，不连接用户安装实例。先完成真实 Tauri 构建再运行 Inno，不能把隔离测试数据打包。
- Windows 下 Rust 库测试产物可能缺少公共控件清单而在测试入口前报 `TaskDialogIndirect` 缺失。本轮只对生成的测试产物用 `mt.exe` 嵌入独立 `test.manifest` 后验收；不修改系统组件。正式 `app.exe` 已由构建链携带 Common-Controls 6 清单，应抽取核对，不要把测试产物清单误用于其他程序。
- 本轮全量 TypeScript 的既有错误仍需独立处理；定向检查、真实 Vite/Tauri 构建与隔离验收通过，不能表述为全仓库类型检查通过。长时间待机及真实高负载不属于本轮已验证范围。

### 2026-10-04：候选路径访问异常的补充验收

- 新完整包使用独立后缀 `BiliNote_2.4.5_full_setup_20261004_path_candidates.exe`，不覆盖 `path_refresh` 或其他旧包，不自动安装。
- 媒体解析器的配置目录查询、候选文件检查及路径规范化都应隔离单个 `OSError`。例如 Windows 拒绝访问 NVM 目录联接时，记录告警并继续按顺序查找；不得修改 NVM 联接、目录权限或系统安全设置。
- 正常优先级不变：显式 `FFMPEG_BIN_PATH` 优先，Windows 后续仅按有序 PATH 查找；发现候选时仍不修改进程环境或运行工具。
- `backend/tests/test_tool_resolution.py` 覆盖 448、无权限、规范化失败、显式配置不可访问、全部候选不可用及正常优先级。
- 本轮独立冻结验收脚本为 `.planning/ffmpeg-path-candidate-errors-20261004/smoke_frozen.py`。有工具时健康为正常；全部不可用时后端应仍存活、健康异常且媒体队列暂停。两种场景都核对连续只读健康快照。
- 真实目录联接在本轮只读访问时未再次触发 448；该错误使用故障注入验证。不能把代码容错修复表述为已改变或修复 Windows 的信任策略。

### 安装/升级约定
- 大包默认安装到 `D:\software\BiliNote`（向导可改）。
- 正常交互式安装始终显示安装路径选择页，包括覆盖升级；脚本使用 `DisableDirPage=no`，不以 `auto` 隐藏升级路径页。静默安装不显示向导。
- 覆盖升级**只更新程序文件**（`app.exe`、`BiliNoteBackend.exe`、`_internal/`）；
  安装包**不包含** `data/ config/ note_results/ static/ logs/` 等用户数据目录 → 升级不丢失数据。
- cuDNN 已内嵌在 `_internal/ctranslate2`，装这一个包即可获得 GPU 本地转写，无需额外放置。

### AI 问答（向量索引）依赖说明
- chromadb 的默认 embedding（`all-MiniLM-L6-v2`）依赖 `onnxruntime`，已在 `build.sh` 用 `--collect-all onnxruntime` 收集进 sidecar。
- 该 embedding 的 **onnx 模型不在安装包内**：chromadb 首次使用时会自动从官方源下载到
  `%USERPROFILE%\.cache\chroma\onnx_models\all-MiniLM-L6-v2\`（缓存一次后复用）。
  这是程序内置机制——不预置模型以保持通用；首次问答需要联网下载该模型（约 90MB）。

### VC 运行库（CRT）随 exe 根打包
- 打包版 onnxruntime 曾报 `DLL load failed … 初始化例程失败`：原因是加载时被 `PATH` 中 JDK 等目录携带的**旧版 MSVCP140.dll / api-ms-win-crt-*** 劫持（system32 无 MSVCP140.dll）。
- 解决办法：把与本机 VS Build Tools 一致的 VC143 CRT DLL 复制到打包源 exe 根（`target/release/*.dll`）并随安装装到 `{app}` 根：
  来源：`<VS BuildTools>\VC\Redist\MSVC\<ver>\x64\Microsoft.VC143.CRT\*.dll`
  （concrt140/msvcp140(_1/_2/atomic_wait/codecvt_ids)/vccorlib140/vcruntime140(_1/_threads).dll）
  应用目录（exe 同层）加载优先级最高，从而 onnxruntime 等 DLL 使用一致 CRT。
- 已在 `tools/BiliNote_full_setup.iss` 的 [Files] 中显式包含这些 DLL → `DestDir {app}`。

### 其它易踩点
- ⚠️ **前端（React/dist）有改动时，桌面交付必须执行 `pnpm tauri build`**（会把最新 `dist` 编译进 `app.exe`），
  再对 `target/release` 的产物跑 Inno `ISCC`。只 `pnpm build` + 直接用旧 `app.exe` 打 Inno 会导致前端改动不进安装包
  （曾因此导致“分组等功能未真正出现在桌面端”）。
- `python 3.10` 运行时会出现 deprecation 提示，属噪音，不影响功能。
- 打包前若用户数据目录被误放进 target/release 打包源会明显增大包体，务必只取程序三件（app.exe、BiliNoteBackend.exe、_internal）。
