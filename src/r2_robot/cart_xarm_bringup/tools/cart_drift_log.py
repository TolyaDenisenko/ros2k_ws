#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cart_drift_log — кто сдвинулся: тележка в мире или груз на плите (симуляция cart_pick_gz).

Истинные позы — из Gazebo (/world/<мир>/dynamic_pose/info, не одометрия): тележка в мире и
каждый предмет В КООРДИНАТАХ ТЕЛЕЖКИ. Скорость руки — из /joint_states (joint1..6), углы колёс — /cart/wheel_joint_states. Раз в 0.1 с
пишет строку CSV, а в консоль — события:
  * ТЕЛЕЖКА: тележка сместилась в мире на 2 мм и больше (или повернулась на 0.2°) с прошлого события;
  * ГРУЗ: предмет на плите сместился ОТНОСИТЕЛЬНО ТЕЛЕЖКИ на 3 мм и больше, когда его не держали.
Если груз «сдвинулся» в мире, а относительно тележки стоит — значит, поехала тележка.

  ROS_DOMAIN_ID=.. GZ_PARTITION=.. python3 cart_drift_log.py --out drift.csv
"""
import argparse
import csv
import math
import threading
import time

import rclpy
from gz.msgs11.pose_v_pb2 import Pose_V
from gz.transport14 import Node as GzNode
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import JointState
from std_msgs.msg import String


def yaw_of(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--world', default='cart_xarm_world_offline')
    ap.add_argument('--cart', default='cart_xarm6')
    ap.add_argument('--objects', nargs='+', default=['cube', 'parallelepiped', 'cylinder', 'cylinder_2'])
    ap.add_argument('--out', default='cart_drift.csv')
    a = ap.parse_args()

    lock = threading.Lock()
    poses = {}                                   # имя -> (x, y, yaw)

    def on_gz(msg):
        with lock:
            for p in msg.pose:
                if p.name == a.cart or p.name in a.objects:
                    poses[p.name] = (p.position.x, p.position.y, yaw_of(p.orientation))

    gz = GzNode()
    gz.subscribe(Pose_V, f'/world/{a.world}/dynamic_pose/info', on_gz)

    rclpy.init()
    n = Node('cart_drift_log')
    st = {'arm_vel': 0.0, 'held': '', 'wheels': {}}

    def on_js(m):
        v = [abs(m.velocity[i]) for i, nm in enumerate(m.name) if nm.startswith('joint') and i < len(m.velocity)]
        if v:
            st['arm_vel'] = max(v)

    def on_wheels(m):
        st['wheels'] = dict(zip(m.name, m.position))

    n.create_subscription(JointState, '/joint_states', on_js, 10)
    # углы колёс (DiffDrive): если тележка едет, а углы стоят — колёса СКОЛЬЗЯТ, а не катятся
    n.create_subscription(JointState, '/cart/wheel_joint_states', on_wheels, 10)
    n.create_subscription(String, '/vacuum_gripper/held', lambda m: st.__setitem__('held', m.data),
                          QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))

    f = open(a.out, 'w', newline='')
    w = csv.writer(f)
    w.writerow(['t', 'arm_vel', 'held', 'cart_x', 'cart_y', 'cart_yaw_deg']
               + [f'{o}_{k}' for o in a.objects for k in ('rx', 'ry')] + ['wheels'])
    ref_cart = None
    ref_rel = {}
    t0 = time.monotonic()

    def rel(o, c):
        dx, dy = o[0] - c[0], o[1] - c[1]
        cs, sn = math.cos(-c[2]), math.sin(-c[2])
        return (cs * dx - sn * dy, sn * dx + cs * dy)

    def tick():
        nonlocal ref_cart
        with lock:
            c = poses.get(a.cart)
            objs = {o: poses.get(o) for o in a.objects}
        if c is None:
            return
        ts = time.strftime('%H:%M:%S')
        arm = f'рука {"ДВИЖЕТСЯ" if st["arm_vel"] > 0.02 else "стоит"} ({st["arm_vel"]:.2f} рад/с)'
        if ref_cart is None:
            ref_cart = c
            print(f'{ts} старт: тележка ({c[0]:.4f}, {c[1]:.4f}), курс {math.degrees(c[2]):.2f}°', flush=True)
        d = math.dist(c[:2], ref_cart[:2])
        dyaw = math.degrees(c[2] - ref_cart[2])
        if d >= 0.002 or abs(dyaw) >= 0.2:
            print(f'{ts} ТЕЛЕЖКА сдвинулась на {d * 1000:.1f} мм, поворот {dyaw:+.2f}° '
                  f'(в мире ({c[0]:.4f}, {c[1]:.4f})); {arm}; держит: {st["held"] or "—"}', flush=True)
            ref_cart = c
        row = [round(time.monotonic() - t0, 2), round(st['arm_vel'], 3), st['held'],
               round(c[0], 4), round(c[1], 4), round(math.degrees(c[2]), 3)]
        for o in a.objects:
            p = objs[o]
            if p is None:
                row += ['', '']
                continue
            r = rel(p, c)
            row += [round(r[0], 4), round(r[1], 4)]
            if st['held'] == o:
                ref_rel.pop(o, None)
                continue
            rr = ref_rel.get(o)
            if rr is None:
                ref_rel[o] = r
            elif math.dist(r, rr) >= 0.003:
                print(f'{ts} ГРУЗ {o} сдвинулся ОТНОСИТЕЛЬНО ТЕЛЕЖКИ на {math.dist(r, rr) * 1000:.1f} мм; {arm}',
                      flush=True)
                ref_rel[o] = r
        row.append(' '.join(f'{k}={v:.4f}' for k, v in sorted(st['wheels'].items())))
        w.writerow(row)

    n.create_timer(0.1, tick)
    print(f'пишу {a.out}', flush=True)
    try:
        rclpy.spin(n)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        f.close()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
