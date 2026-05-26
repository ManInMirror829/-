@echo off
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do (
  taskkill /PID %%a /F
)
echo 已尝试停止 8765 端口上的打印机监控服务。
pause
