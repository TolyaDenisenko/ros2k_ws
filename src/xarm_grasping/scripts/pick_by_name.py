#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
pick_by_name — «возьми куб 2»: принимает команду текстом, находит предмет на столе и берёт его
через /pick_place. Если предметов этого вида несколько, а номер не назван — спрашивает
«этот?», показывая стрелку на предмете.

Команды (топик /pick_command, std_msgs/String; из приложения, rosbridge или `ros2 topic pub`)
  <название> <номер>   — взять конкретный: «куб 2», «cube 2», «пластина 1»;
  <название>           — один такой предмет на столе: берёт; несколько — диалог «этот?»;
  да | yes | ок        — в диалоге: взять показанный предмет;
  нет | no | дальше    — в диалоге: показать следующий;
  стоп | отмена | stop — отменить диалог и текущее взятие;
  список | list        — ответить, что есть на столе;
  посмотри | осмотр | look — рука в позу наблюдения, свежее распознавание, список с номерами
                         («куб 1, цилиндр 1, цилиндр 2»); нужен look_before или observe_pose;
  возьми всё | всё | all — взять все предметы по очереди, пока на столе что-то есть;
  выгрузи | разгрузи | выложи всё | unload — переставить всё С ТЕЛЕЖКИ на стол по полям:
                         цилиндры — в unload_zone_cylinder, остальное — в unload_zone_box (рука на тележке).
Слова «возьми», «бери», «take», «pick» в начале команды можно писать: «возьми куб 2» = «куб 2».
Названия и синонимы — config/object_catalog.yaml.

Номер предмета — порядковый номер среди предметов ЭТОГО класса на столе, считая по положению:
сначала меньшее y, при равных — меньшее x (в системе руки link_base). Пока предметы не двигают,
номера не меняются; после перестановки порядок считается заново. Номер показан на картинке.

Ответы (топик /pick_status, std_msgs/String, transient_local): понятный текст для приложения —
«ищу…», «беру куб 2», «этот куб? (да/нет)», «готово», «нет такого предмета» и т.д.
Для программы то же в /pick_status_json (JSON: state, text, class, number, object_id).

Подсказка в диалоге (когда рука в позе наблюдения — после каждого взятия она там):
  /pick_by_name/image   — кадр камеры со стрелкой на предмете, подпись «куб 2 — этот?»; пока диалог
                          открыт, обновляется раз в секунду (окно можно открыть в любой момент);
  /pick_by_name/marker  — стрелка и подпись в RViz (MarkerArray, link_base).

Параметры
  catalog (путь к yaml, по умолчанию config/object_catalog.yaml пакета)
  min_detector_score 0.3 — уверенность нейросети, с которой верим её названию (ниже — класс по размерам)
  image_topic /gripper_camera/color/image_raw   camera_info_topic /gripper_camera/color/camera_info
  base_frame link_base   objects_topic /objects (для проверок можно подменить)
  survey_before_pick true — перед разбором команды с названием предмета рука осматривает стол с разных
               сторон (сервис /survey_objects, узел survey_objects.py), и класс берётся из уточнённого
               результата /objects_refined; нет сервиса или осмотр не удался — работаем как раньше
  min_refined_score 0.15 — итог голосования ниже — не верим ему, класс по размерам
  look_before false — true: перед каждой командой (список, взять, всё) рука встаёт в позу наблюдения
               observe_pose и вызывается /detect_objects (свежий список). Нужно, когда распознавание
               не идёт само по таймеру (рука на тележке: cart_pick_stack.launch.py)
  observe_pose [] — [x, y, z] присоски в base_frame для «посмотри» и look_before (присоска вниз)
  table_area [] — [x0, x1, y0, y1] в base_frame: что считать предметами на столе (остальное — не
               видим и не берём); на тележке — сторона стола, без плиты с грузом
  unload_observe_pose [] — поза наблюдения для «выгрузи»: в кадре и плита тележки, и поля стола
  unload_area [] — [x0, x1, y0, y1]: где лежит груз (плита тележки)
  unload_zone_cylinder '', unload_zone_box '' — зоны (place_zones) для цилиндров и остального
  unload_table_height 0.0, load_table_height 0.0 — высота «стола» для object_perception при выгрузке
               (плита) и после неё (стол); observe_pose pick_place_server тоже переключается
  zone '' — куда ставить: пусто — из каталога (у классов там пусто — по правилам зон); на тележке
               cart_plate — плита тележки
