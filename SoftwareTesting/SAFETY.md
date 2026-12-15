# 测试安全

## 隔离运行目录

T-PROJECT 默认在系统临时目录的 `bili_workspace_test` 下创建唯一 run。仓库外 run 是临时安全边界，不是长期证据协议；共用字段如下，套件的特殊限制由对应手册补充：

| 文件或字段 | 类型与规则 |
| --- | --- |
| `.bili-workspace-test-run.json` | 最小所有权标记；记录 `kind`、`project_id`、`workspace_root`、`test_root`、`run_root`、`run_id` 和 `created_at`，只用于验证 run 是仓库外测试根的直接子目录 |
| `BILI_TEST_ROOT` | 可选测试根覆盖；必须位于仓库外且不能包含仓库 |
| `BILI_VERIFY_RUN_ROOT` | 只供隔离验证入口使用；必须通过所有权、直接父子关系、重解析点和 containment 校验，不能作为普通启动时改写数据根的后门 |

配置、userdata、下载、HOME、缓存、临时文件、Python 字节码、pytest basetemp、日志和浏览器 profile 必须位于本次 run。`tools/t_project_isolation.py` 只提供 `create`、`validate` 和 `cleanup`：清理前重新验证所有权、直接父子关系、仓库外 containment 和重解析点，只删除精确 run，不删除测试根或相邻内容。

Windows 清理仅对已经验证的 run 内普通只读文件解除只读属性并重试该文件删除；占用和其他权限错误仍报告失败。所有权标记最后删除，清理中断时保留，以便重入。`validate` 仍要求完整目录；`cleanup` 允许已删除的预期子目录缺失，但对仍存在的目录继续检查身份、类型和路径边界。缺少标记的残留目录不能由运行器重新标记或推测接管。

本地 `scripts/dev/verify-source.sh` 在结果与失败诊断输出后清理自己的 run。CI `scripts/dev/run-playwright-phase.sh` 保留 run 到 `.github/workflows/ci.yml` 的 `if: always()` Artifact 上传结束，再由临时 runner 回收；不能在上传前调用 cleanup。T-PROJECT 不写 `test_id`、结果 schema、保留期或 GC 元数据。

T-DOCKER 手工入口使用 `scripts/windows/new-test-run.ps1` 的既有 `Create`/`Record` 调用形状，只接受 `T-DOCKER`，并写最小 Docker 交接记录。它不创建 T-PROJECT 证据，也不读取、迁移或删除既有仓库外记录。

## 真实数据与进程

- 普通隔离测试使用虚构凭据和隔离数据。除下述真测例外外，禁止读取、修改或复制真实配置、数据库、Cookie、Token、媒体、账号资料和其他用户数据。
- 项目完整自检只启动本次命令直接拥有的 Python、Node、回环服务和无头测试浏览器子进程，不启动真实应用服务、用户浏览器或容器。
- 只管理本次启动并持有句柄的进程，禁止按进程名称批量结束。
- 运行时生成的 fixture、缓存、日志和输出存入本次隔离 run，不写入真实持久化目录。
- 需要认证、私有资源、上传、外部写入、费用、明显大规模下载或特殊环境的测试按[项目授权边界](../AGENTS.md#授权与安全)执行。

### T-BILIBILI-LIVE 窄例外

- 仅在 Windows 本地按[授权和准备](bilibili_live/README.md#授权和准备)核对绑定或逐次授权、白名单和隔离根。运行器只读凭据源，在本次独占的 run 内启动产品、工具和隔离浏览器，按所选影响域访问真实 Bilibili。
- 执行前核对[上限、结果和清理](bilibili_live/README.md#上限结果和清理)及[真实响应边界](bilibili_live/README.md#真实响应边界)。真实运行目录按专用规则保留和精确清理，不套用普通验证的退出清理。

## 无头浏览器

- Playwright 是 T-PROJECT full 的必需阶段。只复用已存在的 Playwright Chromium、Chrome、Edge 或 Chromium，不安装、下载或更新浏览器。
- `BILI_PLAYWRIGHT_CHROMIUM` 只允许指向既有普通可执行文件。浏览器使用本次 run 下的新 profile、缓存和临时目录，不复用系统用户 profile、登录会话或已打开实例。
- 普通浏览器测试只访问本次测试拥有的回环 HTTP 服务和本地静态资源。真实 Bilibili 访问仅适用上面的真测例外，所有测试都与用户日常部署隔离。
- 缺少可用浏览器时记录 `blocked`，不得按名称结束现有浏览器或临时下载来继续。

## 敏感信息

所有套件的控制台、Artifact、失败输出和交接摘要都不得回显秘密或原始真实运行现场。
