# 测试安全

## 隔离运行目录

T-PROJECT 默认在系统临时目录的 `bili_workspace_test` 下创建唯一 run。仓库外 run 是临时安全边界，不是长期证据协议；共用字段如下，套件的特殊限制由对应手册补充：

| 文件或字段 | 类型与规则 |
| --- | --- |
| `.bili-workspace-test-run.json` | 最小所有权标记；记录 `kind`、`project_id`、`workspace_root`、`test_root`、`run_root`、`run_id` 和 `created_at`，只用于验证 run 是仓库外测试根的直接子目录 |
| `BILI_TEST_ROOT` | 可选测试根覆盖；必须位于仓库外且不能包含仓库 |
| `BILI_VERIFY_RUN_ROOT` | 只供隔离验证入口使用；必须通过所有权、直接父子关系、重解析点和 containment 校验，不能作为普通启动时改写数据根的后门 |

配置、userdata、下载、HOME、缓存、临时文件、Python 字节码、pytest basetemp、日志和浏览器 profile 必须位于本次 run。`tools/t_project_isolation.py` 只提供 `create`、`validate` 和 `cleanup`：清理前重新验证所有权、直接父子关系、仓库外 containment 和重解析点，只删除精确 run，不删除测试根或相邻内容。

本地 `scripts/dev/verify-source.sh` 在结果与失败诊断输出后清理自己的 run。CI `scripts/dev/run-playwright-phase.sh` 保留 run 到 `.github/workflows/ci.yml` 的 `if: always()` Artifact 上传结束，再由临时 runner 回收；不能在上传前调用 cleanup。T-PROJECT 不写 `test_id`、结果 schema、保留期或 GC 元数据。

T-DOCKER 手工入口使用 `scripts/windows/new-test-run.ps1` 的既有 `Create`/`Record` 调用形状，只接受 `T-DOCKER`，并写最小 Docker 交接记录。它不创建 T-PROJECT 证据，也不读取、迁移或删除既有仓库外记录。

## 真实数据与进程

- 除下述 `T-BILIBILI-LIVE` 窄例外外，禁止读取、修改或复制真实配置、数据库、Cookie、Token、媒体、账号资料和其他用户数据。
- 项目完整自检只启动本次命令直接拥有的 Python、Node、回环服务和无头测试浏览器子进程，不启动真实应用服务、用户浏览器或容器。
- 只管理本次启动并持有句柄的进程，禁止按进程名称批量结束。
- fixture、缓存、日志和输出必须位于隔离 run；不得写入真实持久化目录。
- 需要认证、私有资源、上传、外部写入、费用、明显大规模下载或特殊环境的测试必须单独声明并取得授权。

### T-BILIBILI-LIVE 窄例外

- 自动入口只在当前 Git common directory 存在有效 `bili-workspace/automatic-live-test.json` 时使用其中严格绑定的凭据源与测试根；显式入口仍可由调用者逐次提供。自动绑定的凭据源必须有有效 `.bili-workspace-data-root.json` 身份标记；所有模式都要求有效 `.bili-workspace-live-test.json` 固定场景和普通 `config/bbdown/BBDown.data`。运行器不能创建授权或场景、扫描其他目录或读取来源数据库、配置与媒体。
- 测试根必须是仓库外、凭据源外且不位于 `%LOCALAPPDATA%` 的绝对路径。自动入口使用仓库授权中的 `test_root`，显式入口使用 `BILI_TEST_ROOT`；每次只创建一个带通用所有权标记和 `results/summary.json` 的新 run，产品、工具、浏览器 profile、下载和日志全部位于该 run。
- 真实链固定 15 分钟、run 增长 2 GiB、开始下载前 5 GiB 可用空间和 8 个 BV 上限；只停止本次持有句柄的进程。成功停止后删除 run 内所有 `BBDown.data`，非通过 run 整体保留。
- 原始公开响应可以保存在 run，但不得记录请求头、Cookie、二维码载荷、原始 `/nav` 账号响应、WBI 签名查询值、响应头、HAR 或完整网络流量；这些产物和固定场景永不进入 Git，仓库本地授权位于 Git common directory 且不随提交或克隆传播。
- 满 72 小时只表示 run 可由维护者指定清理；普通运行不自动删除。列举是只读动作，删除前重新验证所有权、年龄、直接父子关系、重解析点及工作区/凭据源 containment。

## 无头浏览器

- Playwright 是 T-PROJECT full 的必需阶段，只复用已存在的 Playwright Chromium、Chrome、Edge 或 Chromium；不安装、下载或更新浏览器。
- `BILI_PLAYWRIGHT_CHROMIUM` 只允许指向既有普通可执行文件。浏览器使用本次 run 下的新 profile、缓存和临时目录，不复用系统用户 profile、登录会话或已打开实例。
- 浏览器测试只访问测试直接拥有的回环 HTTP 服务和本地静态资源，不访问真实 Bilibili、真实部署地址或其他外部网络。
- 缺少可用浏览器时记录 `blocked`，不得按名称结束现有浏览器或临时下载来继续。

## 敏感信息

测试只使用虚构凭据和隔离数据。控制台、Artifact、失败输出和交接摘要不得回显秘密或原始真实运行现场。
