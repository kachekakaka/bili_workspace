# T-BILIBILI-LIVE：真实 Bilibili 影响域验证

本套件是 Windows 本地 `affected_only` 验证，只证明当前源码或受影响候选与真实 Bilibili 的关键成功链。普通 pytest 和 T-PROJECT 使用虚构凭据和模拟响应。CI、Linux 和 macOS 不读取本地授权、固定场景或真实凭据，也不执行本套件。

## 授权和准备

1. 自动入口从维护者明确要求创建且仍有效的[仓库本地授权](#文件与字段合同)取得凭据源和测试根，并核对来源的 `.bili-workspace-data-root.json` 身份标记。删除授权文件即撤销持续授权。显式入口须有本次授权，同时指定绝对路径 `-DataRoot` 和 `BILI_TEST_ROOT`。
2. 两种入口均只读固定场景 `.bili-workspace-live-test.json`，并将普通文件 `config/bbdown/BBDown.data` 复制到隔离运行目录。场景本身不授权。运行器不得创建授权或场景、扫描凭据源、改写来源或读取白名单以外的配置、数据库、媒体等文件。
3. 按[文件与字段合同](#文件与字段合同)核对隔离根。每次只创建一个带通用所有权标记的新 run，产品、工具、浏览器 profile、下载和日志都在其中。子进程的 `HOME`、`USERPROFILE`、`LOCALAPPDATA`、`APPDATA`、临时目录和 .NET 缓存均重定向到该 run。
4. 运行前核对[资源上限及保留条件](#上限结果和清理)和[响应记录边界](#真实响应边界)。候选构建、完整测试、基线写回、删除仓库外运行目录及 Git 操作须分别明确授权。

## 文件与字段合同

共用 run 所有权标记由[测试安全](../SAFETY.md#隔离运行目录)定义；以下只承接本套件的授权、场景和短期通信字段。

| 文件或字段 | 类型与规则 |
| --- | --- |
| `<git-common-dir>/bili-workspace/automatic-live-test.json` | 当前仓库本地长期授权；UTF-8 JSON object，字段必须恰为 `schema_version=1`、`authorization="automatic_live_test"`、`project_id="bili_workspace"`、绝对 `credential_source` 与绝对 `test_root`。同一 Git common directory 的 worktree 共享，clone、commit 和 push 不携带；路径或日常数据根身份漂移时失效 |
| `.bili-workspace-live-test.json` | 凭据源根内固定场景文件；UTF-8 JSON object，字段必须恰为 `schema_version=1`、`kind="bili-workspace-live-test"`、正整数字符串 `creator_uid`、恰好 8 个唯一合法 BV 的 `download_bvids`；运行器只读且不得创建，该文件不单独授予仓库长期真测权限 |
| `BILI_TEST_ROOT` | 显式真链入口必填绝对路径；自动入口改用仓库本地授权的 `test_root`。两者均不得位于 `%LOCALAPPDATA%`，不得与工作区或凭据源互相包含，不得经过重解析点 |
| `results/summary.json` | schema 1 短期摘要；至少含 `test_id="T-BILIBILI-LIVE"`、run 与 `source_identity`、按目标分别使用的 `candidate_identity` 或 `tool_provider`、`impact`、`target`、UID/BV、阶段与最终状态、计数、耗时、增长、结构漂移、停止原因、安全错误分类及受控中文 `reason`；禁止凭据源路径、原始异常正文及任何秘密 |
| `results/raw-public/index.json` | 只登记本次公开响应的 `kind` 与 run 内文件名，不保存 URL、查询参数、请求或响应 header |
| `results/fixture-candidate/*.json` | 完整结构的确定性脱敏候选；保留非动态字段名、嵌套、类型、null 与不同数组元素结构，真实值替换为固定有效占位值；真实值出现在字段名时安全停止，普通真测只写 run、不写仓库 |
| 候选 live-session 文件 | 固定为 `results/candidate-live-ready.json`、`results/candidate-live-result.json` 和 `runtime/candidate-live.stop`；只接受候选 EXE 所在 `run/candidate` 的父级所有权与真链摘要，不接受凭据源路径；就绪与结果记录必须回显外部编排器一次性 256-bit 会话令牌的 SHA-256，明文令牌只经候选进程环境传入并在启动后移除 |

`summary.json` 的 `status` 使用[测试协议的五种结果](../PROTOCOL.md#registry-与结果)。结构变化、资源上限与清理的判定见下文。

## 入口和影响域

当前仓库已经具有本地授权时，从 PATH 中的 PowerShell 7 直接运行：

```powershell
pwsh -File scripts/windows/run-bilibili-live.ps1 `
  -Impact discovery
```

已取得逐次授权时，显式指定两个根。

```powershell
$env:BILI_TEST_ROOT = 'E:\bili-workspace-live-runs'
pwsh -File scripts/windows/run-bilibili-live.ps1 `
  -DataRoot 'E:\bili-workspace-credential-source' `
  -Impact discovery
```

根据本次改动选择覆盖所需步骤的 `-Impact`，各级已包含前一级，无需逐级重复运行。执行时机见[真实 Bilibili 验证顺序](../PROTOCOL.md#真实-bilibili-验证顺序)。

| 值 | 受影响的功能 | 真实验证范围 |
| --- | --- | --- |
| `discovery` | 登录、Cookie、WBI、搜索、资料、投稿、封面或元数据适配 | 登录、UP 主名称搜索、资料、投稿分页、同 UID 八项、公开封面与响应结构 |
| `download` | 下载工具、画质、任务队列、批量、全量入库、媒体索引、作品库或概览的后端链路 | discovery，加画质预检、严格 8 项批量、至少一项完整下载和入库 |
| `browser` | 直接消费这些结果的页面、作品库或概览交互 | download，加真实页面名称搜索、封面、跨页选择、取消全量入库确认、概览鼠标和键盘入口 |
| `playback` | 媒体播放链 | browser，加已入库媒体实际 Range 打开验证 |

固定场景从该 UID 已有下载记录选取较短作品。发现阶段逐一核对真实投稿归属，目标缺失、不可用或归属不符时记 `blocked`，由维护者更新场景，运行器不替换目标。

`download` 通过 HTTP API 提交，`browser` 和 `playback` 通过浏览器提交。全量入库只打开确认后取消，实际下载走固定样本的严格批量入口。调度、容量等待、取消和恢复用模拟测试覆盖。

- `-Target source` 验证当前源码。下载阶段默认复制并自检现有正式 EXE，仅借它在 run 内展开 BBDown 和 FFmpeg。非 `discovery` 场景也可用 `-ToolProviderRecord <candidate-build.json>` 指定既有候选提供工具。借用工具无法证明源码已打包，内嵌输入变化仍须另行完成 [T-LAUNCHER 候选验证](../launcher/README.md#windows-单文件候选)。
- 启动器、冻结资源、内嵌 Web 或工具布局受影响时，在源码验证之外增加 `-Target candidate -CandidateRecord <build.json>`。候选须经独立授权构建并用 `--keep-candidate` 保留。真测入口只复制和测试候选，不构建、不晋升、不改写正式 EXE 或构建记录。原候选目录按 T-LAUNCHER 的授权与所有权规则精确清理。

源码目标的 `discovery` 直接调用适配器，核对真实公开响应和基线后即结束。候选目标的 `discovery` 通过该阶段后还会启动候选，核对产品登录、UID 解析和封面。两者均不提交下载。

源码进入下载阶段时以认证模式在 `127.0.0.1` 启动隔离服务，媒体、工具与配置路径使用本次 run 的接线，并在 run 内初始化临时管理员会话。Windows venv 使用直接解释器进程保留项目依赖，使就绪文件的 PID 与受控进程一致。

## 脱敏基线刷新

缺少结构基线或公开响应结构变化时，若产品行为仍正常，运行器在 discovery 后以 `inconclusive` 停止，在 run 的 `results/fixture-candidate/` 生成完整脱敏候选。结构变化已破坏产品合同时记 `failed`。普通真测不会写入仓库。审查候选并取得明确写回授权后，使用以下维护命令。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m tools.bilibili_live refresh-fixtures --run-root '<精确 run 路径>'
```

写回 `SoftwareTesting/bilibili_live/fixtures/` 后复核差异，先运行消费这些数据的模拟测试，再重新验证真链。`tests/test_bilibili_live_fixtures.py` 在没有基线时明确跳过。有基线时把全部结构变体送入名称搜索、UP 主资料、投稿和作品详情适配器。刷新命令不提交或推送。

## 上限、结果和清理

下载并发固定为 1，最多尝试固定场景的 8 项。总运行上限 15 分钟、run 增长上限 2 GiB，开始下载前至少有 5 GiB 可用空间。提交前依据 BBDown 返回的共同画质、大小或码率，在剩余预算内为每项选择明确档位。完成后核对实际画质和入库结果。

达到上限时只通过 API 取消本次任务，等待自有进程退出，记录实际完成数和停止原因。下载链至少一项完整成功且其余必需阶段通过才可记 `passed`，上限前无一完成记 `inconclusive`。产品合同错误记 `failed`，登录、网络、风控、工具、磁盘或浏览器前置不足记 `blocked`。

通过时删除 run 内全部 `BBDown.data` 副本。未通过时保留整个 run，其中可能包含凭据副本。满 72 小时仅取得人工清理资格，不自动删除。

只读列举满 72 小时的自有真链 run：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m tools.bilibili_live list-stale --test-root '<BILI_TEST_ROOT>'
```

只有维护者明确指定删除某个精确 run 后才执行：

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m tools.bilibili_live cleanup `
  --test-root '<BILI_TEST_ROOT>' `
  --run-root '<精确 run 路径>' `
  --data-root '<凭据源根>'
```

删除前重新核对所有权、年龄、与测试根的直接父子关系、重解析点和工作区及凭据源边界。只删除指定 run，保留测试根、凭据源和相邻目录。

## 真实响应边界

允许保留公开的名称搜索、UP 主资料、投稿和作品详情 JSON、下载结果与进程日志。禁止记录请求 header、Cookie、二维码载荷、原始 `/nav` 账号响应、WBI 签名查询值、响应 header、HAR 或完整网络流量。结构候选会替换全部真实值；若公开响应把真实动态值用作 JSON 字段名，则安全停止而不生成可写回候选。原始响应、固定场景和整个真链 run 均不得进入 Git；仓库本地授权只保存在 Git common directory。
