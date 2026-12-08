#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
arm_drive_lock — «замок» езды: тележка едет, только когда рука в позе для езды.

Стоит последним в цепочке скорости, перед колёсами:
  ... -> collision_monitor -> /cmd_vel_to_lock -> [arm_drive_lock] -> /cmd_vel -> колёса
Пока замок закрыт, вместо каждой входящей команды уходит нулевая.

Зачем: arm_parking замораживает руку на время езды, но в той позе, в какой она
была. Если рука вытянута над столом, тележка всё равно поехала бы — с вылетом
руки за габарит и высоким центром масс (docs/REAL_ROBOT.md §3, пункт 3).

Замок открыт, когда одновременно:
  * свежие /joint_states руки (не старше joint_states_timeout);
  * каждый сустав не дальше tolerance от drive_pose;
  * так продолжается не меньше settle_time (рука не «пролетает» позу мимоходом).
Закрывается сразу, если сустав ушёл дальше tolerance * close_factor (гистерезис,
чтобы вибрация на ходу не дёргала тележку) или /joint_states пропали.

Вторую половину правила — рука не движется, пока тележка едет — выполняет
arm_parking (auto_park_on_drive): он слушает /cmd_vel ПОСЛЕ замка.

Время — по приходу сообщений (монотонные часы процесса), use_sim_time узлу не
нужен: rclpy с временем симуляции стоит ~9% ядра на /clock.

Интерфейс
  вход   cmd_vel_in   (по умолчанию /cmd_vel_to_lock)
  выход  cmd_vel_out  (по умолчанию /cmd_vel)
         тип geometry_msgs/Twist; stamped:=true — TwistStamped (так на тележке c1)
  топик  /arm_drive_lock/state  (std_msgs/Bool, transient_local) — true: езда разрешена
  топик  /arm_drive_lock/reason (std_msgs/String, transient_local) — почему закрыт
  вход   /cart_brake (std_msgs/Bool, transient_local) — тормоз колёс: true — замок закрыт ВСЕГДА,
         даже если рука в позе для езды (режим «работа рукой», mode_manager.py). Нет сообщений —
         тормоз выключен, поведение как раньше.
  sim_brake:=true (только симуляция) — тормоз ещё и «приваривает» тележку к миру: gz DetachableJoint
         base_footprint ↔ brake_anchor (xacro sim_brake). Выход /cart_brake_sim/attach|detach (std_msgs/Empty
         через мост), подтверждение /cart_brake_sim/state (String). Команда повторяется раз в 1 с, пока
         состояние не совпадёт с тормозом. Без этого заторможенная тележка скользила в gz, пока работает
         рука (7 см за 3 мин, docs/CART_DRIFT_REPORT.md). На реальной тележке тормоз — удержание колёс
         моторами при нулевой скорости (замок закрыт и шлёт 0), параметр не нужен.

Параметры
  drive_pose 'j1 j2 j3 j4 j5 j6' (рад, обязателен)   joints [joint1..joint6]
  tolerance 0.1 (рад)   close_factor 1.5   settle_time 0.5 (с)
  joint_states_timeout 1.0 (с)   stamped false
