# DevEco2API Windows 版说明

本分支 `feat/windows-support` 为 Windows 提供与 macOS 版功能对齐的桌面端（基于 Python 标准库 `tkinter` + 内嵌 `uvicorn` 线程，零额外 GUI 运行时依赖）。

## 功能
- 一键启停本地 OpenAI & Anthropic 兼容网关（默认 `http://127.0.0.1:10102`）
- ccswitch 连接信息区：一键复制 **Base URL**、**API Key**（可随机生成）、**默认模型**（支持刷新 `/v1/models` 下拉选择）
- 华为账号 OAuth 登录与状态展示
- 代理设置：端口、`session_reuse`、`auto_map_claude_models`、打开软件自动启动服务、**开机自动启动**（写入当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`）
- 实时运行日志
- 配置文件持久化在 `%APPDATA%\DevEco2API\config.toml`

## 小窗口与高 DPI 适配
- 整个页面支持鼠标滚轮/触摸板滚动（含标题、卡片、输入框、按钮、下拉框等任意位置）；指针位于运行日志上时优先滚日志，日志到达顶部/底部后自动衔接滚动整页。
- 页面在窄窗口下自动重排：标题区与主按钮改为上下排布，协议选项/模型标题/账号按钮自动换行，复制行与输入框随视口收缩，协议提示、复选框文字按可用宽度重新折行；不再出现右侧内容被截断、底部控件被挤扁或日志区消失。
- 窗口尺寸、最小尺寸、间距、滚动步长和初始高度全部按系统 DPI 缩放计算（如 150%/200% 下自动放大物理像素），初始窗口会按工作区高度自适应，默认尽量完整显示整页。
- 最小窗口为 320×360 逻辑像素；窗口更小时内容仍可滚动查看，不会丢失右侧/底部控件。

## 界面设计（对齐 macOS SwiftUI 版）
- 整页浅灰分组背景 + 白色圆角卡片，卡片外是带图标的小节标题：`ccswitch 连接信息` / `华为账号` / `代理设置` / `运行日志`；使用系统自带 Segoe Fluent Icons / MDL2 图标字体，不引入额外图片或运行时依赖。
- Header：`DevEco2API` 粗体标题 + 圆点/淡色胶囊状态（运行中 / 启动中 / 已停止）+ 副标题；右上角是与 macOS 端一致的蓝色大号开关，直接控制服务启停。
- 连接信息：`兼容协议` 使用 macOS 风格分段选择器（选定项为白色浮起胶囊），窄窗口自动改用短标签并在更窄时移到标签下方；输入框为圆角描边样式（聚焦时蓝色高亮），按钮为白底描边 `复制` / `随机` 与蓝色链接样式 `刷新上游模型`；刷新模型后输入框右侧出现下拉箭头菜单。
- 华为账号：左侧状态图标 + 文字（未登录为橙色警告、已登录为绿色对勾），右侧为蓝色主按钮（登录中禁用并显示“登录中...”）。
- 代理设置：macOS 风格蓝色圆角复选框 + 胶囊开关（自绘，含 hover / pressed / disabled / focus 状态），右侧“保存并重启服务”为白底描边按钮。
- 运行日志：`DisclosureGroup` 风格折叠标题（点击箭头/标题收起或展开，默认展开），展开后是圆角日志面板（等宽字体、可选中复制、独立细滚动条）+ 右侧“清空日志”链接按钮。
- 自绘控件位于 `windows/ui_widgets.py`，全部使用标准库 Tkinter；文本输入仍内嵌原生 `tk.Entry`，日志仍内嵌原生 `tk.Text`，保留输入法、选区、复制粘贴和键盘 Tab 导航。

回归测试（需要可用的桌面会话）：
```powershell
.venv\Scripts\python.exe -m unittest tests.test_windows_gui -v
```

## 方式一：直接从源码运行（Windows PowerShell）
```powershell
uv sync
uv run python windows\deveco2api_gui.py
```

## 方式二：打包成单文件 `DevEco2API.exe`
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows_exe.ps1
```
产物位于 `dist\DevEco2API.exe`，内置 `windows\AppIcon.ico` 图标，双击即可运行。
