#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mode_manager — два режима тележки с рукой: «езда» и «работа рукой» (docs/CART_MODES.md).

  езда   — Nav2 работает, колёса слушают команды; рука сложена в позу для езды и стоит на тормозе
           (arm_parking); процессы работы рукой (launch/manipulation.launch.py: MoveIt, камера руки,
           вакуум, сцена) ОСТАНОВЛЕНЫ — так меньше нагрузка на процессор и DDS.
  работа — тележка стоит: тормоз колёс (/cart_brake -> arm_drive_lock держит нулевую скорость),
           Nav2 на паузе; процессы работы рукой запущены, рука снята с тормоза.

Команды
  ros2 service call /cart_mode/work  std_srvs/srv/Trigger       # перейти в «работу»
  ros2 service call /cart_mode/drive std_srvs/srv/Trigger       # вернуться в «езду»
  ros2 topic pub --once /cart_mode/command std_msgs/String "data: 'работа'"   # или 'езда'
  ros2 topic echo /cart_mode/state                              # drive | work | переход … | ошибка …
Ответ сервиса приходит сразу («начал»), ход и итог — в /cart_mode/state и /cart_mode/status.

Порядок «езда -> работа» (любой шаг не прошёл — останавливаемся, тормоз колёс остаётся включён):
  1. тормоз колёс включить, дождаться, что замок закрыт и тележка стоит (/odom);
  2. Nav2 на паузу (lifecycle_manager_navigation PAUSE);
  3. запустить manipulation.launch.py и дождаться move_group (/move_action);
  4. снять руку с тормоза (/arm_parking/set false).
Порядок «работа -> езда»:
  1. вакуум должен быть выключен (/vacuum_gripper/state) — иначе отказ;
  2. рука в позу для езды: MoveIt (/move_action), если его нет — прямо траекторией контроллера;
  3. рука на тормоз (/arm_parking/set true);
  4. остановить manipulation.launch.py (SIGINT всей группе процессов, затем жёстче);
  5. Nav2 снять с паузы (RESUME), тормоз колёс снять; замок откроется сам, когда рука в позе.

