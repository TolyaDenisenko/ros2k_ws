#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_cart_modes — проверка режимов «езда» / «работа рукой» (mode_manager.py, docs/CART_MODES.md).

  GZ_PARTITION=<как у симуляции> ros2 launch cart_xarm_bringup cart_modes_gz.launch.py
  GZ_PARTITION=<то же> python3 test_cart_modes.py            # окно 2, когда в логе «mode_manager» и Nav2 поднялись

Что делает, по шагам:
  1. езда: замеряет нагрузку (сумма % ядра процессов симуляции за --cpu-window с) и число процессов;
     шлёт команду скорости в замок (/cmd_vel_to_lock) — тележка должна поехать;
  2. /cart_mode/work: время перехода; есть ли move_group; тормоз: та же команда — тележка стоять;
     нагрузка;
  3. /cart_mode/drive: время перехода; move_group должен исчезнуть; рука в позе для езды;
     команда скорости — снова едет; нагрузка.
Процессы симуляции ищутся по переменной GZ_PARTITION (должна быть задана и совпадать с симуляцией).
"""
import argparse
import os
import time

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import Bool, String
from std_srvs.srv import Trigger

HZ = os.sysconf('SC_CLK_TCK')


def sim_pids(part):
    want = f'GZ_PARTITION={part}'.encode()
    me = os.getpid()
    out = []
    for p in os.listdir('/proc'):
        if not p.isdigit() or int(p) == me:
            continue
        try:
            if want in open(f'/proc/{p}/environ', 'rb').read().split(b'\0'):
                out.append(int(p))
        except OSError:
            pass
    return out


def cpu_ticks(pids):
    t = {}
    for p in pids:
        try:
            f = open(f'/proc/{p}/stat').read().rsplit(')', 1)[1].split()
            t[p] = int(f[11]) + int(f[12])
        except OSError:
            pass
    return t


def measure(part, window):
    a = cpu_ticks(sim_pids(part))
    time.sleep(window)
    b = cpu_ticks(sim_pids(part))
    used = sum(b[p] - a[p] for p in b if p in a)
    names = set()
    for p in b:
        try:
            names.add(open(f'/proc/{p}/cmdline', 'rb').read().split(b'\0')[0])
        except OSError:
            pass
    ros_procs = sum(1 for p in b if _is_ros(p))
    return 100.0 * used / HZ / window, len(b), ros_procs


def _is_ros(p):
    try:
        c = open(f'/proc/{p}/cmdline', 'rb').read()
    except OSError:
        return False
    return b'--ros-args' in c


class T(Node):
    def __init__(self):
        super().__init__('test_cart_modes')
        lat = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.state, self.status, self.lock, self.odom = '', '', None, None
        self.create_subscription(String, '/cart_mode/state', lambda m: setattr(self, 'state', m.data), lat)
        self.create_subscription(String, '/cart_mode/status', self.on_status, lat)
        self.create_subscription(Bool, '/arm_drive_lock/state', lambda m: setattr(self, 'lock', m.data), lat)
        self.create_subscription(Odometry, '/odom', lambda m: setattr(self, 'odom', m), 10)
        self.pub = self.create_publisher(Twist, '/cmd_vel_to_lock', 10)
        self.work = self.create_client(Trigger, '/cart_mode/work')
        self.drive = self.create_client(Trigger, '/cart_mode/drive')

    def on_status(self, m):
        if m.data != self.status:
            print('     ', m.data, flush=True)
        self.status = m.data

    def spin(self, s):
        end = time.time() + s
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.05)

    def pos(self):
        p = self.odom.pose.pose.position
        return p.x, p.y

    def push(self, seconds=2.0, v=0.1):
        """Команда скорости в замок: сколько тележка проехала (м)."""
        self.spin(0.5)
        x0, y0 = self.pos()
        end = time.time() + seconds
        while time.time() < end:
            t = Twist()
            t.linear.x = v
            self.pub.publish(t)
            self.spin(0.1)
        self.pub.publish(Twist())
        self.spin(1.0)
        x1, y1 = self.pos()
        return ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5

    def switch(self, cli, target, timeout):
        t0 = time.time()
        f = cli.call_async(Trigger.Request())
        while not f.done() and time.time() - t0 < 15:
            self.spin(0.1)
        while time.time() - t0 < timeout:
            self.spin(0.2)
            if self.state in (target, 'error') and time.time() - t0 > 1.0:
                break
        return self.state, time.time() - t0


def has_node(node, name):
    return any(n == name for n, _ in node.get_node_names_and_namespaces())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cpu-window', type=float, default=10.0)
    ap.add_argument('--timeout', type=float, default=240.0)
    a = ap.parse_args()
    part = os.environ.get('GZ_PARTITION')
    if not part:
        raise SystemExit('задайте GZ_PARTITION как у симуляции (по ней ищутся процессы)')
    rclpy.init()
    n = T()
    if not n.work.wait_for_service(timeout_sec=60):
        raise SystemExit('нет /cart_mode/work — mode_manager не запущен')
    n.spin(3.0)
    rows = []

    def report(title):
        cpu, procs, ros = measure(part, a.cpu_window)
        mg = has_node(n, 'move_group')
        rows.append((title, cpu, procs, ros, mg))
        print(f'   нагрузка: {cpu:.0f} % ядра, процессов {procs} (ROS {ros}), move_group: {"есть" if mg else "нет"}',
              flush=True)

    print(f'1. режим {n.state}; замок колёс: {"открыт" if n.lock else "закрыт"}')
    d = n.push()
    print(f'   команда 0.1 м/с 2 с в езде: проехала {d * 100:.1f} см (ждём > 10)')
    report('езда')
    print('2. → работа')
    st, dt = n.switch(n.work, 'work', a.timeout)
    print(f'   итог: {st} за {dt:.0f} с; замок: {"открыт" if n.lock else "закрыт"}')
    d_work = n.push() if st == 'work' else float('nan')
    print(f'   та же команда в работе: проехала {d_work * 100:.1f} см (ждём ~0)')
    report('работа')
    print('3. → езда')
    st2, dt2 = n.switch(n.drive, 'drive', a.timeout)
    n.spin(3.0)
    print(f'   итог: {st2} за {dt2:.0f} с; замок: {"открыт" if n.lock else "закрыт"}')
    d_drive = n.push() if st2 == 'drive' else float('nan')
    print(f'   команда в езде: проехала {d_drive * 100:.1f} см (ждём > 10)')
    report('езда (снова)')
    print('\nрежим          | % ядра | процессов | ROS-процессов | move_group')
    for t, cpu, procs, ros, mg in rows:
        print(f'{t:14s} | {cpu:6.0f} | {procs:9d} | {ros:13d} | {"есть" if mg else "нет"}')
    print(f'переход в работу {dt:.0f} с, в езду {dt2:.0f} с; тормоз в работе: {d_work * 100:.1f} см')
    rclpy.shutdown()


if __name__ == '__main__':
    main()
