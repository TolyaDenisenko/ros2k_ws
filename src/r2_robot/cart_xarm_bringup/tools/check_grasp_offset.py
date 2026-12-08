#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check_grasp_offset — насколько точно присоска попадает в центр предмета (симуляция).

В момент захвата (/vacuum_gripper/held сменился с пустого на имя модели) берёт:
  * где кончик присоски: TF odom -> link_tcp (в симуляции тележки odom = мир Gazebo);
  * где центр предмета на самом деле: поза модели из Gazebo (/gz/object_pose, мост PosePublisher);
и печатает промах в плане (мм) — расстояние от оси присоски до центра верхней грани. Ещё печатает
каждый предмет, сдвинутый на 1 см и больше, когда его не держали (задела рука или соседний предмет). Пишет строки в
--out (CSV) и в конце — среднее и максимум.

  # запущен cart_pick_gz (или arm_table_gz: там --frame world)
  python3 check_grasp_offset.py --out ~/grasp_offset.csv        # работает, пока не Ctrl+C

Промах до ~5 мм присоска диаметром ~3 см переживает; 1.5 см и больше — захват краем.
"""
import argparse
import csv
import math
import os
import time

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import String
from tf2_msgs.msg import TFMessage
from tf2_ros import Buffer, TransformListener


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--frame', default='odom', help='кадр TF, совпадающий с миром Gazebo')
    ap.add_argument('--tcp', default='link_tcp')
    ap.add_argument('--out', default=os.path.expanduser('~/grasp_offset.csv'))
    a = ap.parse_args()
    rclpy.init()
    n = Node('check_grasp_offset')
    buf = Buffer()
    TransformListener(buf, n)
    poses = {}            # модель -> (x, y, z)
    st = {'held': ''}
    rows = []

    rest = {}             # модель -> поза, когда её никто не держал (для поиска «задетых» предметов)

    def on_pose(m):
        for t in m.transforms:
            name = t.child_frame_id.split('::')[-1]
            p = (t.transform.translation.x, t.transform.translation.y, t.transform.translation.z)
            poses[name] = p
            if st['held'] == name:
                rest.pop(name, None)
                continue
            r = rest.get(name)
            if r is None:
                rest[name] = p
            elif math.dist(r[:2], p[:2]) > 0.01:   # сдвинулся в плане на 1 см без захвата — задели
                # (по высоте не смотрим: отпущенный предмет падает на place_drop ~2 см)
                print(f'{time.strftime("%H:%M:%S")} {name}: СДВИНУТ без захвата на '
                      f'{math.dist(r[:2], p[:2]) * 1000:.0f} мм ({r[0]:.3f}, {r[1]:.3f}) -> ({p[0]:.3f}, {p[1]:.3f})',
                      flush=True)
                rest[name] = p

    def on_held(m):
        prev, st['held'] = st['held'], m.data
        if not m.data or prev:
            return
        name = m.data
        try:
            tr = buf.lookup_transform(a.frame, a.tcp, rclpy.time.Time()).transform.translation
        except Exception as e:      # noqa: BLE001
            print(f'{name}: нет TF {a.frame} -> {a.tcp}: {e}', flush=True)
            return
        if name not in poses:
            print(f'{name}: нет позы из Gazebo', flush=True)
            return
        ox, oy, oz = poses[name]
        d = math.hypot(tr.x - ox, tr.y - oy) * 1000
        rows.append((time.strftime('%H:%M:%S'), name, round(d, 1), round((tr.x - ox) * 1000, 1),
                     round((tr.y - oy) * 1000, 1)))
        print(f'{name}: промах {d:.1f} мм (dx {rows[-1][3]:+.1f}, dy {rows[-1][4]:+.1f} мм, мир)', flush=True)
        with open(a.out, 'a', newline='') as f:
            csv.writer(f).writerow(rows[-1])

    n.create_subscription(TFMessage, '/gz/object_pose', on_pose, 50)
    n.create_subscription(String, '/vacuum_gripper/held', on_held,
                          QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
    print(f'жду захватов… (CSV: {a.out})', flush=True)
    try:
        rclpy.spin(n)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        if rows:
            ds = [r[2] for r in rows]
            print(f'захватов {len(ds)}: промах средний {sum(ds) / len(ds):.1f} мм, макс {max(ds):.1f} мм')
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
