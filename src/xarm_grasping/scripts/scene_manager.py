#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scene_manager — модель мира для захвата: Planning Scene MoveIt + зоны установки.

1. Planning Scene (сервис /apply_planning_scene move_group):
   * объекты из /objects (object_perception) -> CollisionObject (id = id объекта):
     MoveIt объезжает их и не сбивает соседей при подходе;
   * стол -> CollisionObject 'table' (верх чуть ниже найденной плоскости);
   * камера гриппера с кронштейном — в самой модели MoveIt (launch передаёт
     add_gripper_camera:=true в _robot_moveit_common), здесь не добавляется;
   * захват: /vacuum_gripper/held стал непустым -> ближайший к TCP объект
     прикрепляется к link_tcp (MoveIt учитывает его при переносе); отпустили ->
     открепляется и остаётся в сцене там, где его поставили.
2. Зоны установки (config/place_zones.yaml): маркеры /place_zones/markers и
   action /find_place_pose (xarm_grasping_msgs/action/FindPlacePose) — свободное
   место в зоне для объекта: сетка точек внутри зоны, коробка вдоль или поперёк
   зоны, объект целиком в зоне, до контуров других объектов (прямоугольник с
   поворотом / круг) не меньше clearance; из свободных — плотной укладкой от
   ближнего к базе конца зоны.

Параметры
  base_frame link_base  tcp_frame link_tcp  zones_file ''  rules_file ''
  (пусто — share/xarm_grasping/config/{place_zones,objects}.yaml)
  table_center [0.3, 0.0]  table_size [1.0, 1.2] (стол для MoveIt в base_frame;
  дефолт — arm_table.world)
  attach_radius 0.08 (объект ближе к TCP — тот, что в присоске)
