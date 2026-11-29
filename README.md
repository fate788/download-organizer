# 下载文件整理器

为 Windows 下载目录整理课件、截图、压缩包和安装包。先选择文件夹，查看每个文件的去向，确认后才移动。只处理选中目录的第一层文件。同名目标、正在下载的临时文件以及未识别类型会保留在原处。

- [网页流程体验](https://fate788.github.io/personal-blog/demos/organizer/index.html)
- [作品页及 Windows 运行包](https://fate788.github.io/personal-blog/projects/organizer/index.html)

## 用自己的目录前，先试一次

1. 打开 Windows 版，点「试用示例」。程序会另建一个示例目录，内含 PDF、CSV、文本、PNG、ZIP 和一个下载中的文件。
2. 查看预览。四个文件可以归类，目标目录内已有同名 PDF 会跳过，临时下载保留。
3. 确认整理后，打开整理历史并撤销，文件会恢复到原位置。如果原位置后来出现同名文件，应用保留两边并显示冲突。

Windows 运行包中的程序是 x64 免安装版。请解压后运行 `DownloadOrganizer.exe`。它没有签名，Windows 可能提示未知发布者。源码版在 Windows 的 Python 3.12 下运行 `python app.py`，无需第三方运行依赖。

## 验证与构建

- `python -m unittest discover -s tests -v` 运行文件操作回归。
- `node build-preview.mjs` 生成单文件网页演示，双击 `dist/index.html` 打开。演示的文件名和效果都来自固定示例。
- 用 `python -m pip install -r requirements-build.txt` 安装打包工具，再运行 `python -m PyInstaller --onefile --windowed --name DownloadOrganizer --icon assets/app.ico --add-data "assets/app.ico:assets" app.py`。

## 文件处理

移动前重新检查源文件与目标位置，避免旧预览导致误移。移动只在选定目录内进行，目标同名时跳过。每次移动和撤销都有持久记录，可恢复部分完成的批次。整理完成后创建的空分类目录会保留，便于再次使用。网页体验保存的是演示状态，桌面版在设备上执行真实操作。软件无需账号或联网。

Windows 移动按已核对的文件句柄执行，关闭覆盖选项。 [微软 FILE_RENAME_INFO 文档](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_rename_info)
