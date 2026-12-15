# bili_workspace v0.7.0

`bili_workspace` 是面向 **Windows 本机** 和 **Docker** 的私人 Bilibili 搜索、下载、任务管理与媒体库网站。

> 仅下载、保存和播放你有权使用的内容，并遵守适用法律、平台规则与版权要求。

## 当前能力

- 管理员可按视频关键词或 UP 主名称/UID 发现作品，普通用户可按精确 UID 或主页浏览 UP 主投稿；没有可下载候选时按需顺序续页，找到即停；
- 画质预览、原子批量下载和媒体库管理；普通用户固定使用全局最低清晰度门槛并自动选择最高可用画质；
- 任务进度与日志、暂停/继续/取消/重试，以及分组、标签、在线播放和当前设备导出；
- 一个管理员和多个普通用户，任务、日志、实时事件及设备导出按所有者隔离；
- 提供 Windows 单文件启动器，支持面向 NAS 的 Docker 镜像构建、验证和离线交付。真实 QNAP 上线方案暂缓。

当前源码的应用版本为 V0.7.0，数据库 schema 为 v5。各项能力的要求、实现与限制见[项目文档](docs/README.md)。

## 主要目录

- `app/`：Python 后端；
- `web/`：浏览器前端；
- `launcher/`：Windows amd64 单文件启动器源码、固定依赖与许可材料；源码重链接与布局边界见[启动器重链接说明](launcher/RELINKING.md)；
- `app/defaults/`：Windows 启动器与 Docker 共用的只读配置模板；
- `scripts/`：[开发、构建与验证脚本入口](scripts/README.md)；
- `docs/`：当前项目文档；
- `SoftwareTesting/`：测试治理与活动测试入口。

运行数据不在仓库内。用户选择的数据根固定包含 `config/`、`userdata/`、`downloads/`；其中配置、数据库、凭据、日志、缓存和媒体都由数据根持有。

## 构建与交付

- Windows 运行入口为仓库跟踪的 `dist/bili-workspace-launcher-0.7.0.exe`。它是维护者手工晋升的 Windows 打包快照，可能落后于 `main` 最新源码；其身份以配套 `launcher/current-build.json` 为准，不能用来证明未晋升源码已经打包。快照自带 Python 3.11、BBDown 和 FFmpeg，首次启动必须选择仓库外数据根。
- 修改 EXE 内嵌输入后，按[候选验证入口](SoftwareTesting/launcher/README.md#windows-单文件候选)单独完成打包、自检和全新数据根启动。候选默认在通过后清理，不上传也不替换仓库快照。维护者决定更新快照时，先核对[源码、远端 CI 和晋升条件](docs/运维/发布与回滚流程.md#3-windows-源码候选与打包快照)。
- Docker 构建与启动入口为 `docker/build-and-start.sh`，新部署默认从当前检出源码本地构建。
- 项目停止未来正式发布，不创建新的 tag、GitHub Release 或 GHCR 正式镜像；既有 V0.7.0 发布物仅作为冻结历史后备。
- 镜像打包、网络、备份、恢复、源码更新和回滚见[运维手册](docs/运维/README.md)。验证层级与测试选择见[测试治理总入口](SoftwareTesting/README.md)。

## 最短运行入口

Windows 打包快照（不等同于 `main` 最新源码）：

```powershell
git clone https://github.com/kachekakaka/bili_workspace.git
cd bili_workspace
.\dist\bili-workspace-launcher-0.7.0.exe
```

Docker 镜像打包、校验和离线交付见[操作手册](docs/运维/Docker镜像打包与离线交付.md)。


## 文档与测试

- [项目文档总入口](docs/README.md)
- [测试治理总入口](SoftwareTesting/README.md)
- [安全政策](SECURITY.md)
- [第三方声明](THIRD_PARTY_NOTICES.md)

## 已知边界

- BBDown 上游已停止维护，Bilibili 接口或扫码协议变化后可能需要替换下载适配层；
- 不提供开放注册、多管理员、匿名公开分享或每用户独立 Bilibili 凭据；
- 不自动为所有作品生成 HLS/多码率版本，兼容副本按需生成；
- 当前边界和验收口径以[需求文档](docs/需求文档.md)为准。
