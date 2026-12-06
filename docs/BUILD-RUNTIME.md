# 构建内置 Python 运行时(离线完整包)

> 目的: 打出的「离线完整包」自带 Python 3.12, 用户机器**不需要安装 Python**,
> 也不修改系统 PATH。仅 Windows x64。包内根目录为 `botcabin/`(技术标识)。

## 一次性准备(构建机执行)

```powershell
cd <项目目录>
New-Item -ItemType Directory -Force build | Out-Null
curl.exe -L --retry 3 -o build\python-embed.zip `
  https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip
Expand-Archive -Path build\python-embed.zip -DestinationPath build\runtime -Force
```

编辑 `build\runtime\python312._pth`, 在 `.` 下一行加入:

```
Lib\site-packages
```

把运行时依赖装进 runtime(只用构建机的 pip, 产物是纯 Python 包):

```powershell
python -m pip install --no-deps --target build\runtime\Lib\site-packages websockets==12.0
build\runtime\python.exe -c "import websockets;print(websockets.__version__)"
```

最后打离线完整包:

```powershell
python scripts\build_embedded.py
# 产物: dist\BotCabin-离线完整包-v1.0.0-beta.1.zip
```

## 运行时说明

- 使用 python.org 官方 **embeddable** 包(PSF 许可证随包自带 `runtime/LICENSE.txt`);
- embeddable 包没有 pip, 所以依赖在构建机预置进 `Lib\site-packages`;
- 应用侧通过 `install.bat` / `configure_token.bat` 优先探测 `%~dp0runtime`,
  安装器 (`install_setup.py`) 也会把 runtime 复制到安装目录并用它拉起所有进程;
- 运行时自检项已加入 `scripts/verify_install.py`(「内置 Python 运行时」)。

## 正式发布用 EXE 安装器(建议)

当前仓库用 BAT 一键安装可完整跑通(功能不受影响)。公开正式版建议用
**Inno Setup 6** 封装成 `Setup.exe`(需要安装 Inno Setup 与代码签名证书):

- 打包内容 = 离线完整包(含 runtime);
- 安装到 `%LOCALAPPDATA%\Programs\botcabin`(per-user, 不需管理员);
- 写 HKCU Run 两个自启键、桌面快捷方式;
- 注册卸载项(设置→应用→卸载);
- 安装完成页勾选"立即打开控制台";
- 用 Authenticode 证书签名, 降低 SmartScreen 拦截。

建议脚本骨架(安装 Inno 后可执行):

```ini
[Setup]
AppName=BotCabin
AppVersion=1.0.0-beta.1
DefaultDirName={localappdata}\Programs\botcabin
PrivilegesRequired=lowest
OutputBaseFilename=BotCabin-Setup-1.0.0-beta.1
Compression=lzma2
SolidCompression=yes

[Files]
Source: "dist\stage\botcabin\*"; DestDir: "{app}"; Flags: recursesubdirs

[Icons]
Name: "{userdesktop}\打开控制台"; Filename: "{app}\configure_token.bat"
Name: "{userdesktop}\启动 BotCabin 守护"; Filename: "{app}\启动 BotCabin 守护.bat"

[Run]
Filename: "{app}\runtime\pythonw.exe"; Parameters: """{app}\scripts\configure_token.py"" --no-browser"; Flags: runhidden nowait
```

> 为什么不做 PyInstaller 全量冻结: 本产品大量使用动态插件加载
> (`plugins/*.plugin.json`、`module:<driver>`、热重载), 冻结后动态 import 会断;
> 用「官方 embeddable runtime + 源码脚本」既免环境又保留插件机制。