"""
import json
import math
import os
import threading
import time

import numpy as np
import rclpy
import yaml
from ament_index_python.packages import get_package_share_directory
from geometry_msgs.msg import Point
from rclpy.action import ActionClient
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import ExternalShutdownException, MultiThreadedExecutor
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from sensor_msgs.msg import CameraInfo, Image
from std_msgs.msg import String
from std_srvs.srv import Trigger
from tf2_ros import Buffer, TransformListener
from visualization_msgs.msg import Marker, MarkerArray

from geometry_msgs.msg import Pose
from moveit_msgs.action import MoveGroup
from moveit_msgs.msg import Constraints, MoveItErrorCodes, OrientationConstraint, PositionConstraint
from rcl_interfaces.msg import Parameter, ParameterType, ParameterValue
from rcl_interfaces.srv import SetParameters
from shape_msgs.msg import SolidPrimitive
from xarm_grasping_msgs.action import DetectObjects, PickPlace
from xarm_grasping_msgs.msg import DetectedObject, DetectedObjectArray

YES = {'да', 'yes', 'y', 'ок', 'ok', 'этот', 'верно'}
NO = {'нет', 'no', 'n', 'дальше', 'next', 'другой'}
STOP = {'стоп', 'stop', 'отмена', 'cancel'}
LIST = {'список', 'list', 'что на столе'}
LOOK = {'посмотри', 'осмотрись', 'осмотр', 'look', 'смотри'}
ALL = {'всё', 'все', 'возьми всё', 'возьми все', 'бери всё', 'бери все', 'all', 'take all', 'pick all'}
UNLOAD = {'выгрузи', 'разгрузи', 'выгрузи всё', 'выгрузи все', 'выложи всё', 'выложи все', 'unload'}
VERBS = ('возьми', 'бери', 'взять', 'take', 'pick')


def ordered(objs):
    """Порядок предметов одного класса: меньшее y, при равных меньшее x (номера 1, 2, …)."""
    return sorted(objs, key=lambda o: (round(o.pose.position.y, 3), o.pose.position.x))


class PickByName(Node):
    def __init__(self):
        super().__init__('pick_by_name')
        dp = self.declare_parameter
        dp('catalog', '')
        dp('min_detector_score', 0.3)
        dp('image_topic', '/gripper_camera/color/image_raw')
        dp('camera_info_topic', '/gripper_camera/color/camera_info')
        dp('base_frame', 'link_base')
        dp('objects_topic', '/objects')
        dp('survey_before_pick', True)
        dp('survey_service', '/survey_objects')
        dp('min_refined_score', 0.15)
        dp('look_before', False)
        dp('observe_pose', [0.0])           # [x, y, z]; [0.0] — не задана
        dp('zone', '')
        dp('table_area', [0.0])
        dp('unload_observe_pose', [0.0])
        dp('unload_area', [0.0])
        dp('unload_zone_cylinder', '')
        dp('unload_zone_box', '')
        dp('unload_table_height', 0.0)
        dp('load_table_height', 0.0)        # [x0, x1, y0, y1] в base_frame: какие предметы «на столе»; [0.0] — все
        path = self.get_parameter('catalog').value or os.path.join(
            get_package_share_directory('xarm_grasping'), 'config', 'object_catalog.yaml')
        self.catalog = yaml.safe_load(open(path))['catalog']
        self.alias = {}
        for cls, e in self.catalog.items():
            for a in e['aliases'] + [cls]:
                self.alias[str(a).lower()] = cls
        # «предмет» — всё, чей класс не из каталога (например, по размерам вышел общий «box»):
        # его тоже видно в списке и можно взять («предмет 1», «возьми всё»)
        self.catalog.setdefault('other', {'aliases': ['предмет', 'object', 'неизвестный'], 'zone': ''})
        for a in self.catalog['other']['aliases'] + ['other']:
            self.alias.setdefault(str(a).lower(), 'other')
        self.title = {cls: e['aliases'][0] for cls, e in self.catalog.items()}

        cbg = ReentrantCallbackGroup()
        latched = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL,
                             reliability=ReliabilityPolicy.RELIABLE)
        self.pub_status = self.create_publisher(String, '/pick_status', latched)
        self.pub_json = self.create_publisher(String, '/pick_status_json', latched)
        self.pub_marker = self.create_publisher(MarkerArray, '/pick_by_name/marker', 10)
        self.pub_image = self.create_publisher(Image, '/pick_by_name/image', 1)
        self.create_subscription(String, '/pick_command', self.on_command, 10,
                                 callback_group=cbg)
        self.create_subscription(DetectedObjectArray, self.get_parameter('objects_topic').value,
                                 self.on_objects, latched,
                                 callback_group=cbg)
        self.create_subscription(Image, self.get_parameter('image_topic').value, self.on_image, 1,
                                 callback_group=cbg)
        self.create_subscription(CameraInfo, self.get_parameter('camera_info_topic').value,
                                 lambda m: setattr(self, 'cam', m), 1, callback_group=cbg)
        self.client = ActionClient(self, PickPlace, '/pick_place', callback_group=cbg)
        self.move = ActionClient(self, MoveGroup, '/move_action', callback_group=cbg)
        self.detect = ActionClient(self, DetectObjects, '/detect_objects', callback_group=cbg)
        self.refined = {}          # id -> (класс, уверенность) после осмотра
        self.create_subscription(DetectedObjectArray, '/objects_refined', self.on_refined, latched,
                                 callback_group=cbg)
        self.survey = self.create_client(Trigger, self.get_parameter('survey_service').value,
                                         callback_group=cbg)
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.objects = []          # последний /objects
        self.image = None
        self.cam = None
        self.dialog = None         # {'cls', 'cands': [...], 'i': int}
        self.shown = None          # (предмет, подпись, подпись на картинке) пока открыт диалог
        self.busy = False
        self.stop_all = False
        self.ov = {}                # подмена параметров на время «выгрузи»
        self.zone_for = None        # выбор зоны по предмету на время «выгрузи»
        self.goal_handle = None
        self.lock = threading.Lock()
        # пока диалог открыт, подсказку на картинке обновляем раз в секунду: окно, подключившееся
        # позже, или пропущенный кадр не оставят пустой экран, а кадр камеры не «замерзает»
        self.create_timer(1.0, self.refresh_hint, callback_group=cbg)
        self.say('state_idle', 'готов: напишите, что взять, например «куб 1»')
        self.get_logger().info(f'готов: /pick_command, классы: {", ".join(self.catalog)}')

    # ------------------------------------------------------------ вывод
    def say(self, state, text, cls='', number=0, object_id=''):
        self.get_logger().info(f'[{state}] {text}')
        self.pub_status.publish(String(data=text))
        self.pub_json.publish(String(data=json.dumps(
            {'state': state, 'text': text, 'class': cls, 'number': number,
             'object_id': object_id}, ensure_ascii=False)))

    def on_objects(self, msg):
        self.objects = list(msg.objects)

    def on_refined(self, msg):
        self.refined = {o.id: (o.detector_label, o.detector_score) for o in msg.objects if o.detector_label}
        # те же голоса по месту: номер предмета содержит класс и может смениться между взглядами
        self.refined_xy = [(o.pose.position.x, o.pose.position.y, o.detector_label, o.detector_score)
                           for o in msg.objects if o.detector_label]

    def run_survey(self):
        """Осмотр стола с разных сторон (survey_objects). True — уточнённые классы получены."""
        if not self.get_parameter('survey_before_pick').value:
            return False
        if not self.survey.wait_for_service(timeout_sec=1.0):
            self.get_logger().warning('нет сервиса осмотра — классы только из позы наблюдения')
            return False
        self.say('survey', 'осматриваю стол с разных сторон (около минуты)…')
        fut = self.survey.call_async(Trigger.Request())
        end = time.monotonic() + 240.0
        while not fut.done() and time.monotonic() < end:
            time.sleep(0.1)
        r = fut.result() if fut.done() else None
        if r is None or not r.success:
            self.say('survey', f'осмотр не удался ({r.message if r else "нет ответа"}) — '
                     'классы из позы наблюдения')
            return False
        time.sleep(0.5)                  # /objects_refined приходит следом за ответом
        self.say('survey', r.message)
        return True

    def on_image(self, msg):
        self.image = msg

    # ------------------------------------------------------------ разбор
    def cls_of(self, o):
        """Класс предмета: итог осмотра с разных сторон, иначе название нейросети сверху (если ей
        верим), иначе по размерам."""
        lab, sc = self.refined.get(o.id, ('', 0.0))
        if not lab:
            for x, y, l2, s2 in getattr(self, 'refined_xy', []):
                if math.hypot(o.pose.position.x - x, o.pose.position.y - y) <= 0.04:
                    lab, sc = l2, s2
                    break
        if lab and sc >= float(self.get_parameter('min_refined_score').value):
            return lab
        if o.detector_label and o.detector_score >= float(self.get_parameter('min_detector_score').value):
            return o.detector_label
        return o.label

    def p(self, name):
        """Параметр с учётом подмены на время «выгрузи»."""
        return self.ov[name] if name in self.ov else self.get_parameter(name).value

    def on_table(self, o):
        """Предмет в рабочей области стола (table_area). На тележке камера из позы наблюдения видит и
        плиту с уже собранным грузом — его не считаем и не берём снова."""
        a = list(self.p('table_area'))
        if len(a) != 4:
            return True
        x, y = o.pose.position.x, o.pose.position.y
        return a[0] <= x <= a[1] and a[2] <= y <= a[3]

    def by_class(self, cls):
        if cls == 'other':
            known = set(self.catalog) - {'other'}
            return ordered([o for o in self.objects if self.cls_of(o) not in known and self.on_table(o)])
        return ordered([o for o in self.objects if self.cls_of(o) == cls and self.on_table(o)])

    def parse(self, text):
        """-> (класс, номер или 0) либо (None, 0)."""
        words = text.lower().replace(',', ' ').split()
        if words and words[0] in VERBS:
            words = words[1:]
        number = 0
        if words and words[-1].isdigit():
            number = int(words[-1])
            words = words[:-1]
        cls = self.alias.get(' '.join(words)) or (self.alias.get(words[0]) if words else None)
        return cls, number

    # ------------------------------------------------------------ команды
    def on_command(self, msg):
        text = msg.data.strip().lower()
        if not text:
            return
        if text in STOP:
            return self.cancel()
        if text in LIST and not self.get_parameter('look_before').value:
            return self.list_objects()
        if text in LIST or text in LOOK:
            return self.run_bg(self.look_and_list)
        if text in ALL:
            return self.run_bg(self.take_all)
        if text in UNLOAD:
            return self.run_bg(self.unload)
        if self.dialog and text in YES:
            return self.confirm()
        if self.dialog and text in NO:
            return self.next_candidate()
        if self.busy:
            return self.say('busy', 'занят: уже выполняю взятие. Скажите «стоп», чтобы отменить')
        cls, number = self.parse(text)
        if cls is None:
            known = ', '.join(self.title.values())
            return self.say('unknown', f'не понял «{msg.data.strip()}». Я знаю: {known}')
        self.dialog = None
        self.busy = True
        try:
            # сначала свежий взгляд (номера предметов — по нему), потом осмотр под 45°: так голоса
            # осмотра привязаны к тем же номерам. Прежние голоса не стираем, пока нет новых
            if self.get_parameter('look_before').value and not self.look():
                return
            self.run_survey()
        finally:
            self.busy = False
        cands = self.by_class(cls)
        if not cands:
            return self.say('not_found', f'нет такого предмета на столе: {self.title[cls]}', cls)
        if number:
            if number > len(cands):
                return self.say('not_found', f'{self.title[cls]} {number}: на столе только '
                                f'{len(cands)} шт.', cls, number)
            return self.start_pick(cls, number, cands[number - 1])
        if len(cands) == 1:
            return self.start_pick(cls, 1, cands[0])
        self.dialog = {'cls': cls, 'cands': cands, 'i': 0}
        self.ask()

    def list_objects(self):
        parts, names = [], []
        for cls in self.catalog:
            objs = self.by_class(cls)
            if objs:
                parts.append(f'{self.title[cls]} — {len(objs)}')
                names += [f'{self.title[cls]} {i + 1}' for i in range(len(objs))]
        if not names:
            return self.say('list', 'на столе: ничего не видно')
        self.say('list', f'на столе {len(names)}: ' + ', '.join(names) + ' (' + ', '.join(parts) + ')')

    # ------------------------------------------------------------ посмотреть / взять всё
    def run_bg(self, fn):
        if self.busy:
            return self.say('busy', 'занят: уже выполняю команду. Скажите «стоп», чтобы отменить')
        self.dialog = None
        self.busy = True
        self.stop_all = False

        def job():
            try:
                fn()
            except Exception as e:      # noqa: BLE001
                self.say('error', f'ошибка: {e}')
            finally:
                self.busy = False
        threading.Thread(target=job, daemon=True).start()

    def wait(self, fut, timeout):
        end = time.monotonic() + timeout
        while not fut.done() and time.monotonic() < end:
            time.sleep(0.05)
        return fut.result() if fut.done() else None

    def go_observe(self):
        xyz = list(self.p('observe_pose'))
        if len(xyz) != 3:
            return True                     # поза не задана — смотрим оттуда, где рука сейчас
        if not self.move.wait_for_server(timeout_sec=30.0):
            self.say('error', 'нет MoveIt (/move_action)')
            return False
        g = MoveGroup.Goal()
        r = g.request
        r.group_name = 'xarm6'
        pc = PositionConstraint()
        pc.header.frame_id = pc_frame = self.get_parameter('base_frame').value
        pc.link_name = 'link_tcp'
        pc.constraint_region.primitives = [SolidPrimitive(type=SolidPrimitive.SPHERE, dimensions=[0.002])]
        c = Pose()
        c.position.x, c.position.y, c.position.z = (float(v) for v in xyz)
        c.orientation.w = 1.0
        pc.constraint_region.primitive_poses = [c]
        pc.weight = 1.0
        oc = OrientationConstraint()
        oc.header.frame_id = pc_frame
        oc.link_name = 'link_tcp'
        # присоска вниз: Rx(pi) = (1, 0, 0, 0). w обнулить явно — по умолчанию w = 1
        oc.orientation.x, oc.orientation.y, oc.orientation.z, oc.orientation.w = 1.0, 0.0, 0.0, 0.0
        oc.absolute_x_axis_tolerance = oc.absolute_y_axis_tolerance = oc.absolute_z_axis_tolerance = 0.05
        oc.weight = 1.0
        r.goal_constraints = [Constraints(position_constraints=[pc], orientation_constraints=[oc])]
        r.num_planning_attempts, r.allowed_planning_time = 5, 5.0
        r.max_velocity_scaling_factor = r.max_acceleration_scaling_factor = 0.3
        r.start_state.is_diff = True
        g.planning_options.planning_scene_diff.is_diff = True
        g.planning_options.planning_scene_diff.robot_state.is_diff = True
        for _ in range(3):          # MoveIt не знает корпуса тележки: случайный путь иногда не проходит
            gh = self.wait(self.move.send_goal_async(g), 30.0)
            res = self.wait(gh.get_result_async(), 120.0) if gh and gh.accepted else None
            if res is not None and res.result.error_code.val == MoveItErrorCodes.SUCCESS:
                return True
        self.say('error', 'не смог встать в позу наблюдения')
        return False

    def look(self):
        """Поза наблюдения и свежее распознавание: self.objects обновлён. False — не получилось."""
        self.say('look', 'смотрю на стол…')
        if not self.go_observe():
            return False
        if not self.detect.wait_for_server(timeout_sec=30.0):
            self.say('error', 'нет распознавания (/detect_objects)')
            return False
        for _ in range(4):          # сразу после движения кадр бывает смазан — повторить
            gh = self.wait(self.detect.send_goal_async(DetectObjects.Goal(update_scene=True)), 30.0)
            r = self.wait(gh.get_result_async(), 60.0) if gh and gh.accepted else None
            if r is not None and r.result.success and r.result.objects.objects:
                self.objects = list(r.result.objects.objects)
                return True
            time.sleep(2.0)
        self.objects = []
        return True

    def look_and_list(self):
        if self.look():
            self.run_survey()             # осмотр под 45° (survey_before_pick): класс голосованием
            self.list_objects()

    def pick_sync(self, cls, number, obj):
        """Взять и дождаться итога. True — поставлен."""
        if not self.client.wait_for_server(timeout_sec=30.0):
            self.say('error', 'нет сервера /pick_place (запущен ли MoveIt?)')
            return False
        title = f'{self.title[cls]} {number}'
        self.say('picking', f'беру {title}', cls, number, obj.id)
        zone = (self.zone_for(obj) if self.zone_for else
                self.get_parameter('zone').value or self.catalog[cls].get('zone', ''))
        gh = self.wait(self.client.send_goal_async(
            PickPlace.Goal(object_id=obj.id, zone=zone),
            feedback_callback=lambda m: self.say('progress', f'{title}: {m.feedback.stage} — '
                                                 f'{m.feedback.detail}', cls, number, obj.id)), 30.0)
        if gh is None or not gh.accepted:
            self.say('error', f'{title}: задание отклонено', cls, number, obj.id)
            return False
        self.goal_handle = gh
        r = self.wait(gh.get_result_async(), 300.0)
        self.goal_handle = None
        ok = r is not None and r.result.success
        self.say('done' if ok else 'failed', f'готово: {title} поставлен' if ok else
                 f'не удалось взять {title}: {r.result.message if r else "нет ответа"}', cls, number, obj.id)
        return ok

    def set_remote(self, node, **kw):
        """Параметры другого узла (object_perception, pick_place_server). False — не вышло."""
        cli = self.create_client(SetParameters, f'/{node}/set_parameters')
        try:
            if not cli.wait_for_service(timeout_sec=20.0):
                return False
            req = SetParameters.Request()
            for k, v in kw.items():
                pv = ParameterValue()
                if isinstance(v, float):
                    pv.type, pv.double_value = ParameterType.PARAMETER_DOUBLE, v
                else:
                    pv.type, pv.double_array_value = ParameterType.PARAMETER_DOUBLE_ARRAY, [float(x) for x in v]
                req.parameters.append(Parameter(name=k, value=pv))
            r = self.wait(cli.call_async(req), 20.0)
            return r is not None and all(x.successful for x in r.results)
        finally:
            self.destroy_client(cli)

    def unload(self):
        """Всё с тележки — на стол по полям: цилиндры в unload_zone_cylinder, остальное в unload_zone_box."""
        obs = list(self.get_parameter('unload_observe_pose').value)
        area = list(self.get_parameter('unload_area').value)
        zc, zb = self.get_parameter('unload_zone_cylinder').value, self.get_parameter('unload_zone_box').value
        if len(obs) != 3 or len(area) != 4 or not (zc or zb):
            return self.say('error', 'выгрузка не настроена (unload_observe_pose, unload_area, unload_zone_*)')
        main_obs = list(self.get_parameter('observe_pose').value)
        ok = (self.set_remote('object_perception', table_height=float(self.get_parameter('unload_table_height').value))
              and self.set_remote('pick_place_server', observe_pose=obs))
        if not ok:
            return self.say('error', 'не смог переключить восприятие/pick_place на выгрузку')
        self.ov = {'observe_pose': obs, 'table_area': area}
        self.zone_for = lambda o: (zc if o.shape == DetectedObject.SHAPE_CYLINDER else zb) or zc or zb
        self.say('unload', 'выгружаю с тележки на стол по полям…')
        try:
            self.take_all()
        finally:
            self.ov, self.zone_for = {}, None
            self.set_remote('object_perception', table_height=float(self.get_parameter('load_table_height').value))
            if len(main_obs) == 3:
                self.set_remote('pick_place_server', observe_pose=main_obs)

    def take_all(self):
        """Взять все предметы по очереди. После каждого — свежий взгляд (предметы могли сдвинуться)."""
        done, failed = 0, {}
        # один осмотр под 45° в начале (survey_before_pick): класс каждого предмета — голосованием
        # нейросети с нескольких ракурсов; центр потом уточняет прицельный взгляд pick_place_server
        if self.look():
            self.run_survey()
        while not self.stop_all:
            if not self.look():
                break
            cands = []
            for cls in self.catalog:
                cands += [(cls, i + 1, o) for i, o in enumerate(self.by_class(cls))]
            # неудачи считаем по МЕСТУ (клетка 3 см), а не по id: класс и id одного предмета между кадрами
            # меняются («цилиндр 1» ↔ «предмет 1»), и по id он не пропускался (2026-11-18)
            def spot(o):
                return (round(o.pose.position.x / 0.03), round(o.pose.position.y / 0.03))
            cands = [c for c in cands if failed.get(spot(c[2]), 0) < 2]  # дважды не вышло — пропустить
            if not cands:
                break
            cands.sort(key=lambda c: failed.get(spot(c[2]), 0))          # неудачные — в конец очереди
            cls, number, obj = cands[0]
            if self.pick_sync(cls, number, obj):
                done += 1
            else:
                failed[spot(obj)] = failed.get(spot(obj), 0) + 1
        left = len([o for o in self.objects if self.on_table(o)])
        where = 'на тележке' if self.zone_for else 'на столе'
        self.say('done_all', f'{"выгрузил" if self.zone_for else "взял"} всё, что смог: {done} шт.'
                 + (f'; осталось {where} {left}' if left else ''))

    # ------------------------------------------------------------ диалог «этот?»
    def ask(self):
        d = self.dialog
        o = d['cands'][d['i']]
        n = d['i'] + 1
        self.say('ask', f'{self.title[d["cls"]]} {n} из {len(d["cands"])} — этот? (да / нет / стоп)',
                 d['cls'], n, o.id)
        self.shown = (o, f'{self.title[d["cls"]]} {n} — этот?', f'{d["cls"]} {n} - this one?')
        self.show(*self.shown)

    def refresh_hint(self):
        if self.dialog and self.shown:
            o, _, image_label = self.shown
            top = Point(x=o.grasp_pose.position.x, y=o.grasp_pose.position.y,
                        z=o.grasp_pose.position.z)
            self.draw_on_image(top, image_label)

    def next_candidate(self):
        d = self.dialog
        d['i'] += 1
        if d['i'] >= len(d['cands']):
            self.dialog = None
            self.clear_marker()
            return self.say('not_found', 'больше таких предметов нет')
        self.ask()

    def confirm(self):
        d, self.dialog = self.dialog, None
        self.clear_marker()
        self.start_pick(d['cls'], d['i'] + 1, d['cands'][d['i']])

    def cancel(self):
        self.stop_all = True
        self.dialog = None
        self.clear_marker()
        if self.goal_handle is not None:
            self.goal_handle.cancel_goal_async()
            return self.say('cancel', 'отменяю взятие')
        self.say('cancel', 'отменено')

    # ------------------------------------------------------------ взятие
    def start_pick(self, cls, number, obj):
        if not self.client.wait_for_server(timeout_sec=2.0):
            return self.say('error', 'нет сервера /pick_place (запущен ли MoveIt?)', cls, number)
        with self.lock:
            self.busy = True
        title = f'{self.title[cls]} {number}'
        self.say('picking', f'беру {title}', cls, number, obj.id)
        goal = PickPlace.Goal(object_id=obj.id,
                              zone=self.get_parameter('zone').value or self.catalog[cls].get('zone', ''))

        def fb(m):
            self.say('progress', f'{title}: {m.feedback.stage} — {m.feedback.detail}', cls, number,
                     obj.id)

        fut = self.client.send_goal_async(goal, feedback_callback=fb)
        fut.add_done_callback(lambda f: self.on_accepted(f, cls, number, obj.id, title))

    def on_accepted(self, fut, cls, number, oid, title):
        gh = fut.result()
        if not gh.accepted:
            self.busy = False
            return self.say('error', f'{title}: задание отклонено', cls, number, oid)
        self.goal_handle = gh
        gh.get_result_async().add_done_callback(
            lambda f: self.on_result(f, cls, number, oid, title))

    def on_result(self, fut, cls, number, oid, title):
        r = fut.result().result
        self.busy, self.goal_handle = False, None
        if r.success:
            self.say('done', f'готово: {title} поставлен', cls, number, oid)
        else:
            self.say('failed', f'не удалось взять {title}: {r.message}', cls, number, oid)

    # ------------------------------------------------------------ подсказка на картинке и в RViz
    def clear_marker(self):
        m = Marker()
        m.action = Marker.DELETEALL
        self.pub_marker.publish(MarkerArray(markers=[m]))

    def show(self, o, label, image_label):
        base = self.get_parameter('base_frame').value
        top = Point(x=o.grasp_pose.position.x, y=o.grasp_pose.position.y,
                    z=o.grasp_pose.position.z)
        arrow = Marker()
        arrow.header.frame_id = base
        arrow.ns, arrow.id, arrow.type, arrow.action = 'pick', 1, Marker.ARROW, Marker.ADD
        arrow.points = [Point(x=top.x, y=top.y, z=top.z + 0.12), top]
        arrow.scale.x, arrow.scale.y, arrow.scale.z = 0.025, 0.05, 0.06      # толстая
        arrow.color.r, arrow.color.g, arrow.color.b, arrow.color.a = 1.0, 0.0, 0.0, 1.0  # красная
        text = Marker()
        text.header.frame_id = base
        text.ns, text.id, text.type, text.action = 'pick', 2, Marker.TEXT_VIEW_FACING, Marker.ADD
        text.pose.position = Point(x=top.x, y=top.y, z=top.z + 0.16)
        text.scale.z = 0.03
        text.color.r = text.color.g = text.color.b = text.color.a = 1.0
        text.text = label
        self.pub_marker.publish(MarkerArray(markers=[arrow, text]))
        self.draw_on_image(top, image_label)       # cv2.putText не знает кириллицу

    def draw_on_image(self, top, label):
        """Кадр камеры со стрелкой над предметом (проекция точки через TF и camera_info)."""
        import cv2
        img, cam = self.image, self.cam
        if img is None or cam is None or img.encoding not in ('rgb8', 'bgr8'):
            return
        try:
            tf = self.tf_buffer.lookup_transform(img.header.frame_id,
                                                 self.get_parameter('base_frame').value,
                                                 rclpy.time.Time())
        except Exception as e:  # noqa: BLE001
            self.get_logger().warning(f'нет TF для подсказки на картинке: {e}')
            return
        t, q = tf.transform.translation, tf.transform.rotation
        x, y, z, w = q.x, q.y, q.z, q.w
        R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                      [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                      [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])

        def proj(px, py, pz):
            c = R @ np.array([px, py, pz]) + np.array([t.x, t.y, t.z])
            if c[2] <= 0.01:
                return None
            return int(cam.k[0] * c[0] / c[2] + cam.k[2]), int(cam.k[4] * c[1] / c[2] + cam.k[5])

        tip, tail = proj(top.x, top.y, top.z), proj(top.x, top.y, top.z + 0.12)
        arr = np.frombuffer(img.data, np.uint8).reshape(img.height, img.width, 3).copy()
        if tip and tail:
            # зеркально по диагонали: хвост симметрично относительно острия (стрелка идёт сверху
            # справа вниз-влево, а не снизу слева вверх-вправо)
            tail = (2 * tip[0] - tail[0], 2 * tip[1] - tail[1])
            color = (0, 0, 255) if img.encoding == 'bgr8' else (255, 0, 0)      # красный
            cv2.arrowedLine(arr, tail, tip, (255, 255, 255), 14, tipLength=0.4)  # белая обводка
            cv2.arrowedLine(arr, tail, tip, color, 9, tipLength=0.4)              # толстая стрелка
            pos = (min(max(tail[0] - 140, 5), img.width - 330), min(max(tail[1] - 18, 30), img.height - 10))
            cv2.putText(arr, label, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 6)
            cv2.putText(arr, label, pos, cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 3)
        out = Image()
        out.header, out.height, out.width = img.header, img.height, img.width
        out.encoding, out.step, out.data = img.encoding, img.width * 3, arr.tobytes()
        self.pub_image.publish(out)


def main():
    rclpy.init()
    node = PickByName()
    ex = MultiThreadedExecutor(num_threads=4)
    ex.add_node(node)
    try:
        ex.spin()
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
