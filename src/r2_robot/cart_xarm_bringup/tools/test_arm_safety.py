#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_arm_safety — проверка ограничений «тележка с рукой»: стоп-зона collision_monitor и замок
езды arm_drive_lock (docs/REAL_ROBOT.md §3, пункты 2–3).

Нужна запущенная навигация с обоими флагами (Nav2 active, рука запаркована в позе для езды):
  ros2 launch cart_xarm_bringup cart_nav_gz.launch.py headless:=true use_rviz:=false \\
      arm:=true arm_safety:=true arm_lock:=true
  python3 test_arm_safety.py            # в том же ROS_DOMAIN_ID и GZ_PARTITION

Команды скорости тест подаёт прямо на вход collision_monitor (/cmd_vel_smoothed), минуя
планировщик: так видно именно работу зон и замка. Шаги:
  1. замок открыт (рука в позе для езды);
  2. стоп-зона: перед тележкой ставится коробка, тележка едет на неё — должна замедлиться,
     остановиться до касания и стоять, пока команда «вперёд» продолжается; коробка убирается;
  3. рука снимается с парковки и уводится из позы — замок закрыт, тележка не едет;
  4. рука возвращается в позу — замок открывается, тележка едет, рука паркуется сама.
Код возврата 0 — все шаги прошли. Тележка должна стоять по оси X мира (spawn_yaw 0).
"""
import argparse
import math
import subprocess
import sys
import time

import rclpy
from builtin_interfaces.msg import Duration
from control_msgs.action import FollowJointTrajectory
from geometry_msgs.msg import Twist
from nav2_msgs.msg import CollisionMonitorState
from nav_msgs.msg import Odometry
from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import Bool, String
from std_srvs.srv import SetBool
from trajectory_msgs.msg import JointTrajectoryPoint

BOX = 'safety_test_box'
FRONT = 0.84          # перед корпуса c2l-v3 от base_footprint, м
ACTIONS = {0: 'DO_NOTHING', 1: 'STOP', 2: 'SLOWDOWN', 3: 'APPROACH', 4: 'LIMIT'}


class Probe(Node):
    def __init__(self):
        super().__init__('test_arm_safety')
        self.x = self.y = self.yaw = None
        self.out = 0.0            # последняя линейная скорость на /cmd_vel (к колёсам)
        self.out_max = 0.0
        self.to_lock_max = 0.0    # максимум на входе замка
        self.cm = None            # (action_type, polygon_name)
        self.cm_log = []          # переходы: (x, action, polygon)
        self.lock = None
        self.reason = ''
        self.parked = None
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(Odometry, '/odom', self.on_odom, 20)
        self.create_subscription(Twist, '/cmd_vel', self.on_out, 20)
        self.create_subscription(Twist, '/cmd_vel_to_lock', self.on_to_lock, 20)
        self.create_subscription(CollisionMonitorState, '/collision_monitor_state', self.on_cm, 20)
        self.create_subscription(Bool, '/arm_drive_lock/state',
                                 lambda m: setattr(self, 'lock', m.data), latched)
        self.create_subscription(String, '/arm_drive_lock/reason',
                                 lambda m: setattr(self, 'reason', m.data), latched)
        self.create_subscription(Bool, '/arm_parking/state',
                                 lambda m: setattr(self, 'parked', m.data), latched)
        self.pub = self.create_publisher(Twist, '/cmd_vel_smoothed', 10)
        self.park_cli = self.create_client(SetBool, '/arm_parking/set')
        self.arm = ActionClient(self, FollowJointTrajectory,
                                '/xarm6_traj_controller/follow_joint_trajectory')

    def on_odom(self, m):
        q = m.pose.pose.orientation
        self.x, self.y = m.pose.pose.position.x, m.pose.pose.position.y
        self.yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))

    def on_out(self, m):
        self.out = m.linear.x
        self.out_max = max(self.out_max, abs(m.linear.x))

    def on_to_lock(self, m):
        self.to_lock_max = max(self.to_lock_max, abs(m.linear.x))

    def on_cm(self, m):
        state = (m.action_type, m.polygon_name)
        if state != self.cm:
            self.cm = state
            self.cm_log.append((self.x, ACTIONS.get(m.action_type, m.action_type), m.polygon_name))

    def spin(self, sec):
        end = time.time() + sec
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.05)

    def wait(self, cond, timeout):
        end = time.time() + timeout
        while time.time() < end:
            rclpy.spin_once(self, timeout_sec=0.05)
            if cond():
                return True
        return False

    def drive(self, vx, sec, until=None):
        """Команда vx на вход collision_monitor в течение sec (или пока until() не станет истиной)."""
        self.out_max = self.to_lock_max = 0.0
        end = time.time() + sec
        while time.time() < end:
            cmd = Twist()
            cmd.linear.x = float(vx)
            self.pub.publish(cmd)
            self.spin(0.05)
            if until and until():
                break

    def move_arm(self, positions, sec=4):
        if not self.arm.wait_for_server(timeout_sec=10.0):
            return False
        goal = FollowJointTrajectory.Goal()
        goal.trajectory.joint_names = [f'joint{i}' for i in range(1, 7)]
        goal.trajectory.points = [JointTrajectoryPoint(
            positions=[float(p) for p in positions], time_from_start=Duration(sec=sec))]
        fut = self.arm.send_goal_async(goal)
        rclpy.spin_until_future_complete(self, fut, timeout_sec=10.0)
        handle = fut.result()
        if handle is None or not handle.accepted:
            return False
        res = handle.get_result_async()
        rclpy.spin_until_future_complete(self, res, timeout_sec=60.0)
        return res.done() and res.result().result.error_code == 0

    def park(self, on):
        if not self.park_cli.wait_for_service(timeout_sec=5.0):
            return False
        fut = self.park_cli.call_async(SetBool.Request(data=on))
        rclpy.spin_until_future_complete(self, fut, timeout_sec=10.0)
        return fut.done() and fut.result().success


def gz(world, service, reqtype, req):
    r = subprocess.run(
        ['gz', 'service', '-s', f'/world/{world}/{service}', '--reqtype', reqtype,
         '--reptype', 'gz.msgs.Boolean', '--timeout', '5000', '--req', req],
        capture_output=True, text=True)
    return 'true' in r.stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    ap.add_argument('--world', default='cart_xarm_world_offline')
    ap.add_argument('--drive-pose', default='1.5708 0.06 -0.48 0 0.47 0',
                    help='поза руки для езды = arm_initial_positions навигации')
    ap.add_argument('--box-dist', type=float, default=1.65,
                    help='расстояние от base_footprint до ближней грани коробки, м')
    a = ap.parse_args()
    pose = [float(v) for v in a.drive_pose.split()]
    rclpy.init()
    n = Probe()
    results = []

    def step(name, ok, detail):
        results.append(ok)
        print(f"[{'OK' if ok else 'FAIL'}] {name}: {detail}", flush=True)

    if not n.wait(lambda: n.x is not None and n.lock is not None, 30.0):
        print('нет /odom или /arm_drive_lock/state — запущена ли навигация с arm_lock:=true?')
        return 2
    if abs(n.yaw) > 0.15:
        print(f'тележка повёрнута (yaw {n.yaw:.2f}), тест рассчитан на езду вдоль X')
        return 2

    # 1. замок открыт
    ok = n.wait(lambda: n.lock is True, 20.0)
    step('1. замок открыт на старте', ok, 'езда разрешена' if ok else f'закрыт: {n.reason}')

    # 2. стоп-зона
    x0, face = n.x, n.x + a.box_dist
    sdf = ("<sdf version='1.8'><model name='%s'><static>true</static><link name='l'>"
           "<collision name='c'><geometry><box><size>0.3 1.0 1.0</size></box></geometry></collision>"
           "<visual name='v'><geometry><box><size>0.3 1.0 1.0</size></box></geometry></visual>"
           "</link></model></sdf>" % BOX)
    made = gz(a.world, 'create', 'gz.msgs.EntityFactory',
              f'sdf: "{sdf}" pose: {{position: {{x: {face + 0.15}, y: {n.y}, z: 0.5}}}} name: "{BOX}"')
    n.spin(3.0)
    n.cm_log.clear()
    stopped_since = [None]

    def stopped():
        if n.cm and n.cm[0] == CollisionMonitorState.STOP and abs(n.out) < 1e-3:
            stopped_since[0] = stopped_since[0] or time.time()
            return time.time() - stopped_since[0] > 3.0
        stopped_since[0] = None
        return False

    n.drive(0.25, 25.0, until=stopped)
    out_fast = n.out_max
    x_stop = n.x
    n.drive(0.25, 3.0)                      # команда «вперёд» продолжается — тележка должна стоять
    gap = face - (n.x + FRONT)
    log = ', '.join(f'{act}({poly}) при x={x:.2f}' for x, act, poly in n.cm_log) or 'переходов нет'
    saw = {act for _, act, _ in n.cm_log}
    ok = made and 'STOP' in saw and gap > 0.02 and abs(n.x - x_stop) < 0.02 and n.out_max < 1e-3
    step('2. стоп-зона', ok,
         f'коробка {"поставлена" if made else "НЕ поставлена"}, грань x={face:.2f}; {log}; '
         f'макс. скорость к колёсам {out_fast:.2f} м/с; остановка x={n.x:.2f}, '
         f'до коробки {gap:.2f} м; за 3 с под командой сдвиг {abs(n.x - x_stop):.3f} м')
    gz(a.world, 'remove', 'gz.msgs.Entity', f'name: "{BOX}" type: MODEL')
    n.spin(3.0)

    # 3. рука не в позе -> замок закрыт, тележка стоит
    unparked = n.park(False)
    away = list(pose)
    away[0] -= 0.6
    moved = unparked and n.move_arm(away)
    closed = n.wait(lambda: n.lock is False, 10.0)
    reason = n.reason
    x1 = n.x
    n.drive(-0.15, 6.0)
    ok = moved and closed and n.out_max < 1e-3 and n.to_lock_max > 0.05 and abs(n.x - x1) < 0.02
    step('3. рука не в позе — езда запрещена', ok,
         f'парковка снята: {unparked}, рука уведена: {moved}, замок закрыт: {closed} ({reason}); '
         f'на входе замка {n.to_lock_max:.2f} м/с, к колёсам {n.out_max:.3f} м/с, '
         f'сдвиг {abs(n.x - x1):.3f} м')

    # 4. рука вернулась -> замок открыт, тележка едет, рука паркуется
    back = n.move_arm(pose)
    opened = n.wait(lambda: n.lock is True, 15.0)
    x2 = n.x
    parked_seen = [False]

    def watch_park():
        parked_seen[0] = parked_seen[0] or n.parked is True
        return False

    n.drive(-0.15, 5.0, until=watch_park)
    ok = back and opened and abs(n.x - x2) > 0.15 and parked_seen[0]
    step('4. рука в позе — езда разрешена', ok,
         f'рука возвращена: {back}, замок открыт: {opened}, к колёсам {n.out_max:.2f} м/с, '
         f'сдвиг {abs(n.x - x2):.2f} м, рука запаркована на ходу: {parked_seen[0]}')
    n.drive(0.0, 1.0)

    print('ИТОГ:', 'все шаги прошли' if all(results) else 'есть провалы')
    n.destroy_node()
    rclpy.try_shutdown()
    return 0 if all(results) else 1


if __name__ == '__main__':
    sys.exit(main())
