import argparse
import asyncio
import contextlib
import csv
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice


HEART_RATE_SERVICE_UUID = "0000180d-0000-1000-8000-00805f9b34fb"
HEART_RATE_NOTIFY_CHAR_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
HEART_RATE_CONTROL_CHAR_UUID = "00002a39-0000-1000-8000-00805f9b34fb"
LIKELY_NAME_TOKENS = ("mi", "xiaomi", "band", "smart", "watch")


@dataclass
class DiscoveredDevice:
    ble_device: BLEDevice
    advertised_uuids: List[str]
    has_heart_rate_service: bool


@dataclass
class SelectedDevice:
    ble_device: BLEDevice


def format_name(device: BLEDevice) -> str:
    return device.name or "Unnamed Device"


def normalize_mac(address: str) -> str:
    return address.replace("-", ":").upper()


def looks_like_band(device: BLEDevice) -> bool:
    name = format_name(device).lower()
    return any(token in name for token in LIKELY_NAME_TOKENS)


def parse_selection(text: str, max_index: int) -> List[int]:
    indices: List[int] = []
    for chunk in re.split(r"[\s,，]+", text.strip()):
        if not chunk:
            continue
        if not chunk.isdigit():
            raise ValueError(f"无效编号: {chunk}")
        value = int(chunk)
        if value < 1 or value > max_index:
            raise ValueError(f"编号超出范围: {value}")
        if value not in indices:
            indices.append(value)
    if not indices:
        raise ValueError("至少选择一个设备")
    return indices


def parse_heart_rate(data: bytearray) -> int:
    payload = bytes(data)
    if len(payload) < 2:
        return 0

    flags = payload[0]
    is_16_bit = bool(flags & 0x01)
    if is_16_bit and len(payload) >= 3:
        return int.from_bytes(payload[1:3], byteorder="little")
    return payload[1]


def extract_advertised_uuids(advertisement_data: object) -> List[str]:
    service_uuids = getattr(advertisement_data, "service_uuids", None) or []
    return sorted(str(uuid).lower() for uuid in service_uuids)


class CsvLogger:
    def __init__(self, csv_dir: Path) -> None:
        self.csv_dir = csv_dir
        self.csv_dir.mkdir(parents=True, exist_ok=True)
        self._writers: Dict[str, csv.writer] = {}
        self._files = {}

    def write(self, device_name: str, address: str, heart_rate: int) -> None:
        key = normalize_mac(address)
        if key not in self._writers:
            filename = f"{key.replace(':', '-')}.csv"
            handle = open(self.csv_dir / filename, "a", newline="", encoding="utf-8-sig")
            writer = csv.writer(handle)
            if handle.tell() == 0:
                writer.writerow(["timestamp", "device_name", "address", "heart_rate"])
            self._writers[key] = writer
            self._files[key] = handle
        self._writers[key].writerow(
            [datetime.now().isoformat(timespec="seconds"), device_name, normalize_mac(address), heart_rate]
        )
        self._files[key].flush()

    def close(self) -> None:
        for handle in self._files.values():
            handle.close()
        self._files.clear()
        self._writers.clear()


class HyperateSession:
    def __init__(self, selected_device: SelectedDevice, csv_logger: Optional[CsvLogger]) -> None:
        self.device = selected_device.ble_device
        self.csv_logger = csv_logger
        self.client = BleakClient(self.device)

    @property
    def display_name(self) -> str:
        return f"{format_name(self.device)} [{normalize_mac(self.device.address)}]"

    async def run(self, stop_event: asyncio.Event) -> None:
        try:
            await self.client.connect()
            print(f"[连接成功] {self.display_name}")

            await self.ensure_heart_rate_service()
            await self.client.start_notify(HEART_RATE_NOTIFY_CHAR_UUID, self._handle_heart_rate)

            # Hyperate 使用标准心率服务订阅通知，并尝试写入 2A39。
            with contextlib.suppress(Exception):
                await self.client.write_gatt_char(HEART_RATE_CONTROL_CHAR_UUID, b"")

            print(f"[开始监听] {self.display_name} - hyperate")
            await stop_event.wait()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[设备异常] {self.display_name}: {exc}")
        finally:
            await self.shutdown()

    async def ensure_heart_rate_service(self) -> None:
        services = await self.client.get_services()
        service_uuids = {str(service.uuid).lower() for service in services}
        characteristic_uuids = {
            str(characteristic.uuid).lower()
            for service in services
            for characteristic in service.characteristics
        }
        if HEART_RATE_SERVICE_UUID not in service_uuids:
            raise RuntimeError("设备不包含标准心率服务 0x180D")
        if HEART_RATE_NOTIFY_CHAR_UUID not in characteristic_uuids:
            raise RuntimeError("设备不包含心率通知特征 0x2A37")

    def _handle_heart_rate(self, _sender: int, data: bytearray) -> None:
        heart_rate = parse_heart_rate(data)
        if heart_rate <= 0:
            return

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{now}] {self.display_name} 心率: {heart_rate} bpm")
        if self.csv_logger:
            self.csv_logger.write(format_name(self.device), self.device.address, heart_rate)

    async def shutdown(self) -> None:
        if self.client.is_connected:
            with contextlib.suppress(Exception):
                await self.client.stop_notify(HEART_RATE_NOTIFY_CHAR_UUID)
            with contextlib.suppress(Exception):
                await self.client.disconnect()