"""
import copy
import math
import os
import threading
import time
import traceback

import numpy as np
import rclpy
import yaml
from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import Point, Pose, PoseStamped
from moveit_msgs.msg import AttachedCollisionObject, CollisionObject, PlanningScene
from moveit_msgs.srv import ApplyPlanningScene
from rclpy.action import ActionServer
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from shape_msgs.msg import SolidPrimitive
from std_msgs.msg import Bool, String
from tf2_ros import Buffer, TransformListener
from sensor_msgs.msg import Image
from visualization_msgs.msg import Marker, MarkerArray

from xarm_grasping_msgs.action import FindPlacePose
from xarm_grasping_msgs.msg import DetectedObject, DetectedObjectArray

GRIPPER_TOUCH_LINKS = ['link6', 'link_eef', 'link_tcp', 'xarm_vacuum_gripper_link',
                       'gripper_camera_bracket_link', 'gripper_camera_link']


def primitive_of(o: DetectedObject):
    p = SolidPrimitive()
    if o.shape == DetectedObject.SHAPE_BOX:
        p.type = SolidPrimitive.BOX
        p.dimensions = list(o.dimensions)
    else:
        p.type = SolidPrimitive.CYLINDER
        p.dimensions = list(o.dimensions)         # [height, radius]
    return p


def footprint_radius(o: DetectedObject):
    """Радиус описанной окружности объекта в плане."""
    if o.shape == DetectedObject.SHAPE_BOX:
        return 0.5 * math.hypot(o.dimensions[0], o.dimensions[1])
    return o.dimensions[1]


def yaw_of(o: DetectedObject):
    q = o.pose.orientation
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))


def footprint(o: DetectedObject, xy=None, yaw=None):
    """Контур в плане: ('rect', центр, полуразмеры, yaw) или ('circle', центр, r)."""
    c = np.array([o.pose.position.x, o.pose.position.y]) if xy is None else np.asarray(xy)
    if o.shape == DetectedObject.SHAPE_BOX:
        return ('rect', c, np.array(o.dimensions[:2]) / 2,
                yaw_of(o) if yaw is None else yaw)
    return ('circle', c, o.dimensions[1])


def _rect_axes(yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array([[c, s], [-s, c]])        # строки — оси прямоугольника


def gap(a, b):
    """Расстояние между контурами a и b (<0 — пересекаются), приближённо точное:
    круг-круг и круг-прямоугольник точно; прямоугольник-прямоугольник — по
    теореме о разделяющей оси (наибольший зазор по 4 осям)."""
    if a[0] == 'circle' and b[0] == 'circle':
        return np.linalg.norm(a[1] - b[1]) - a[2] - b[2]
    if a[0] == 'circle':
        a, b = b, a
    if b[0] == 'circle':                      # a — прямоугольник
        p = _rect_axes(a[3]) @ (b[1] - a[1])
        d = np.maximum(np.abs(p) - a[2], 0.0)
        inside = np.all(np.abs(p) <= a[2])
        return (-b[2] if inside else np.linalg.norm(d) - b[2])
    best = -np.inf
    for axes in (_rect_axes(a[3]), _rect_axes(b[3])):
        for ax in axes:
            ra = sum(abs(ax @ v) * h for v, h in zip(_rect_axes(a[3]), a[2]))
            rb = sum(abs(ax @ v) * h for v, h in zip(_rect_axes(b[3]), b[2]))
            best = max(best, abs(ax @ (b[1] - a[1])) - ra - rb)
    return best


def height_of(o: DetectedObject):
    return o.dimensions[2] if o.shape == DetectedObject.SHAPE_BOX else o.dimensions[0]


class SceneManager(Node):
    def __init__(self):
        super().__init__('scene_manager')
        dp = self.declare_parameter
        dp('base_frame', 'link_base')
        dp('tcp_frame', 'link_tcp')
        dp('zones_file', '')
        dp('rules_file', '')
        dp('table_center', [0.3, 0.0])
        dp('table_size', [1.0, 1.2])
        dp('attach_radius', 0.08)
        # зоны-хранилища (плита тележки): поставленный туда предмет едет вместе с рукой и сам не
        # двигается — помнить его, даже когда камера его не видит (иначе следующий ставили на него)
        dp('keep_zones', [''])
        g = lambda n: self.get_parameter(n).value  # noqa: E731
        self.base_frame, self.tcp_frame = g('base_frame'), g('tcp_frame')
        share = get_package_share_directory('xarm_grasping')
        with open(g('zones_file') or os.path.join(share, 'config', 'place_zones.yaml')) as f:
            z = yaml.safe_load(f)
        self.zones = z['zones']
        self.search_step = float(z.get('search_step', 0.01))
        self.clearance = float(z.get('clearance', 0.03))
        with open(g('rules_file') or os.path.join(share, 'config', 'objects.yaml')) as f:
            self.rules = yaml.safe_load(f)['objects']

        self.lock = threading.Lock()
        self.objects = {}            # id -> DetectedObject (последний /objects)
        self.table_z = None
        self.scene_ids = set()       # объекты, которые сейчас в мире Planning Scene
        self.attached_id = ''        # объект в присоске (прикреплён в сцене)
        self.last_place = {}         # id -> PoseStamped места, найденного find_place
        # id -> DetectedObject: поставленные САМОЙ рукой вне зон-хранилищ (поле стола B). Камера
        # распознаёт из позы над тележкой и их не видит — без памяти второй цилиндр ставили на
        # место первого (прогон 14, 2026-12-08). Забываются, когда тележка снимается с тормоза
        # (едет — link_base сдвигается) или предмет снова в присоске.
        self.placed = {}
        self.remembered = set()      # id предметов, которых нет в последнем кадре (из памяти)

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        cbg = ReentrantCallbackGroup()
        self.scene_cli = self.create_client(ApplyPlanningScene, '/apply_planning_scene',
                                            callback_group=cbg)
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
        self.create_subscription(DetectedObjectArray, '/objects', self.on_objects, latched,
                                 callback_group=cbg)
        self.create_subscription(String, '/vacuum_gripper/held', self.on_held, latched,
                                 callback_group=cbg)
        self.create_subscription(Bool, '/cart_brake', self.on_brake, latched, callback_group=cbg)
        self.pub_zones = self.create_publisher(MarkerArray, '/place_zones/markers', latched)
        # 2D-карта зон: что занято / запас / свободно (tools: place_map_view.py или rqt_image_view)
        self.pub_map = self.create_publisher(Image, '/place_zones/map', latched)
        ActionServer(self, FindPlacePose, '/find_place_pose', self.on_find_place,
                     callback_group=cbg)
        self.create_timer(1.0, self.on_timer, callback_group=cbg)
        self.publish_zones()
        self.get_logger().info(f'scene_manager: зоны {list(self.zones)}')

    # ------------------------------------------------------- Planning Scene
    def apply(self, scene: PlanningScene, what=''):
        if not self.scene_cli.service_is_ready():
            return False
        scene.is_diff = True
        scene.robot_state.is_diff = True
        fut = self.scene_cli.call_async(ApplyPlanningScene.Request(scene=scene))
        t0 = time.monotonic()
        while not fut.done() and time.monotonic() - t0 < 3.0:
            time.sleep(0.01)
        ok = fut.done() and fut.result() is not None and fut.result().success
        if not ok:
            self.get_logger().warning(f'Planning Scene не обновлена ({what})')
        return ok

    def co(self, oid, primitive=None, pose=None, op=CollisionObject.ADD):
        c = CollisionObject()
        c.header.frame_id = self.base_frame
        c.id, c.operation = oid, op
        if primitive is not None:
            c.primitives, c.primitive_poses = [primitive], [pose]
        return c

    def on_timer(self):
        self.publish_zones()
        try:
            self.publish_map()
        except Exception as e:  # noqa: BLE001 — картинка не должна ронять узел
            self.get_logger().warning(f'карта зон: {e}', throttle_duration_sec=30.0)

    # ------------------------------------------------------------- 2D-карта зон
    MAP_PX = 8          # пикселей на клетку
    MAP_CELL = 0.01     # клетка, м

    def publish_map(self):
        """Картинка /place_zones/map: каждая зона — сетка клеток 1 см (вид сверху, вверх — +X от
        основания руки, влево — +Y). Клетка: занята предметом (красный — в кадре, оранжевый — из
        памяти: плита или поставлен рукой), запас clearance вокруг (розовый), свободна (зелёный).
        Синяя рамка — последнее найденное место."""
        import cv2
        with self.lock:
            objs = list(self.objects.values())
            remembered = set(self.remembered)
            attached = self.attached_id
            last = dict(self.last_place)
        objs = [o for o in objs if o.id != attached]
        px, cell = self.MAP_PX, self.MAP_CELL
        panels = []
        for name, z in self.zones.items():
            (cx, cy), (sx, sy) = z['center'], z['size']
            nx, ny = int(round(sx / cell)), int(round(sy / cell))   # строки — X, столбцы — Y
            # центры клеток; строка 0 — дальний (+X) край, столбец 0 — край +Y
            xs = cx + sx / 2 - (np.arange(nx) + 0.5) * cell
            ys = cy + sy / 2 - (np.arange(ny) + 0.5) * cell
            X, Y = np.meshgrid(xs, ys, indexing='ij')
            P = np.stack([X, Y], -1)
            state = np.zeros((nx, ny), np.uint8)           # 0 свободно, 1 запас, 2 занято, 3 из памяти
            labels = []
            for o in objs:
                fp = footprint(o)
                if fp[0] == 'circle':
                    d = np.linalg.norm(P - fp[1], axis=-1) - fp[2]
                else:
                    q = (P - fp[1]) @ _rect_axes(fp[3]).T
                    e = np.abs(q) - fp[2]
                    d = (np.linalg.norm(np.maximum(e, 0), axis=-1)
                         + np.minimum(np.max(e, axis=-1), 0))
                if not np.any(d <= self.clearance):
                    continue
                state[(d <= self.clearance) & (state < 1)] = 1
                state[d <= 0] = 3 if o.id in remembered else 2
                labels.append(o)
            colors = {0: (90, 190, 90), 1: (200, 170, 220), 2: (60, 60, 210), 3: (40, 150, 245)}  # BGR
            img = np.zeros((nx * px, ny * px, 3), np.uint8)
            for k, c in colors.items():
                img[np.kron(state == k, np.ones((px, px), bool))] = c
            img[::px, :] = (img[::px, :] * 0.8).astype(np.uint8)     # сетка
            img[:, ::px] = (img[:, ::px] * 0.8).astype(np.uint8)

            def to_px(x, y):
                return (int((cy + sy / 2 - y) / cell * px), int((cx + sx / 2 - x) / cell * px))
            for o in labels:
                u, v = to_px(o.pose.position.x, o.pose.position.y)
                cv2.putText(img, o.id, (max(u - 30, 0), v + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.35,
                            (255, 255, 255), 1, cv2.LINE_AA)
            for oid, ps in last.items():
                x, y = ps.pose.position.x, ps.pose.position.y
                if abs(x - cx) <= sx / 2 and abs(y - cy) <= sy / 2:
                    u, v = to_px(x, y)
                    cv2.rectangle(img, (u - 8, v - 8), (u + 8, v + 8), (255, 80, 0), 2)
            free = float(np.mean(state == 0))
            head = np.full((34, max(img.shape[1], 150), 3), 30, np.uint8)
            cv2.putText(head, name, (3, 13), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1,
                        cv2.LINE_AA)
            cv2.putText(head, f'free {free:.0%}  {sx:.2f}x{sy:.2f} m', (3, 28),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.38, (200, 200, 200), 1, cv2.LINE_AA)
            body = np.full((img.shape[0], head.shape[1], 3), 30, np.uint8)
            body[:, :img.shape[1]] = img
            panels.append(np.vstack([head, body]))
        if not panels:
            return
        h = max(p.shape[0] for p in panels) + 40
        gap_px = np.full((h, 12, 3), 30, np.uint8)
        row = []
        for p in panels:
            pp = np.full((h, p.shape[1], 3), 30, np.uint8)
            pp[:p.shape[0]] = p
            row += [pp, gap_px]
        out = np.hstack(row[:-1])
        for i, t in enumerate(('red: seen  orange: remembered (not in view)  pink: clearance  '
                               'green: free  blue: last place',
                               'view from above, up: +X  left: +Y (link_base), cell 1 cm')):
            cv2.putText(out, t, (3, h - 22 + 15 * i), cv2.FONT_HERSHEY_SIMPLEX, 0.38,
                        (220, 220, 220), 1, cv2.LINE_AA)
        if out.shape[1] < 620:
            out = np.hstack([out, np.full((h, 620 - out.shape[1], 3), 30, np.uint8)])
        m = Image()
        m.header.stamp = self.get_clock().now().to_msg()
        m.header.frame_id = self.base_frame
        m.height, m.width = out.shape[:2]
        m.encoding, m.step = 'bgr8', out.shape[1] * 3
        m.data = out.tobytes()
        self.pub_map.publish(m)

    def in_keep_zone(self, o):
        for name in self.get_parameter('keep_zones').value:
            z = self.zones.get(name)
            if not z:
                continue
            (cx, cy), (sx, sy) = z['center'], z['size']
            if abs(o.pose.position.x - cx) <= sx / 2 + 0.02 and abs(o.pose.position.y - cy) <= sy / 2 + 0.02:
                return True
        return False

    def on_objects(self, msg: DetectedObjectArray):
        with self.lock:
            # предметы в зонах-хранилищах, которых нет в новом кадре (камера туда не смотрит), — оставить
            kept = []
            for old in self.objects.values():
                if old.id == self.attached_id or not self.in_keep_zone(old):
                    continue
                if any(math.hypot(n.pose.position.x - old.pose.position.x,
                                  n.pose.position.y - old.pose.position.y) < 0.04 for n in msg.objects):
                    continue
                kept.append(old)
            ids_now = {n.id for n in msg.objects} | {k.id for k in kept}
            for pid, p in list(self.placed.items()):
                if pid == self.attached_id:
                    continue
                if any(math.hypot(n.pose.position.x - p.pose.position.x,
                                  n.pose.position.y - p.pose.position.y) < 0.04 for n in msg.objects):
                    del self.placed[pid]       # снова видна камерой — дальше по кадрам
                    continue
                if pid in ids_now:             # номер занят другим предметом (перенумерация)
                    p = copy.deepcopy(p)
                    p.id = f'{pid}_placed'
                kept.append(p)
            if kept:
                msg.objects = list(msg.objects) + kept
                self.get_logger().info(f'помню в зоне-хранилище (не в кадре): {[k.id for k in kept]}')
            self.remembered = {k.id for k in kept}
            self.objects = {o.id: o for o in msg.objects}
            self.table_z = msg.table_z
            attached = self.attached_id
        s = PlanningScene()
        # стол: верх на 3 мм ниже плоскости — база руки стоит на столе и не должна
        # «касаться» его в проверке столкновений
        tc, ts = self.get_parameter('table_center').value, self.get_parameter('table_size').value
        tp = Pose()
        tp.position = Point(x=float(tc[0]), y=float(tc[1]), z=msg.table_z - 0.003 - 0.025)
        tp.orientation.w = 1.0
        s.world.collision_objects.append(self.co(
            'table', SolidPrimitive(type=SolidPrimitive.BOX,
                                    dimensions=[float(ts[0]), float(ts[1]), 0.05]), tp))
        ids = set()
        for o in msg.objects:
            if o.id == attached:
                continue
            s.world.collision_objects.append(self.co(o.id, primitive_of(o), o.pose))
            ids.add(o.id)
        for old in self.scene_ids - ids - {attached}:
            s.world.collision_objects.append(self.co(old, op=CollisionObject.REMOVE))
        if self.apply(s, 'объекты'):
            self.scene_ids = ids

    def on_brake(self, msg: Bool):
        if not msg.data and self.placed:
            with self.lock:
                self.get_logger().info(f'тормоз снят — забываю поставленные: {list(self.placed)}')
                self.placed.clear()

    def on_held(self, msg: String):
        if msg.data and not self.attached_id:
            self.attach_nearest()
        elif not msg.data and self.attached_id:
            self.detach()

    def tcp_position(self):
        try:
            t = self.tf_buffer.lookup_transform(self.base_frame, self.tcp_frame,
                                                rclpy.time.Time()).transform.translation
            return np.array([t.x, t.y, t.z])
        except Exception:  # noqa: BLE001
            return None

    def attach_nearest(self):
        tcp = self.tcp_position()
        with self.lock:
            objs = list(self.objects.values())
        if tcp is None or not objs:
            self.get_logger().warning('вакуум держит объект, но прикрепить в сцене нечего '
                                      '(нет /objects или TF)')
            return
        d = [np.linalg.norm(np.array([o.grasp_pose.position.x, o.grasp_pose.position.y,
                                      o.grasp_pose.position.z]) - tcp) for o in objs]
        i = int(np.argmin(d))
        if d[i] > self.get_parameter('attach_radius').value:
            self.get_logger().warning(f'ближайший объект {objs[i].id} в {d[i]:.3f} м от TCP — '
                                      f'не прикрепляю')
            return
        o = objs[i]
        a = AttachedCollisionObject(link_name=self.tcp_frame, touch_links=GRIPPER_TOUCH_LINKS)
        a.object = self.co(o.id, primitive_of(o), o.pose)   # поза в base_frame — MoveIt
        s = PlanningScene()                                  # пересчитает к link_tcp
        s.robot_state.attached_collision_objects = [a]       # из мира MoveIt уберёт сам
        if self.apply(s, f'прикрепить {o.id}'):
            self.attached_id = o.id
            self.scene_ids.discard(o.id)
            self.get_logger().info(f'{o.id} прикреплён к {self.tcp_frame}')

    def detach(self):
        a = AttachedCollisionObject(link_name=self.tcp_frame)
        a.object = self.co(self.attached_id, op=CollisionObject.REMOVE)
        s = PlanningScene()
        s.robot_state.attached_collision_objects = [a]
        if self.apply(s, f'открепить {self.attached_id}'):
            # MoveIt возвращает объект в мир там, где он отпущен; уточнит следующий /objects
            self.get_logger().info(f'{self.attached_id} откреплён')
            self.scene_ids.add(self.attached_id)
            ps = self.last_place.pop(self.attached_id, None)
            tcp = self.tcp_position()
            if ps is not None and (tcp is None or math.hypot(tcp[0] - ps.pose.position.x,
                                                              tcp[1] - ps.pose.position.y) > 0.05):
                ps = None                      # отпущен не над местом (put_back) — позу уточнит кадр
            with self.lock:
                self.placed.pop(self.attached_id, None)
                o = self.objects.get(self.attached_id)
                if o is not None and ps is not None:
                    o.pose = ps.pose           # там, куда его поставили (уточнит следующий кадр)
                    if not self.in_keep_zone(o):
                        self.placed[o.id] = o
            self.attached_id = ''

    # ------------------------------------------------------------- зоны
    def zone_for(self, o: DetectedObject):
        cat = self.rules.get(o.label, {}).get('category', o.label)
        for name, z in self.zones.items():
            acc = z.get('accepts', [])
            if o.label in acc or cat in acc:
                return name
        return None

    def on_find_place(self, goal_handle):
        req = goal_handle.request
        res = FindPlacePose.Result()
        ok, msg, zone, pose = self.find_place(req.object_id, req.zone)
        res.success, res.message, res.zone = ok, msg, zone
        if ok:
            res.place_pose = pose
            goal_handle.succeed()
        else:
            goal_handle.abort()
        return res

    def find_place(self, object_id, zone=''):
        """(ok, сообщение, зона, PoseStamped центра объекта на месте)."""
        with self.lock:
            o = self.objects.get(object_id)
            others = [v for k, v in self.objects.items() if k != object_id]
            table_z = self.table_z
        if o is None:
            return False, f'объект {object_id} не найден в /objects', '', None
        zone = zone or self.zone_for(o)
        if not zone or zone not in self.zones:
            return False, f'нет зоны для {o.label} (place_zones.yaml)', zone or '', None
        z = self.zones[zone]
        cx, cy = z['center']
        sx, sy = z['size']
        # коробку — вдоль X зоны (yaw 0) или поперёк (yaw π/2), что лучше; цилиндр — как есть
        yaws = [0.0, math.pi / 2] if o.shape == DetectedObject.SHAPE_BOX else [0.0]
        others_fp = [footprint(v) for v in others]
        free, free_yaw = [], []
        for yaw in yaws:
            half = (np.array(o.dimensions[:2]) / 2 if o.shape == DetectedObject.SHAPE_BOX
                    else np.array([o.dimensions[1]] * 2))
            if yaw:
                half = half[::-1]
            if np.any(2 * half > [sx, sy]):
                continue
            for x in np.arange(cx - sx / 2 + half[0], cx + sx / 2 - half[0] + 1e-9,
                               self.search_step):
                for y in np.arange(cy - sy / 2 + half[1], cy + sy / 2 - half[1] + 1e-9,
                                   self.search_step):
                    fp = footprint(o, (x, y), yaw)
                    if all(gap(fp, f) > self.clearance for f in others_fp):
                        free.append((x, y))
                        free_yaw.append(yaw)
        if not free:
            return False, f'в {zone} нет свободного места для {o.id}', zone, None
        free = np.array(free)
        # плотная укладка рядами от ближнего к базе конца зоны (по X), в ряду —
        # от края зоны, обращённого к базе (по |Y|); без поворота — при прочих
        # равных (штраф 1 см). Раньше ставили ближе к центру/удобной полосе —
        # первый объект занимал середину, и у края оставалось неиспользуемое место.
        cost = ((free[:, 0] - (cx - sx / 2))
                + 0.3 * np.abs(np.abs(free[:, 1]) - (abs(cy) - sy / 2))
                + 0.01 * (np.array(free_yaw) > 0))
        if z.get('spread') and others_fp:
            # spread: как можно дальше от уже стоящих (поле на столе B — не хранилище, плотность не
            # нужна; вплотную второй цилиндр мешал опусканию, 2026-12-08); вес 3 перекрывает укладку
            gaps = np.array([min(gap(footprint(o, (x, y), yw), f) for f in others_fp)
                             for (x, y), yw in zip(free, free_yaw)])
            cost = cost - 3.0 * np.minimum(gaps, 0.15)
        k = int(np.argmin(cost))
        best, best_yaw = free[k], free_yaw[k]
        ps = PoseStamped()
        ps.header.frame_id = self.base_frame
        ps.pose.position.x, ps.pose.position.y = float(best[0]), float(best[1])
        ps.pose.position.z = float(table_z + height_of(o) / 2)
        ps.pose.orientation.z = math.sin(best_yaw / 2)
        ps.pose.orientation.w = math.cos(best_yaw / 2)
        self.last_place[o.id] = ps
        return (True, f'{o.id} -> {zone} ({best[0]:.3f}, {best[1]:.3f}, '
                      f'поворот {math.degrees(best_yaw):.0f}°)', zone, ps)

    def publish_zones(self):
        arr = MarkerArray()
        z0 = (self.table_z if self.table_z is not None else 0.0) + 0.001
        for i, (name, z) in enumerate(self.zones.items()):
            col = z.get('color', [0.3, 0.8, 0.3])
            m = Marker()
            m.header.frame_id = self.base_frame
            m.ns, m.id, m.type = 'place_zones', i, Marker.CUBE
            m.pose.position = Point(x=float(z['center'][0]), y=float(z['center'][1]), z=z0)
            m.pose.orientation.w = 1.0
            m.scale.x, m.scale.y, m.scale.z = float(z['size'][0]), float(z['size'][1]), 0.002
            m.color.r, m.color.g, m.color.b, m.color.a = col[0], col[1], col[2], 0.35
            t = Marker()
            t.header.frame_id = self.base_frame
            t.ns, t.id, t.type = 'place_zone_labels', i, Marker.TEXT_VIEW_FACING
            t.pose.position = Point(x=float(z['center'][0]), y=float(z['center'][1]), z=z0 + 0.03)
            t.pose.orientation.w = 1.0
            t.scale.z = 0.025
            t.color.r = t.color.g = t.color.b = t.color.a = 1.0
            t.text = f"{name}: {', '.join(z.get('accepts', []))}"
            arr.markers += [m, t]
        self.pub_zones.publish(arr)


def main():
    rclpy.init()
    node = SceneManager()
    ex = MultiThreadedExecutor(num_threads=4)
    ex.add_node(node)
    try:
        while rclpy.ok():
            try:
                ex.spin()
            except (KeyboardInterrupt, ExternalShutdownException):
                break
            except Exception:  # noqa: BLE001
                node.get_logger().error('исключение, продолжаю:\n' + traceback.format_exc())
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == '__main__':
    main()
