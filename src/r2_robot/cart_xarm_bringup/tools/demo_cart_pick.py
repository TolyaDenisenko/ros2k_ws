#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
demo_cart_pick — весь сценарий cart_pick_gz по шагам со снимками (docs/CART_PICK_DEMO.md):

  1. парковка у стола A по метке id 0 (боком, правым бортом, доводка по ToF);
  2. режим «работа рукой»: MoveIt и восприятие; все предметы стола A — на плиту тележки;
  3. режим «езда»: рука в позу для езды; Nav2 — к столу B (точка с видом на метку id 1);
  4. парковка у стола B по метке id 1;
  5. «работа рукой»: предметы с плиты — на поля стола B (цилиндры / коробки);
  6. «езда».

  ros2 launch cart_xarm_bringup cart_pick_gz.launch.py          # окно 1, дождаться «mode_manager … езда»
  python3 demo_cart_pick.py --out ~/cart_pick_demo              # окно 2

Снимки: --out/<NN>_<шаг>_<камера>.png — камеры сцены (сверху, у стола A, у стола B), передняя камера
тележки (перевёрнута обратно), камера руки. Итог по шагам — --out/report.json.
Узел без use_sim_time (время — настенное).
"""
import argparse
import json
import math
import os
import time

import cv2
import numpy as np
import rclpy
from nav2_msgs.action import NavigateToPose
from rcl_interfaces.msg import Parameter, ParameterType, ParameterValue
from moveit_msgs.msg import AttachedCollisionObject, CollisionObject, PlanningScene, PlanningSceneComponents
from moveit_msgs.srv import ApplyPlanningScene, GetPlanningScene
from rcl_interfaces.srv import SetParameters
from geometry_msgs.msg import Pose
from moveit_msgs.action import MoveGroup
from moveit_msgs.msg import Constraints, MoveItErrorCodes, OrientationConstraint, PositionConstraint
from rclpy.action import ActionClient
from shape_msgs.msg import SolidPrimitive
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import Image
from std_msgs.msg import String
from std_srvs.srv import Trigger
from xarm_grasping_msgs.action import DetectObjects, PickPlace
from xarm_grasping_msgs.msg import DetectedObject

CAMS = {   # имя в файле -> (топик, поворот: False | True (180°) | 'cw' (90° по часовой))
    'overhead': ('/cart_pick/overhead/image', 'cw'),     # x мира — вправо, y — вверх
    'table_a': ('/cart_pick/table_a/image', False),
    'table_b': ('/cart_pick/table_b/image', False),
    'front': ('/front_camera/color/image_raw', True),
    'gripper': ('/gripper_camera/color/image_raw', False),
}
VIEW_B = (2.4, 2.45, math.pi)      # точка перед столом B: нос на запад, метка id 1 в ~1.4 м
OBSERVE_A = [0.12, -0.22, 0.42]    # над столом A (link_base); видна и ближняя половина плиты (y до ~0.2)
OBSERVE_PLATE = [0.30, 0.08, 0.42]  # над плитой тележки


class Demo(Node):
    def __init__(self, out):
        super().__init__('demo_cart_pick')
        self.out = out
        os.makedirs(out, exist_ok=True)
        self.n = 0
        self.report = []
        self.img = {}
        for k, (tp, _) in CAMS.items():
            self.create_subscription(Image, tp, lambda m, k=k: self.img.__setitem__(k, (time.monotonic(), m)), 1)
        lat = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.park_status = self.mode_state = self.mode_status = ''
        self.create_subscription(String, '/park/status', lambda m: self.on_status('park', m), lat)
        self.create_subscription(String, '/cart_mode/state', lambda m: setattr(self, 'mode_state', m.data), lat)
        self.create_subscription(String, '/cart_mode/status', lambda m: self.on_status('mode', m), lat)
        self.nav = ActionClient(self, NavigateToPose, 'navigate_to_pose')
        self.detect_cli = ActionClient(self, DetectObjects, '/detect_objects')
        self.pick_cli = ActionClient(self, PickPlace, '/pick_place')
        self.move_cli = ActionClient(self, MoveGroup, '/move_action')

    # ---------- общее ----------
    def on_status(self, who, m):
        if who == 'park':
            self.park_status = m.data
        else:
            self.mode_status = m.data
        print(f'   [{who}] {m.data}', flush=True)

    def spin(self, s):
        end = time.monotonic() + s
        while time.monotonic() < end:
            rclpy.spin_once(self, timeout_sec=0.05)

    def until(self, cond, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if cond():
                return True
            rclpy.spin_once(self, timeout_sec=0.1)
        return False

    def wait_future(self, f, timeout):
        self.until(f.done, timeout)
        return f.result() if f.done() else None

    def step(self, name, ok, detail=''):
        self.report.append({'step': name, 'ok': bool(ok), 'detail': detail, 't': time.strftime('%H:%M:%S')})
        print(f'== {name}: {"OK" if ok else "ОШИБКА"} {detail}', flush=True)
        json.dump(self.report, open(os.path.join(self.out, 'report.json'), 'w'), ensure_ascii=False, indent=1)
        return ok

    def snap(self, tag, cams=('overhead', 'table_a', 'table_b', 'front')):
        """Снимки с выбранных камер: ждём кадр новее 1.2 с (камеры сцены — 1 кадр/с)."""
        self.n += 1
        t0 = time.monotonic()
        saved = []
        for k in cams:
            ok = self.until(lambda k=k: k in self.img and self.img[k][0] > t0 + 0.05, 4.0)
            if not ok:
                continue
            m = self.img[k][1]
            ch = 3 if m.encoding in ('rgb8', 'bgr8') else 1
            a = np.frombuffer(m.data, np.uint8).reshape(m.height, m.step // ch, ch)[:, :m.width]
            a = cv2.cvtColor(a, cv2.COLOR_RGB2BGR) if m.encoding == 'rgb8' else a.copy()
            if CAMS[k][1] == 'cw':
                a = cv2.rotate(a, cv2.ROTATE_90_CLOCKWISE)
            elif CAMS[k][1]:
                a = cv2.rotate(a, cv2.ROTATE_180)
            f = f'{self.n:02d}_{tag}_{k}.png'
            cv2.imwrite(os.path.join(self.out, f), a)
            saved.append(f)
        print(f'   снимки: {", ".join(saved) or "нет кадров"}', flush=True)

    def set_params(self, node, **kw):
        """Повторяет до 90 с: узлы захвата только что запущены, а в графе ещё виден прежний (завершённый)."""
        end = time.monotonic() + 90
        while True:
            try:
                return self._set_params(node, **kw)
            except RuntimeError:
                if time.monotonic() > end:
                    raise
                self.spin(3.0)

    def _set_params(self, node, **kw):
        cli = self.create_client(SetParameters, f'/{node}/set_parameters')
        if not self.until(cli.service_is_ready, 20):
            raise RuntimeError(f'нет /{node}/set_parameters')
        req = SetParameters.Request()
        for k, v in kw.items():
            pv = ParameterValue()
            if isinstance(v, bool):
                pv.type, pv.bool_value = ParameterType.PARAMETER_BOOL, v
            elif isinstance(v, int):
                pv.type, pv.integer_value = ParameterType.PARAMETER_INTEGER, v
            elif isinstance(v, float):
                pv.type, pv.double_value = ParameterType.PARAMETER_DOUBLE, v
            else:
                pv.type, pv.double_array_value = ParameterType.PARAMETER_DOUBLE_ARRAY, [float(x) for x in v]
            req.parameters.append(Parameter(name=k, value=pv))
        r = self.wait_future(cli.call_async(req), 20)
        self.destroy_client(cli)
        if r is None or not all(x.successful for x in r.results):
            raise RuntimeError(f'{node}: параметры {kw} не приняты')

    def trigger(self, srv, timeout=120):
        cli = self.create_client(Trigger, srv)
        # своё ожидание с прокруткой узла: wait_for_service в этом процессе под нагрузкой не видел
        # сервис 2 мин, хотя новый процесс находил его за 15 с (2026-11-18)
        if not self.until(cli.service_is_ready, timeout):
            raise RuntimeError(f'нет сервиса {srv}')
        r = self.wait_future(cli.call_async(Trigger.Request()), timeout)
        self.destroy_client(cli)
        return r

    # ---------- шаги ----------
    def park(self, marker_id, title):
        self.set_params('table_parking', marker_id=marker_id)
        self.park_status = ''
        t0 = time.monotonic()
        self.trigger('/park')
        ok = self.until(lambda: self.park_status.startswith(('6/6', 'ошибка', 'отменено')), 420)
        dt = time.monotonic() - t0
        return self.step(title, ok and self.park_status.startswith('6/6'), f'{self.park_status} ({dt:.0f} с)')

    def mode(self, target):
        t0 = time.monotonic()
        self.trigger(f'/cart_mode/{target}')
        ok = self.until(lambda: self.mode_state in (target, 'error') and time.monotonic() - t0 > 1.0, 300)
        return self.step(f'режим {target}', ok and self.mode_state == target,
                         f'{self.mode_status} ({time.monotonic() - t0:.0f} с)')

    def goto(self, x, y, yaw, title):
        if not self.nav.wait_for_server(timeout_sec=30):
            return self.step(title, False, 'нет Nav2')
        g = NavigateToPose.Goal()
        g.pose.header.frame_id = 'map'
        g.pose.pose.position.x, g.pose.pose.position.y = float(x), float(y)
        g.pose.pose.orientation.z, g.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        t0 = time.monotonic()
        h = self.wait_future(self.nav.send_goal_async(g), 30)
        if h is None or not h.accepted:
            return self.step(title, False, 'Nav2 отклонил цель')
        r = self.wait_future(h.get_result_async(), 300)
        ok = r is not None and r.status == 4
        return self.step(title, ok, f'{time.monotonic() - t0:.0f} с')

    def go_observe(self, xyz, tries=3):
        """Рука в позу наблюдения, до tries попыток: MoveIt не знает корпуса тележки, и случайный путь
        из позы для езды иногда задевает его (код -4) — новое планирование обычно проходит."""
        for k in range(tries):
            try:
                return self._go_observe(xyz)
            except RuntimeError as e:
                print(f'   поза наблюдения, попытка {k + 1}: {e}', flush=True)
                if k == tries - 1:
                    raise
                self.spin(2.0)

    def _go_observe(self, xyz):
        """Рука в позу наблюдения: присоска вниз (как pick_place_server.go_observe), MoveIt."""
        if not self.move_cli.wait_for_server(timeout_sec=180):
            raise RuntimeError('нет /move_action')
        g = MoveGroup.Goal()
        r = g.request
        r.group_name = 'xarm6'
        pc = PositionConstraint()
        pc.header.frame_id = 'link_base'
        pc.link_name = 'link_tcp'
        pc.constraint_region.primitives = [SolidPrimitive(type=SolidPrimitive.SPHERE, dimensions=[0.002])]
        c = Pose()
        c.position.x, c.position.y, c.position.z = (float(v) for v in xyz)
        c.orientation.w = 1.0
        pc.constraint_region.primitive_poses = [c]
        pc.weight = 1.0
        oc = OrientationConstraint()
        oc.header.frame_id = 'link_base'
        oc.link_name = 'link_tcp'
        # присоска вниз: Rx(pi), как grasp_quat(0). w обнулить явно: у Quaternion по умолчанию w=1, и
        # (1, 0, 0, 1) — это поворот на 90°, камера смотрела вбок (ошибка 2026-11-18)
        oc.orientation.x, oc.orientation.y, oc.orientation.z, oc.orientation.w = 1.0, 0.0, 0.0, 0.0
        oc.absolute_x_axis_tolerance = oc.absolute_y_axis_tolerance = oc.absolute_z_axis_tolerance = 0.05
        oc.weight = 1.0
        r.goal_constraints = [Constraints(position_constraints=[pc], orientation_constraints=[oc])]
        r.num_planning_attempts, r.allowed_planning_time = 5, 5.0
        r.max_velocity_scaling_factor = r.max_acceleration_scaling_factor = 0.3
        r.start_state.is_diff = True
        g.planning_options.planning_scene_diff.is_diff = True
        g.planning_options.planning_scene_diff.robot_state.is_diff = True
        h = self.wait_future(self.move_cli.send_goal_async(g), 30)
        res = self.wait_future(h.get_result_async(), 120) if h and h.accepted else None
        ok = res is not None and res.result.error_code.val == MoveItErrorCodes.SUCCESS
        if not ok:
            raise RuntimeError(f'поза наблюдения {xyz}: MoveIt код {res.result.error_code.val if res else "нет ответа"}')

    def detect(self):
        if not self.detect_cli.wait_for_server(timeout_sec=180):
            raise RuntimeError('нет /detect_objects')
        h = self.wait_future(self.detect_cli.send_goal_async(DetectObjects.Goal(update_scene=True)), 30)
        r = self.wait_future(h.get_result_async(), 60)
        if r is None or not r.result.success:
            raise RuntimeError(f'распознавание: {r.result.message if r else "нет ответа"}')
        return list(r.result.objects.objects)

    def pick_place(self, oid, zone):
        if not self.pick_cli.wait_for_server(timeout_sec=180):
            raise RuntimeError('нет /pick_place')
        t0 = time.monotonic()
        h = self.wait_future(self.pick_cli.send_goal_async(
            PickPlace.Goal(object_id=oid, zone=zone),
            feedback_callback=lambda f: print(f'      {f.feedback.stage}: {f.feedback.detail}', flush=True)), 30)
        if h is None or not h.accepted:
            return False, 'цель не принята', 0
        r = self.wait_future(h.get_result_async(), 300)
        if r is None:
            return False, 'нет ответа за 300 с', time.monotonic() - t0
        return r.result.success, r.result.message, time.monotonic() - t0

    def clear_scene(self):
        """Убрать из сцены MoveIt предметы прошлых распознаваний (move_group живёт всё время, а
        распознавание наполняет сцену заново). Стол оставляем."""
        g = self.create_client(GetPlanningScene, '/get_planning_scene')
        a = self.create_client(ApplyPlanningScene, '/apply_planning_scene')
        if not (g.wait_for_service(timeout_sec=30) and a.wait_for_service(timeout_sec=30)):
            raise RuntimeError('нет сервисов сцены MoveIt')
        req = GetPlanningScene.Request()
        req.components.components = (PlanningSceneComponents.WORLD_OBJECT_NAMES
                                      | PlanningSceneComponents.ROBOT_STATE_ATTACHED_OBJECTS)
        sc = self.wait_future(g.call_async(req), 20).scene
        ps = PlanningScene(is_diff=True)
        ps.robot_state.is_diff = True
        names = [o.id for o in sc.world.collision_objects if o.id != 'table']
        for x in sc.robot_state.attached_collision_objects:
            ao = AttachedCollisionObject()
            ao.object.id, ao.object.operation = x.object.id, CollisionObject.REMOVE
            ps.robot_state.attached_collision_objects.append(ao)
            names.append(x.object.id)
        for i in names:
            ps.world.collision_objects.append(CollisionObject(id=i, operation=CollisionObject.REMOVE))
        self.wait_future(a.call_async(ApplyPlanningScene.Request(scene=ps)), 20)
        self.destroy_client(g)
        self.destroy_client(a)
        print(f'   сцена MoveIt очищена: {names}', flush=True)

    def move_all(self, zone_for, title, observe, table_height, area):
        """Распознать предметы в области area (x0, x1, y0, y1 в link_base) и переставить каждый."""
        self.set_params('object_perception', table_height=table_height)
        self.set_params('pick_place_server', observe_pose=observe)
        self.clear_scene()
        self.go_observe(observe)
        self.snap(f'{title}_observe', ('gripper', 'overhead'))
        done = 0
        failed = []
        for attempt in range(8):
            objs = []
            for _ in range(4):            # сразу после движения кадр бывает смазан — повторить
                objs = [o for o in self.detect()
                        if area[0] <= o.pose.position.x <= area[1] and area[2] <= o.pose.position.y <= area[3]]
                if objs:
                    break
                self.spin(2.0)
            print(f'   {title}: вижу {[(o.id, o.label) for o in objs]}', flush=True)
            if not objs:
                break
            objs.sort(key=lambda o: failed.count(o.id))   # неудачные — в конец очереди
            o = objs[0]
            zone = zone_for(o)
            ok, msg, dt = self.pick_place(o.id, zone)
            if not ok:
                failed.append(o.id)
            self.step(f'{title}: {o.id} ({o.label}) -> {zone}', ok, f'{msg} ({dt:.0f} с)')
            self.snap(f'{title}_{o.id}', ('overhead', 'table_a' if 'A' in title else 'table_b', 'gripper'))
            done += ok
        return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.expanduser('~/cart_pick_demo'))
    ap.add_argument('--skip-a', action='store_true', help='сразу к столу B (предметы уже на тележке)')
    ap.add_argument('--skip-park-a', action='store_true', help='тележка уже стоит у стола A')
    ap.add_argument('--place-b-only', action='store_true',
                    help='тележка уже стоит у стола B с грузом: только расставить')
    a = ap.parse_args()
    rclpy.init()
    d = Demo(a.out)
    d.spin(3)
    t_start = time.monotonic()
    try:
        d.set_params('aruco_detector', marker_id=-1)      # детектор публикует все метки, парковка берёт свою
        d.snap('start')
        if not a.skip_a and not a.place_b_only:
            if not a.skip_park_a:
                if not d.park(0, 'парковка у стола A (метка 0)'):
                    return
                d.snap('parked_A')
            if not d.mode('work'):
                return
            d.snap('work_A', ('overhead', 'table_a', 'gripper'))
            n = d.move_all(lambda o: 'cart_plate', 'стол A -> тележка', OBSERVE_A, 0.011,
                           (-0.25, 0.45, -0.65, -0.24))
            d.step('собрано на тележку', n > 0, f'{n} предметов')
            if not d.mode('drive'):
                return
            d.snap('loaded', ('overhead', 'table_a', 'front'))
        if not a.place_b_only:
            if not d.goto(*VIEW_B, 'Nav2: к столу B'):
                return
            d.snap('view_B', ('overhead', 'table_b', 'front'))
            if not d.park(1, 'парковка у стола B (метка 1)'):
                return
            d.snap('parked_B', ('overhead', 'table_b', 'front'))
        if not d.mode('work'):
            return
        n = d.move_all(lambda o: 'table_b_cylinders' if o.shape == DetectedObject.SHAPE_CYLINDER else 'table_b_boxes',
                       'тележка -> стол B', OBSERVE_PLATE, 0.0, (0.15, 0.62, -0.20, 0.45))
        d.step('расставлено на столе B', n > 0, f'{n} предметов')
        d.mode('drive')
        d.snap('finish', ('overhead', 'table_b', 'table_a'))
        d.step('весь сценарий', True, f'{time.monotonic() - t_start:.0f} с')
    except Exception as e:      # noqa: BLE001
        d.step('сбой', False, str(e))
    finally:
        rclpy.shutdown()


if __name__ == '__main__':
    main()
