#!/usr/bin/env python3
"""Запись 2D-карты зон (/place_zones/map от scene_manager) во время теста: кадр сохраняется, когда
карта заметно изменилась (> --min-px пикселей, не чаще --min-gap с), плюс журнал map.log.

  python3 place_map_record.py --out ~/demo/map        # Ctrl+C — стоп (последний кадр — last.png)
Запускается из run_sim_test.sh. Картинки — для docs/PLACE_MAP.md.
"""
import argparse
import os
import time

import cv2
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import Image


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', required=True)
    ap.add_argument('--min-px', type=int, default=300)
    ap.add_argument('--min-gap', type=float, default=1.0)
    a, ros_args = ap.parse_known_args()
    os.makedirs(a.out, exist_ok=True)
    rclpy.init(args=ros_args)
    node = Node('place_map_record')
    st = {'prev': None, 't': 0.0, 'n': 0, 'last': None}
    log = open(os.path.join(a.out, 'map.log'), 'a')

    def on_map(m):
        img = np.frombuffer(m.data, np.uint8).reshape(m.height, m.step // 3, 3)[:, :m.width].copy()
        st['last'] = img
        now = time.time()
        prev = st['prev']
        if prev is not None and prev.shape == img.shape:
            diff = int(np.count_nonzero(np.any(prev != img, axis=-1)))
            if diff < a.min_px or now - st['t'] < a.min_gap:
                return
        else:
            diff = -1
        st['n'] += 1
        name = f"{st['n']:03d}_{time.strftime('%H%M%S')}.png"
        cv2.imwrite(os.path.join(a.out, name), img)
        log.write(f"{time.strftime('%H:%M:%S')} {name} изменилось пикселей {diff}\n")
        log.flush()
        st['prev'], st['t'] = img, now

    qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(Image, '/place_zones/map', on_map, qos)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, Exception):  # noqa: BLE001 — в Kilted SIGINT = ExternalShutdownException
        pass
    if st['last'] is not None:
        cv2.imwrite(os.path.join(a.out, 'last.png'), st['last'])
    log.write(f"кадров {st['n']}\n")
    log.close()


if __name__ == '__main__':
    main()
