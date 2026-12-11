# Windows DWG 写入桥

工作台调用 DrawingBridge.exe 将中间 DXF 写成毫米制 DWG 2000。程序先用 ACadSharp 重新打开新文件，再由上层调用 LibreDWG 复核内容。随包 DLL 与对应的许可证、NuGet 版本清单位于当前目录。

修改 DrawingBridge.cs 后，可在已安装 .NET Framework 4.8 的 Windows 机器中用 PowerShell 在本目录重新编译。

```powershell
& "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /optimize+ /target:exe /out:DrawingBridge.exe /reference:ACadSharp.dll DrawingBridge.cs
```