"""
import time

import rclpy
from geometry_msgs.msg import Twist, TwistStamped
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, Empty, String


class ArmDriveLock(Node):
    def __init__(self):
        super().__init__('arm_drive_lock')
        self.declare_parameter('cmd_vel_in', '/cmd_vel_to_lock')
        self.declare_parameter('cmd_vel_out', '/cmd_vel')
        self.declare_parameter('stamped', False)
        self.declare_parameter('drive_pose', '')
        self.declare_parameter('joints', ['joint1', 'joint2', 'joint3', 'joint4', 'joint5', 'joint6'])
        self.declare_parameter('tolerance', 0.1)
        self.declare_parameter('close_factor', 1.5)
        self.declare_parameter('settle_time', 0.5)
        self.declare_parameter('joint_states_timeout', 1.0)

        self.joints = list(self.get_parameter('joints').value)
        self.drive_pose = [float(v) for v in str(self.get_parameter('drive_pose').value).split()]
        if len(self.drive_pose) != len(self.joints):
            # без позы замок не открыть: лучше не стартовать, чем молча держать тележку
            raise ValueError(
                f'drive_pose: нужно {len(self.joints)} углов через пробел, '
                f'получено "{self.get_parameter("drive_pose").value}"')
        self.tolerance = float(self.get_parameter('tolerance').value)
        self.close_tolerance = self.tolerance * float(self.get_parameter('close_factor').value)
        self.settle_time = float(self.get_parameter('settle_time').value)
        self.js_timeout = float(self.get_parameter('joint_states_timeout').value)
        self.stamped = bool(self.get_parameter('stamped').value)

        self.joint_pos = {}
        self.joints_stamp = None     # когда пришли последние /joint_states руки
        self.in_pose_since = None    # с какого момента рука в позе (в пределах tolerance)
        self.open = False
        self.reason = ''
        self.last_warn = 0.0

        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.pub_state = self.create_publisher(Bool, '/arm_drive_lock/state', latched)
        self.pub_reason = self.create_publisher(String, '/arm_drive_lock/reason', latched)
        msg_type = TwistStamped if self.stamped else Twist
        self.pub_cmd = self.create_publisher(msg_type, self.get_parameter('cmd_vel_out').value, 10)
        self.create_subscription(msg_type, self.get_parameter('cmd_vel_in').value, self.on_cmd, 10)
        self.create_subscription(JointState, '/joint_states', self.on_joints, 10)
        self.brake = False
        self.create_subscription(Bool, '/cart_brake', self.on_brake, latched)
        self.declare_parameter('sim_brake', False)
        self.sim_brake = bool(self.get_parameter('sim_brake').value)
        if self.sim_brake:
            self.weld_state = None       # подтверждение плагина: True — приварена, None — не знаем
            self.pub_attach = self.create_publisher(Empty, '/cart_brake_sim/attach', 10)
            self.pub_detach = self.create_publisher(Empty, '/cart_brake_sim/detach', 10)
            self.create_subscription(String, '/cart_brake_sim/state', self.on_weld_state, 10)
            self.create_timer(1.0, self.sync_weld)
        self.create_timer(0.1, self.update)
        self.set_state(False, 'нет /joint_states руки')
        self.get_logger().info(
            f'arm_drive_lock: {self.get_parameter("cmd_vel_in").value} -> '
            f'{self.get_parameter("cmd_vel_out").value}, поза для езды {self.drive_pose}, '
            f'допуск {self.tolerance} рад')

    def on_joints(self, msg: JointState):
        seen = False
        for name, pos in zip(msg.name, msg.position):
            if name in self.joints:
                self.joint_pos[name] = pos
                seen = True
        if seen:
            self.joints_stamp = time.monotonic()

    def worst_joint(self):
        """Сустав с наибольшим отклонением от позы для езды: (имя, отклонение)."""
        return max(((j, abs(self.joint_pos[j] - p)) for j, p in zip(self.joints, self.drive_pose)),
                   key=lambda jd: jd[1])

    def on_brake(self, msg: Bool):
        if msg.data != self.brake:
            self.get_logger().info('тормоз колёс ' + ('включён' if msg.data else 'снят'))
        self.brake = bool(msg.data)
        self.update()
        if self.sim_brake:
            self.sync_weld()

    def on_weld_state(self, msg: String):
        t = msg.data.lower()
        state = 'attached' in t and 'detached' not in t
        if state != self.weld_state:
            self.get_logger().info('тормоз в симуляции: тележка ' + ('приварена к миру' if state else 'свободна'))
        self.weld_state = state

    def sync_weld(self):
        """Симуляция: держать «сварку» тележки с миром в соответствии с тормозом."""
        if self.weld_state == self.brake:
            return
        (self.pub_attach if self.brake else self.pub_detach).publish(Empty())

    def update(self):
        now = time.monotonic()
        if self.brake:
            self.in_pose_since = None
            self.set_state(False, 'тормоз колёс включён (режим «работа рукой»)')
            return
        if (self.joints_stamp is None or len(self.joint_pos) < len(self.joints)
                or now - self.joints_stamp > self.js_timeout):
            self.in_pose_since = None
            self.set_state(False, 'нет /joint_states руки')
            return
        joint, dev = self.worst_joint()
        if dev > (self.close_tolerance if self.open else self.tolerance):
            self.in_pose_since = None
            self.set_state(False, f'рука не в позе для езды: {joint} отклонён на {dev:.2f} рад')
            return
        if self.open:
            return
        if dev > self.tolerance:     # в зоне гистерезиса, но замок ещё закрыт
            self.in_pose_since = None
            return
        if self.in_pose_since is None:
            self.in_pose_since = now
        if now - self.in_pose_since >= self.settle_time:
            self.set_state(True, '')

    def set_state(self, is_open: bool, reason: str):
        if is_open == self.open and reason == self.reason:
            return
        changed = is_open != self.open
        self.open, self.reason = is_open, reason
        self.pub_state.publish(Bool(data=is_open))
        self.pub_reason.publish(String(data=reason))
        if changed:
            self.get_logger().info('езда разрешена' if is_open else f'езда запрещена: {reason}')

    def on_cmd(self, msg):
        if self.open:
            self.pub_cmd.publish(msg)
            return
        twist = msg.twist if self.stamped else msg
        moving = any(abs(v) > 1e-4 for v in (twist.linear.x, twist.linear.y, twist.angular.z))
        zero = TwistStamped(header=msg.header) if self.stamped else Twist()
        self.pub_cmd.publish(zero)
        if moving and time.monotonic() - self.last_warn > 2.0:
            self.last_warn = time.monotonic()
            self.get_logger().warn(f'команда езды заблокирована: {self.reason}')


def main():
    rclpy.init()
    node = ArmDriveLock()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
