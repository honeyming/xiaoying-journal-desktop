# 小樱随记桌面 / 自托管服务

这是公开版 `xiaoying-journal` Android 应用的可选自托管同步后端。它只包含
journal 相关的存储、媒体、上传、备份、编辑规划接口和桌面 Web 页面，不包含
音乐、广播、新闻、语音助手或私人 Agent 服务。

当前版本：`0.1.0`。提供以下两种运行方式：

- **无 Python 的 Windows 单文件版**：`XiaoyingJournal.exe`，内置托盘和本地服务；
- **源码运行/开发方式**：Python 服务 + PowerShell 安装脚本。

当前 Windows 单文件版为未签名构建；发布页会明确标注 unsigned 并提供
SHA-256。配置公开代码签名证书与 Secrets 后，同一发布流程会自动签名并校验
后续版本。服务默认只监听 `127.0.0.1:8788`。

## Windows 单文件版

直接双击 `XiaoyingJournal.exe` 即可驻留系统托盘并启动本地服务。也可以运行发行
目录里的安装脚本，把它复制到 `%LOCALAPPDATA%\Programs\XiaoyingJournal` 并创建
开始菜单快捷方式：

```powershell
powershell -ExecutionPolicy Bypass -File .\install-bundled-windows.ps1
```

托盘菜单：

- 左键或 `Open Xiaoying Journal`：启动本地服务并打开桌面随记；
- `Pair a Phone`：生成并复制一次性配对码；首次会询问电脑的 Tailscale/局域网
  地址，并在用户确认后允许非本机连接；
- `Set Phone Address…`：修改手机可访问的电脑地址；
- `Allow Phone Connections`：切换是否监听局域网/Tailscale；默认关闭，只监听
  `127.0.0.1`；
- `Restart Service`：重启内置本地服务；
- `Start with Windows`：写入当前用户的 Windows 启动项；
- `Open Data Folder`：打开日记与 `desktop.log` 所在目录；
- `Exit`：退出托盘并停止它自己启动的本地服务。

`uninstall-bundled-windows.ps1` 只移除程序和快捷方式，保留
`%LOCALAPPDATA%\XiaoyingJournal` 中的日记数据。

### 构建单文件版

需要 Python `3.12`–`3.14`，运行：

```powershell
.\scripts\build-windows.ps1
```

脚本会创建隔离构建环境、安装运行与 PyInstaller 打包依赖并生成：

- `dist\XiaoyingJournal-windows-x64\XiaoyingJournal.exe`
- `SHA256SUMS.txt`
- 安装/卸载脚本、README、SECURITY 和 LICENSE

当前开发机验证的未签名构建大小约 `34 MB`。构建产物在 `.gitignore` 中，不提交
进源码仓库，应由公开 CI 或发布流程生成。公开签名配置、标签和草稿 Release
流程见 [docs/RELEASING.md](docs/RELEASING.md)。

## 源码方式运行

需要 Windows 10/11 与 Python `3.12`–`3.14`。在仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1
```

默认安装到 `%LOCALAPPDATA%\Programs\XiaoyingJournal`，日记数据单独保存在
`%LOCALAPPDATA%\XiaoyingJournal`。安装脚本会创建虚拟环境、安装依赖以及
“打开 / 配对新设备 / 已配对设备 / 卸载”开始菜单入口。可加
`-StartWithWindows` 创建仅监听 `127.0.0.1` 的登录启动项；可用
`-InstallDir` 指定其他安装位置。

卸载会移除程序、虚拟环境和快捷方式，但保留日记数据目录，供升级或重装继续
使用。卸载脚本在删除前会检查安装目录中的项目标识，不会清理普通文件夹。

## 手动运行

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python.exe -m app.main
```

启动后：

- 健康检查：`http://127.0.0.1:8788/health`
- 桌面页面：`http://127.0.0.1:8788/v1/journal/view`
- API 前缀：`/v1/journal/*`
- 默认数据目录：Windows `%LOCALAPPDATA%\XiaoyingJournal`，其他平台
  `~/.xiaoying-journal`

## 桌面页面

- 时间线图片使用后端的缩略图接口、`loading="lazy"` 和视口感知加载；缩略图失败时
  才回退原图，不再一次拉取所有原文件；
- 单图使用较大主图，多图使用紧凑网格；点击任意图片打开灯箱，可用左右按钮、
  `←/→` 和 `Esc` 切换或关闭；
- 图片、视频、语音和普通文件均有独立删除按钮。删除附件保留随记正文和其他
  附件；手机接收模式会调用手机本地 API 同步删除，旧版手机服务不支持时明确
  报错而不会误删 Windows 本地副本；
- 发帖文字保存在 `localStorage`，附件二进制保存在浏览器 IndexedDB；刷新或重新
  打开会同时恢复文字和已选附件，发送成功后一起清除。浏览器禁止本地存储或
  配额不足时会保留文字草稿并明确提示附件未能写入；