async def scan_devices(scan_time: float, show_all: bool) -> Tuple[List[DiscoveredDevice], int]:
    print(f"开始扫描蓝牙设备，持续 {scan_time:.0f} 秒...")
    discovered = await BleakScanner.discover(timeout=scan_time, return_adv=True)

    devices: List[DiscoveredDevice] = []
    for ble_device, advertisement_data in discovered.values():
        advertised_uuids = extract_advertised_uuids(advertisement_data)
        has_heart_rate_service = HEART_RATE_SERVICE_UUID in advertised_uuids
        devices.append(
            DiscoveredDevice(
                ble_device=ble_device,
                advertised_uuids=advertised_uuids,
                has_heart_rate_service=has_heart_rate_service,
            )
        )

    devices.sort(
        key=lambda item: (
            not item.has_heart_rate_service,
            not looks_like_band(item.ble_device),
            format_name(item.ble_device).lower(),
            item.ble_device.address,
        )
    )

    supported_count = sum(1 for item in devices if item.has_heart_rate_service)
    if show_all:
        return devices, supported_count
    return [item for item in devices if item.has_heart_rate_service], supported_count


def print_devices(devices: List[DiscoveredDevice], show_all: bool, supported_count: int) -> None:
    if not devices:
        if show_all:
            print("\n没有扫描到任何 BLE 设备。")
        else:
            print("\n没有扫描到广播标准心率服务 0x180D 的设备。")
            if supported_count == 0:
                print("如果你的设备不在广播里声明心率服务，可以加 `--show-all` 先显示全部设备。")
        return

    print("\n扫描结果:")
    for idx, device in enumerate(devices, start=1):
        band_mark = "疑似手环/手表" if looks_like_band(device.ble_device) else "其他 BLE 设备"
        service_mark = "广播含 0x180D" if device.has_heart_rate_service else "广播未声明 0x180D"
        print(
            f"{idx:>2}. {format_name(device.ble_device)} [{normalize_mac(device.ble_device.address)}] - "
            f"{band_mark} - {service_mark}"
        )

    if not show_all:
        print(f"\n当前仅显示广播里声明了标准心率服务的设备，共 {len(devices)} 个。")


def choose_devices(devices: List[DiscoveredDevice]) -> List[SelectedDevice]:
    while True:
        raw = input("\n请输入要监听的设备编号，可多选（如 1,3,4）: ").strip()
        try:
            chosen_indices = parse_selection(raw, len(devices))
            return [SelectedDevice(ble_device=devices[index - 1].ble_device) for index in chosen_indices]
        except ValueError as exc:
            print(exc)


async def monitor_selected_devices(selected_devices: List[SelectedDevice], csv_dir: Optional[Path]) -> None:
    csv_logger = CsvLogger(csv_dir) if csv_dir else None
    stop_event = asyncio.Event()
    sessions = [HyperateSession(item, csv_logger=csv_logger) for item in selected_devices]
    tasks = [asyncio.create_task(session.run(stop_event)) for session in sessions]

    try:
        await asyncio.gather(*tasks)
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，正在停止监听...")
        stop_event.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    except Exception:
        stop_event.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    finally:
        if csv_logger:
            csv_logger.close()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="按 Hyperate 方式同时监听多个 BLE 心率设备")
    parser.add_argument("--scan-time", type=float, default=8.0, help="扫描 BLE 设备的时长（秒），默认 8")
    parser.add_argument(
        "--csv-dir",
        type=Path,
        default=None,
        help="可选。把每个设备的心率写入单独 CSV 文件的目录。",
    )
    parser.add_argument(
        "--show-all",
        action="store_true",
        help="显示全部扫描到的 BLE 设备，而不只显示广播中声明 0x180D 的设备。",
    )
    return parser


async def async_main() -> None:
    parser = build_arg_parser()
    args = parser.parse_args()

    devices, supported_count = await scan_devices(args.scan_time, args.show_all)
    if not devices:
        print_devices(devices, args.show_all, supported_count)
        return

    print_devices(devices, args.show_all, supported_count)
    selected_devices = choose_devices(devices)

    print("\n说明:")
    print("1. 当前脚本只使用 Hyperate 的标准心率服务方式。")
    print("2. 设备需要暴露标准心率服务 0x180D 和通知特征 0x2A37。")
    print("3. 默认优先显示广播里已经声明 0x180D 的设备。")

    await monitor_selected_devices(selected_devices, csv_dir=args.csv_dir)


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        print("\n已退出。")


if __name__ == "__main__":
    main()