Узел без use_sim_time: время в нём — настенное.
"""
import math
import os
import signal
import subprocess
import threading
import time

import rclpy
from builtin_interfaces.msg import Duration
from control_msgs.action import FollowJointTrajectory
from moveit_msgs.action import MoveGroup
from moveit_msgs.msg import Constraints, JointConstraint, MotionPlanRequest, MoveItErrorCodes
from nav2_msgs.srv import ManageLifecycleNodes
from nav_msgs.msg import Odometry
from rclpy.action import ActionClient
from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import JointState
from std_msgs.msg import Bool, String
from std_srvs.srv import SetBool, Trigger
from trajectory_msgs.msg import JointTrajectoryPoint

JOINTS = ['joint1', 'joint2', 'joint3', 'joint4', 'joint5', 'joint6']


class ModeError(Exception):
    pass


class ModeManager(Node):
    def __init__(self):
        super().__init__('mode_manager')
        dp = self.declare_parameter
        dp('drive_pose', '1.5708 0.06 -0.48 0 0.47 0')      # поза руки для езды (как arm_initial_positions)
        dp('pose_tolerance', 0.05)                          # рад: рука «в позе»
        dp('manipulation_launch', 'cart_xarm_bringup manipulation.launch.py')
        dp('manipulation_args', 'use_moveit:=true camera_bridge:=false')
        dp('nav_manager', '/lifecycle_manager_navigation')
        dp('pause_nav', True)                               # ставить Nav2 на паузу в режиме работы
        dp('move_group_timeout', 240.0)                     # с: ждать move_group после запуска
        dp('stop_timeout', 20.0)                            # с: ждать остановки процессов руки
        dp('arm_speed', 0.4)                                # рад/с: прямое движение в позу (без MoveIt)
        dp('velocity_scaling', 0.3)                         # MoveIt
        dp('stopped_speed', 0.01)                           # м/с и рад/с: «тележка стоит»
        self.p = lambda n: self.get_parameter(n).value
        self.drive_pose = [float(v) for v in str(self.p('drive_pose')).split()]
        if len(self.drive_pose) != 6:
            raise ValueError(f'drive_pose: нужно 6 углов, получено "{self.p("drive_pose")}"')

        lat = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.pub_state = self.create_publisher(String, '/cart_mode/state', lat)
        self.pub_status = self.create_publisher(String, '/cart_mode/status', lat)
        self.pub_brake = self.create_publisher(Bool, '/cart_brake', lat)
        self.create_service(Trigger, '/cart_mode/work', lambda q, r: self.on_req('work', r))
        self.create_service(Trigger, '/cart_mode/drive', lambda q, r: self.on_req('drive', r))
        self.create_subscription(String, '/cart_mode/command', self.on_text, 10)
        self.joints, self.odom, self.lock_open, self.vacuum_on = {}, None, None, None
        self.create_subscription(JointState, '/joint_states', self.on_joints, 10)
        self.create_subscription(Odometry, '/odom', lambda m: setattr(self, 'odom', (time.monotonic(), m)), 10)
        self.create_subscription(Bool, '/arm_drive_lock/state', lambda m: setattr(self, 'lock_open', m.data), lat)
        self.create_subscription(Bool, '/vacuum_gripper/state', lambda m: setattr(self, 'vacuum_on', m.data), lat)
        self.park_cli = self.create_client(SetBool, '/arm_parking/set')
        self.nav_cli = self.create_client(ManageLifecycleNodes, self.p('nav_manager') + '/manage_nodes')
        self.traj = ActionClient(self, FollowJointTrajectory, '/xarm6_traj_controller/follow_joint_trajectory')

        self.proc = None            # процесс manipulation.launch.py
        self.worker = None
        self.mode = 'drive'
        self.pub_brake.publish(Bool(data=False))
        self.set_state('drive', 'езда: Nav2 работает, рука на тормозе, процессы руки остановлены')

    # ---------------- интерфейс ----------------
    def set_state(self, state, status):
        self.pub_state.publish(String(data=state))
        self.say(status)

    def say(self, text):
        self.get_logger().info(text)
        self.pub_status.publish(String(data=text))

    def on_joints(self, m):
        for n, v in zip(m.name, m.position):
            if n in JOINTS:
                self.joints[n] = v

    def on_text(self, m):
        t = m.data.strip().lower()
        if t in ('работа', 'работай', 'рука', 'work', 'arm'):
            self.start('work')
        elif t in ('езда', 'поехали', 'ехать', 'drive'):
            self.start('drive')

    def on_req(self, target, res):
        res.success, res.message = self.start(target)
        return res

    def start(self, target):
        if self.worker and self.worker.is_alive():
            return False, 'переключение уже идёт, ход — /cart_mode/status'
        if target == self.mode:
            return True, f'уже в режиме {target}'
        self.worker = threading.Thread(target=self.to_work if target == 'work' else self.to_drive, daemon=True)
        self.worker.start()
        return True, f'начал переход в {target}, ход — /cart_mode/status'

    # ---------------- помощники ----------------
    def wait(self, fut, timeout, what):
        end = time.monotonic() + timeout
        while not fut.done():
            if time.monotonic() > end:
                raise ModeError(f'{what}: нет ответа за {timeout:.0f} с')
            time.sleep(0.05)
        return fut.result()

    def wait_until(self, cond, timeout, what):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(0.1)
        raise ModeError(what)

    def call_park(self, park):
        if not self.park_cli.wait_for_service(timeout_sec=5.0):
            raise ModeError('нет сервиса /arm_parking/set (симуляция без руки?)')
        r = self.wait(self.park_cli.call_async(SetBool.Request(data=park)), 10.0, '/arm_parking/set')
        if not r.success:
            raise ModeError(f'/arm_parking/set {park}: {r.message}')

    def nav(self, command, name):
        if not self.p('pause_nav'):
            return
        if not self.nav_cli.wait_for_service(timeout_sec=5.0):
            self.say(f'⚠ нет {self.p("nav_manager")} — Nav2 не {name} (запущен ли Nav2?)')
            return
        r = self.wait(self.nav_cli.call_async(ManageLifecycleNodes.Request(command=command)), 60.0,
                      f'Nav2 {name}')
        if not r.success:
            # повторная пауза/снятие (Nav2 уже в нужном состоянии) тоже даёт false — не роняем переход
            self.say(f'⚠ Nav2 не {name} (возможно, уже был в этом состоянии)')

    def move_group_in_graph(self):
        """move_group виден в графе ROS: есть сервис send_goal действия /move_action.
        (ActionClient, созданный ДО появления move_group, в проверке 2026-11-16 так и не увидел сервер
        за 120 с, хотя новый процесс видел его через 25 с — поэтому смотрим граф и создаём клиент заново.)"""
        return any(n == '/move_action/_action/send_goal' for n, _ in self.get_service_names_and_types())

    def new_move_client(self, timeout):
        c = ActionClient(self, MoveGroup, '/move_action')
        if c.wait_for_server(timeout_sec=timeout):
            return c
        c.destroy()
        return None

    def arm_dev(self):
        if len(self.joints) < 6:
            return None
        return max(abs(self.joints[j] - p) for j, p in zip(JOINTS, self.drive_pose))

    def stopped(self):
        if self.odom is None or time.monotonic() - self.odom[0] > 1.0:
            return False
        t = self.odom[1].twist.twist
        return abs(t.linear.x) < self.p('stopped_speed') and abs(t.angular.z) < self.p('stopped_speed')

    # ---------------- процессы руки ----------------
    def start_manip(self):
        if self.proc and self.proc.poll() is None:
            return
        cmd = ['ros2', 'launch'] + str(self.p('manipulation_launch')).split() + str(self.p('manipulation_args')).split()
        log = open(os.path.expanduser('~/.ros/log/mode_manager_manipulation.log'), 'a')
        log.write(f'\n===== {time.ctime()} {" ".join(cmd)}\n')
        log.flush()
        # своя группа процессов: остановить можно целиком, не задев симуляцию
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.say(f'запустил процессы руки (pid {self.proc.pid}): {" ".join(cmd[2:])}')

    def stop_manip(self):
        if not self.proc or self.proc.poll() is not None:
            self.proc = None
            return
        pg = os.getpgid(self.proc.pid)
        for sig, wait in ((signal.SIGINT, self.p('stop_timeout')), (signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(pg, sig)
            except ProcessLookupError:
                break
            try:
                self.proc.wait(timeout=wait)
                break
            except subprocess.TimeoutExpired:
                self.say(f'процессы руки не остановились по {sig.name}, жёстче')
        # дочерние узлы могли пережить ros2 launch — добиваем группу
        try:
            os.killpg(pg, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc = None

    # ---------------- движение руки в позу для езды ----------------
    def arm_to_drive_pose(self):
        dev = self.arm_dev()
        if dev is None:
            raise ModeError('нет /joint_states руки')
        if dev <= self.p('pose_tolerance'):
            return
        self.say(f'рука в позу для езды (отклонение {dev:.2f} рад)')
        move = self.new_move_client(10.0) if self.move_group_in_graph() else None
        if move is not None:
            req = MotionPlanRequest()
            req.group_name = 'xarm6'
            req.num_planning_attempts, req.allowed_planning_time = 3, 5.0
            req.max_velocity_scaling_factor = req.max_acceleration_scaling_factor = float(self.p('velocity_scaling'))
            c = Constraints()
            for n, v in zip(JOINTS, self.drive_pose):
                c.joint_constraints.append(JointConstraint(joint_name=n, position=v, tolerance_above=0.005,
                                                           tolerance_below=0.005, weight=1.0))
            req.goal_constraints = [c]
            gh = self.wait(move.send_goal_async(MoveGroup.Goal(request=req)), 10.0, 'MoveIt')
            ok = False
            if gh.accepted:
                r = self.wait(gh.get_result_async(), 90.0, 'MoveIt: движение')
                ok = r.result.error_code.val == MoveItErrorCodes.SUCCESS
            move.destroy()
            if ok:
                return
            self.say('MoveIt не довёл руку, еду траекторией контроллера')
        if not self.traj.wait_for_server(timeout_sec=5.0):
            raise ModeError('нет ни MoveIt, ни xarm6_traj_controller — руку в позу не поставить')
        t = max(2.0, self.arm_dev() / self.p('arm_speed'))
        g = FollowJointTrajectory.Goal()
        g.trajectory.joint_names = JOINTS
        pt = JointTrajectoryPoint(positions=self.drive_pose, velocities=[0.0] * 6)
        pt.time_from_start = Duration(sec=int(t), nanosec=int((t % 1) * 1e9))
        g.trajectory.points = [pt]
        gh = self.wait(self.traj.send_goal_async(g), 10.0, 'контроллер руки')
        if not gh.accepted:
            raise ModeError('контроллер руки отклонил траекторию')
        self.wait(gh.get_result_async(), t + 15.0, 'контроллер руки: движение')

    # ---------------- переходы ----------------
    def to_work(self):
        try:
            self.set_state('switching:work', '→ работа: 1/4 тормоз колёс')
            self.pub_brake.publish(Bool(data=True))
            self.wait_until(lambda: self.lock_open is False, 5.0,
                            'замок колёс не закрылся (запущен ли arm_drive_lock? нужен arm_lock)')
            self.wait_until(self.stopped, 15.0, 'тележка не остановилась за 15 с (/odom)')
            self.say('→ работа: 2/4 Nav2 на паузу')
            self.nav(ManageLifecycleNodes.Request.PAUSE, 'поставлен на паузу')
            self.say('→ работа: 3/4 запускаю процессы руки, жду move_group')
            t0 = time.monotonic()
            self.start_manip()
            end = t0 + self.p('move_group_timeout')
            while not self.move_group_in_graph():
                time.sleep(1.0)
                if self.proc.poll() is not None:
                    raise ModeError('процессы руки завершились при старте (лог ~/.ros/log/mode_manager_manipulation.log)')
                if time.monotonic() > end:
                    raise ModeError(f'move_group не поднялся за {self.p("move_group_timeout"):.0f} с')
            # граф показал сервер; проверяем, что к нему действительно можно подключиться. Сразу после
            # запуска move_group обнаружение по DDS бывает медленным: 2026-11-18 клиенты не видели
            # /move_action 1–2 мин (сервисы move_group при этом отвечали) — пробуем до таймаута.
            while True:
                c = self.new_move_client(15.0)
                if c is not None:
                    c.destroy()
                    break
                if time.monotonic() > end:
                    raise ModeError(f'move_group виден в графе, но /move_action не отвечает '
                                    f'{self.p("move_group_timeout"):.0f} с')
                self.say(f'жду подключения к /move_action ({time.monotonic() - t0:.0f} с)')
            self.say(f'move_group готов через {time.monotonic() - t0:.0f} с')
            self.say('→ работа: 4/4 снимаю руку с тормоза')
            self.call_park(False)
            self.mode = 'work'
            self.set_state('work', f'работа: тележка на тормозе, рука свободна (переход {time.monotonic() - t0:.0f} с)')
        except Exception as e:      # noqa: BLE001
            # тормоз колёс оставляем включённым: безопаснее стоять
            self.set_state('error', f'ошибка перехода в работу: {e}. Колёса на тормозе; '
                                    f'вернуть езду — /cart_mode/drive')
            self.mode = 'error'

    def to_drive(self):
        try:
            t0 = time.monotonic()
            self.set_state('switching:drive', '→ езда: 1/5 проверка вакуума')
            if self.vacuum_on:
                raise ModeError('вакуум включён — сначала положите предмет: /vacuum_gripper/set false')
            self.say('→ езда: 2/5 рука в позу для езды')
            self.arm_to_drive_pose()
            dev = self.arm_dev()
            if dev is None or dev > self.p('pose_tolerance') * 2:
                raise ModeError(f'рука не дошла до позы для езды (отклонение {dev})')
            self.say('→ езда: 3/5 рука на тормоз')
            self.call_park(True)
            self.say('→ езда: 4/5 останавливаю процессы руки')
            self.stop_manip()
            self.say('→ езда: 5/5 Nav2 снимаю с паузы, тормоз колёс снимаю')
            self.nav(ManageLifecycleNodes.Request.RESUME, 'снят с паузы')
            self.pub_brake.publish(Bool(data=False))
            try:
                self.wait_until(lambda: self.lock_open is True, 10.0, '')
            except ModeError:
                self.say('⚠ замок колёс не открылся за 10 с: см. /arm_drive_lock/reason')
            self.mode = 'drive'
            self.set_state('drive', f'езда: Nav2 работает, рука на тормозе (переход {time.monotonic() - t0:.0f} с)')
        except Exception as e:      # noqa: BLE001
            self.set_state('error', f'ошибка перехода в езду: {e}. Колёса на тормозе')
            self.mode = 'error'

    def shutdown(self):
        self.stop_manip()


def main():
    rclpy.init()
    node = ModeManager()
    ex = SingleThreadedExecutor()
    ex.add_node(node)
    try:
        ex.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.shutdown()


if __name__ == '__main__':
    main()
