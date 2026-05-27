# 打印机耗材监控系统

这是一个标准 Python 项目，用于在公司局域网内监控以太网打印机的墨盒/硒鼓余量。

当前版本优先使用 SNMP Printer-MIB 读取耗材信息，不依赖第三方 Python 包。
系统也会尽量读取标准 SNMP 打印机状态和告警信息，例如卡纸、缺纸、门打开、离线、耗材异常等；不同品牌支持程度不同，读不到时页面会显示 `-`。

## 项目结构

```text
.
├─ configs/
│  └─ config.json              # 首次运行自动生成
├─ data/
│  └─ printer_monitor.sqlite3  # 首次运行自动生成
├─ scripts/
│  ├─ run.ps1
│  └─ collect_once.ps1
├─ src/
│  └─ printer_monitor/
│     ├─ __main__.py
│     ├─ collector.py
│     ├─ config.py
│     ├─ daily_log.py
│     ├─ discovery.py
│     ├─ mibs.py
│     ├─ models.py
│     ├─ snmp.py
│     ├─ storage.py
│     ├─ web.py
│     └─ static/
├─ 启动-打印机监控.bat
├─ 后台启动-打印机监控.vbs
└─ 停止-打印机监控.bat
```

## 快速使用

1. 双击 `启动-打印机监控.bat` 运行一次，程序会自动生成 `configs/config.json`。
2. 打开 `configs/config.json`。
3. 在 `manual_ips` 中填入打印机 IP：

```json
"manual_ips": [
  "192.168.1.20",
  "192.168.1.21"
]
```

也可以填网段：

```json
"networks": [
  "192.168.1.0/24"
]
```

系统已经内置楼层网段：

```json
"floors": {
  "west-8": "10.90.8.0/24",
  "west-9": "10.90.9.0/24",
  "west-10": "10.90.10.0/24",
  "east-10": "10.100.10.0/24",
  "east-11": "10.100.11.0/24",
  "center-12-15": "10.80.12.0/24"
}
```

页面上可以选择“全部区域”“西村”“东村”“大家中心”，再选择对应楼层。大家中心的 `10.80.12/13/14/15/17.*` 会分别显示为 `15/16/17/19/21 楼`。选择某一楼层后点击“扫描当前楼层”，只会扫描该范围对应网段。

4. 日常使用可以双击 `后台启动-打印机监控.vbs`。
5. 浏览器访问：

```text
http://127.0.0.1:8765
```

6. 点击“立即采集”。

## 命令行运行

```powershell
$env:PYTHONPATH="src"
python -m printer_monitor
```

单次采集测试：

```powershell
$env:PYTHONPATH="src"
python -m printer_monitor --collect-once
```

立即写入一次耗材日志：

```powershell
$env:PYTHONPATH="src"
python -m printer_monitor --write-log-once
```

## 每日耗材日志

系统会每天自动记录两次耗材日志：上午 `09:00`、晚上 `18:00`。

日志保存在：

```text
data/consumable_logs
```

文件名示例：

```text
耗材日志-2026-05-27.csv
```

日志记录字段：

- 记录时间
- IP
- 型号
- 耗材名称
- 余量
- 状态

日志只记录墨粉/墨盒等耗材，不记录硒鼓、感光鼓、鼓组件。

配置项在 `configs/config.json` 中：

```json
"consumable_log": {
  "enabled": true,
  "times": [
    "09:00",
    "18:00"
  ],
  "path": "data/consumable_logs"
}
```

## 关键配置

- `server.host`：默认 `127.0.0.1`，只允许本机访问。
- `server.port`：默认 `8765`。
- `snmp.community`：SNMP 团体名，常见默认值是 `public`。
- `collection.interval_minutes`：自动采集间隔，默认 60 分钟。
- `collection.low_level_warning`：低余量提醒阈值，默认 30%。
- `collection.low_level_critical`：严重低余量阈值，默认 15%。
- `collection.scan_workers`：并发扫描数量，默认 32。
- `printers.floors`：楼层和网段对应关系。
- `printers.auto_discover_local_networks`：是否额外自动扫描本机所在网段，默认关闭。
- `consumable_log.enabled`：是否开启每日耗材日志。
- `consumable_log.times`：每天写入日志的时间点。
- `consumable_log.path`：耗材日志保存目录。

如果要让局域网其他电脑访问，把 `server.host` 改成：

```json
"host": "0.0.0.0"
```

然后用这台电脑的内网地址访问：

```text
http://本机IP:8765
```

## 采集不到数据时检查

1. 打印机是否开启 SNMP。
2. SNMP 团体名是否正确。
3. 公司网络是否允许访问 UDP 161。
4. 打印机 IP 是否正确。
5. 打印机是否只支持网页登录而不开放 SNMP。

只支持网页登录的设备，后续可以在 `src/printer_monitor/` 下增加 HTTP 抓取适配器。
