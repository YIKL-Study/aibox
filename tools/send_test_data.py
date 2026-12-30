"""曲线/帧解析实机测试数据发送器

用法（两个 USB-TTL 交叉对接：串口1 跑本脚本，串口2 连本软件看曲线）：
    python tools/send_test_data.py --port COM5
    python tools/send_test_data.py --port COM5 --baud 115200 --interval 0.2

发送三类数据，覆盖曲线单通道/双通道与帧解析验收：
1. temp=xx.xx            正弦波温度（曲线单通道）
2. T=xx.x H=xx.x         温湿度（曲线双通道）
3. AA 55 长度+CRC16帧    温度浮点帧（协议帧解析验收）
按 Ctrl+C 停止。
"""
import argparse
import math
import random
import struct
import time

import serial


def crc16_modbus(data):
    """CRC16-Modbus 校验（与 aibox.core.checksum 同算法）"""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def build_frame(temp):
    """构造帧解析测试帧：AA 55 + 长度1 + f32le温度 + CRC16-Modbus（小端）

    帧格式约定：长度值 = 长度字段后到帧尾的字节数（含2字节校验）→ 6
    """
    body = bytes([0xAA, 0x55, 0x06]) + struct.pack("<f", temp)
    return body + crc16_modbus(body).to_bytes(2, "little")


def main():
    """周期发送模拟数据：正弦温度 + 噪声，Ctrl+C 退出"""
    ap = argparse.ArgumentParser(description="曲线/帧解析测试数据发送器")
    ap.add_argument("--port", required=True, help="发送端串口号，如 COM5")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--interval", type=float, default=0.2, help="发送间隔秒")
    args = ap.parse_args()

    s = serial.Serial(args.port, args.baud, timeout=1)
    print("已打开 %s @%d，Ctrl+C 停止" % (args.port, args.baud))
    t = 0
    try:
        while True:
            # ① 正弦波温度（曲线单通道）
            temp = 25 + 5 * math.sin(t / 10) + random.uniform(-0.3, 0.3)
            s.write(("temp=%.2f\r\n" % temp).encode())
            # ② 温湿度（曲线双通道，每 2 拍发一次）
            if t % 2 == 0:
                humi = 60 + 10 * math.cos(t / 15) + random.uniform(-1, 1)
                s.write(("T=%.1f H=%.1f\r\n" % (temp, humi)).encode())
            # ③ 帧解析测试帧（设置页配 AA 55 / 偏移2 / 1字节 / CRC16-Modbus）
            if t % 5 == 0:
                s.write(build_frame(temp))
            t += 1
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        s.close()


if __name__ == "__main__":
    main()
