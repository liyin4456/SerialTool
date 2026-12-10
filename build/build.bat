@echo off
rem 一键打包：生成 dist\SerialTool.exe（单文件、免安装）
chcp 65001 >nul
cd /d "%~dp0.."

echo [1/3] 安装依赖...
python -m pip install -r requirements.txt
if errorlevel 1 goto :fail

echo [2/3] 生成图标...
python build\make_icon.py
if errorlevel 1 goto :fail

echo [3/3] PyInstaller 打包...
python -m PyInstaller --noconfirm --clean --distpath dist --workpath .pyi-work build\SerialTool.spec
if errorlevel 1 goto :fail

echo.
echo 打包完成：dist\SerialTool.exe
echo 可在未安装 Python 的 Windows 10/11 x64 机器上双击运行。
exit /b 0

:fail
echo 打包失败，请检查上方错误信息。
exit /b 1
