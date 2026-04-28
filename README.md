# Hyperate 多设备心率监听

这个脚本只使用 `hyperate.apk` 的方式监听心率，不包含型号选择，也不包含私有认证流程。

核心逻辑对齐 Hyperate：

- 标准心率服务 `0x180D`
- 心率通知特征 `0x2A37`
- 控制特征 `0x2A39`

## 功能

- 扫描附近 BLE 设备
- 默认只显示广播里声明了标准心率服务 `0x180D` 的设备
- 按编号选择一个或多个设备
- 同时并发监听多个设备心率
- 可选保存为 CSV
- 可选用 `--show-all` 显示全部 BLE 设备

## 环境要求

- Windows 10/11
- Python 3.9+
- 电脑蓝牙支持 BLE

## 安装依赖

```powershell
py -3.9 -m pip install -r requirements.txt
```

## 运行

```powershell
py -3.9 .\miband_multi_hr.py
```

保存 CSV：

```powershell
py -3.9 .\miband_multi_hr.py --csv-dir .\logs
```

显示全部 BLE 设备：

```powershell
py -3.9 .\miband_multi_hr.py --show-all
```

## 说明

- 默认扫描结果会优先过滤出广播中已经声明 `0x180D` 的设备，这样更接近 Hyperate 的使用方式。
- 如果你的设备没有在广播中直接声明心率服务，但连接后实际上支持它，可以使用 `--show-all`。
- 如果设备不提供 `0x180D` 或 `0x2A37`，脚本会在连接后提示不支持。