- 支持 `Ctrl/Command+S` 保存草稿、`Ctrl/Command+Enter` 发送、粘贴图片以及把
  文件拖入发帖框；
- 支持 `Ctrl/Command+K` 搜索、`Ctrl/Command+N` 新随记、`Alt+←/→` 切天；
  图片、视频、语音和普通附件均可单独保存到本机，图片灯箱也提供保存按钮；
- 语音卡显示真实播放进度与已播/总时长；编辑随记时可点选已有标签建议；所有
  对话框支持 `Esc` 关闭和 Tab 焦点循环，图片灯箱关闭后回到原图片；
- 桌面主区域采用居中的日志时间线，附件、语音与发送使用独立控制；窄窗口会把
  日期、月历、主题、备份、回收站、手机接收和数据目录收进完整导航抽屉；
- “回顾”只在展开时加载，并停止后台高频自动调用；列表、空状态、错误重试和
  同步状态都保留在原区域内；
- 侧栏可切换 `跟随系统 / 浅色 / 深色`，会记住选择并随系统主题变化；
- 启动时读取服务器 `capabilities`，在选文件时按实际数量、单文件和合计上限
  提前提示；旧服务器或手机接收模式使用保守回退值。连接中断时保留当前时间线并
  显示 `offline`，恢复后自动刷新。

首次运行会在数据目录生成 `token.txt`。也可以通过
`XIAOYING_JOURNAL_TOKEN` 指定自己的高熵 Token。页面只在回环地址
（`127.0.0.1` / `::1`）可打开；手机或其他设备通过带 `Authorization: Bearer`
的 API 访问。

## 与手机配对

桌面服务默认只在本机监听，所以电脑上的浏览器可直接打开页面，但手机不能直接
连接。要用手机访问，电脑和手机先处于同一个可信局域网或 Tailscale 网络，再由
用户显式启动网络监听：

```powershell
.\scripts\run-windows.ps1 -Bind 0.0.0.0 -AllowNetwork `
  -PublicUrl "http://100.x.y.z:8788"
```

把 `100.x.y.z` 换成电脑的 Tailscale 地址（或可信局域网地址），并用防火墙
只允许所需网络。不要把明文 HTTP 服务直接暴露到公网；远程使用应放在
Tailscale 或自己配置的 HTTPS 后面。

服务运行时生成一次性、两分钟有效的配对码：

```powershell
.\scripts\new-pairing-code.ps1 -ServerUrl "http://100.x.y.z:8788"
```

脚本会显示 `XXXX-XXXX` 配对码和 `xiaoying://pair?...` 邀请链接，并把邀请
复制到剪贴板。在手机公开版中打开 **Settings → Windows sync · optional**，
把邀请粘贴到 **Desktop pairing invite**，点击 **Pair with Windows**；也可以
直接打开该邀请链接，应用只会填入并展开设置，仍需用户点击确认。配对码只能
使用一次，手机换取的是独立设备 Token。

查看和撤销已配对设备：

```powershell
.\scripts\list-devices.ps1
.\scripts\revoke-device.ps1 -DeviceId device-xxxxxxxxxxxx
```

`devices.json` 只保存设备 Token 的 SHA-256 摘要，不保存明文 Token。撤销后，
该设备立即失去 `/v1/journal/*` 和实时事件流的访问权限，不影响其他设备。

管理接口只接受来自 `127.0.0.1` / `::1` 且携带桌面主 Token 的请求；普通设备
Token 不能生成配对码、查看设备列表或撤销其他设备。

## 安全默认值

- 默认绑定 `127.0.0.1`，不会自动暴露到局域网或公网；
- `journal_web.html` 只允许本机访问，避免把嵌入 Token 的页面发给网络客户端；
- 自托管数据保存在用户指定的本地目录，不连接维护者服务器；
- 不要在不可信代理或公开反向代理后直接运行，除非额外配置 HTTPS 和访问控制；
- 同步失败、重复上传和恢复操作采用合并与幂等策略，不把空响应当作删除；
- `-AllowNetwork` 只解除脚本对非回环监听的拦截，不会自动配置防火墙、TLS、
  账号或公网穿透。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

测试只使用临时目录和合成数据，不读取真实日记。

发布前审计：

```powershell
.\scripts\audit-public-release.ps1 -RepositoryRoot .
```

审计会检查 Git 跟踪文件中的环境文件、签名材料、本地数据库、日志、密钥和
个人路径；维护者可在仓库外提供额外的私人关键词清单。

桌面页面仍由 `app/journal_web.html` 提供单页交互，纯规则已开始拆到
`app/static/journal_desktop_rules.js`（媒体识别、大小上限、主题选择等），
后续继续按输入、媒体和 API 适配层渐进拆分，避免一次性重写。

## 许可证

服务代码使用 MIT License；随单文件版打包的 Python 与第三方依赖保留各自许可证，
清单见 [docs/THIRD_PARTY_PACKAGES.md](docs/THIRD_PARTY_PACKAGES.md)。
