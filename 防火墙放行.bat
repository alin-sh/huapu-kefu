@echo off
chcp 65001 >nul
echo 正在添加防火墙入站规则（需要管理员权限）...
netsh advfirewall firewall delete rule name="huapu-kefu-8766" >nul 2>&1
netsh advfirewall firewall add rule name="huapu-kefu-8766" dir=in action=allow protocol=TCP localport=8766
if %errorlevel%==0 (
    echo 放行成功：TCP 8766 端口已允许入站访问。
) else (
    echo 放行失败：请右键本文件，选择"以管理员身份运行"后重试。
)
pause
