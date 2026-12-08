#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cart_pick_stack.launch.py — всё для работы рукой НА ТЕЛЕЖКЕ (сценарий cart_pick_gz,
docs/CART_PICK_DEMO.md). Его запускает и останавливает mode_manager.py в режиме «работа рукой»:

  * manipulation.launch.py — MoveIt, облако камеры руки (без моста: его держит симуляция, без
    вакуума: свой вакуум у cart_pick_gz работает всё время, без grasp_analyzer);
  * object_perception — /objects и /detect_objects; стол ищется у table_height (меняет демо:
    стол A ~0.011, плита тележки 0.0), основание руки не считается предметом (exclude_base_radius);
  * scene_manager — сцена MoveIt и зоны config/place_zones_cart.yaml (плита тележки, поля стола B);
  * pick_place_server — action /pick_place; поза наблюдения observe_pose меняется демо под стол;
  * pick_by_name — команды текстом /pick_command: «посмотри», «куб 2», «возьми всё» (docs/CART_PICK_DEMO.md §8);
  * survey:=true — openvino_detector (своя модель v5) и survey_objects: осмотр под 45°, класс голосованием (§10).

Значения по умолчанию — для стола A при стоянке (table_parking side 1, along 0.3).
"""
import os

from ament_index_python.packages import get_package_prefix, get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess, IncludeLaunchDescription, TimerAction
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    zones = os.path.join(get_package_share_directory('xarm_grasping'), 'config', 'place_zones_cart.yaml')
    # moveit:=false — MoveIt и облако камеры уже работают (cart_pick_gz держит их всё время: только что
    # запущенный move_group под нагрузкой становился доступен клиентам /move_action лишь через минуты)
    manip = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'manipulation.launch.py')),
        launch_arguments={'use_moveit': 'true', 'camera_bridge': 'false', 'vacuum': 'false',
                          'grasp_analyzer': 'false',
                          'camera_model': LaunchConfiguration('camera_model')}.items(),
        condition=IfCondition(LaunchConfiguration('moveit')))
    perception = Node(
        package='xarm_grasping', executable='object_perception.py', name='object_perception',
        parameters=[{'use_sim_time': True, 'base_frame': 'link_base',
                     'table_height': 0.011,          # стол A над плитой тележки
                     'exclude_base_radius': 0.16,    # основание руки и первое звено
                     'min_object_height': 0.045,     # не предмет: стол B (+1.1 см) и бортики плиты (3.2 см)
                     'period': 0.0,                  # только по запросу (/detect_objects): экономия
                     # класс по картинке — от детектора (если survey:=true он запущен)
                     'detections_topic': PythonExpression(
                         ["'/detections' if '", LaunchConfiguration('survey'), "' == 'true' else ''"])}],
        output='screen')
    scene = Node(
        package='xarm_grasping', executable='scene_manager.py', name='scene_manager',
        parameters=[{'use_sim_time': True, 'base_frame': 'link_base', 'zones_file': zones,
                     # «стол» для MoveIt: стол A/B и плита тележки — почти на одной высоте (1 см),
                     # поэтому одна плоскость под всей рабочей областью (x -0.3…0.75, y -0.85…0.35)
                     'table_center': [0.22, -0.25], 'table_size': [1.05, 1.2],
                     # груз на плите тележки помнить, даже когда камера его не видит
                     'keep_zones': ['cart_plate']}],
        output='screen')
    pick_place = Node(
        package='xarm_grasping', executable='pick_place_server.py', name='pick_place_server',
        parameters=[{'use_sim_time': True,
                     'observe_pose': [0.12, -0.22, 0.42],   # над столом A; видна и ближняя половина плиты
                     'place_drop': 0.02,                    # поверхности 0 / 0.011 — с запасом
                     # геометрию для захвата — НЕ из осмотра (/objects_refined): он строился по взгляду,
                     # снятому сразу после движения руки, и центр уходил на 25–30 мм (2026-12-02);
                     # центр — из своего распознавания + прицельного взгляда, от осмотра нужен только класс
                     'use_refined': False,
                     # прицельный взгляд: камера прямо над предметом перед захватом — присоска в центр
                     'aim': ParameterValue(LaunchConfiguration('aim'), value_type=bool)}],
        output='screen')
    # Команды текстом (/pick_command): «посмотри», «список», «куб 2», «возьми всё», «выгрузи», «стоп».
    # Перед каждой командой рука встаёт в позу наблюдения и распознаёт заново (look_before); кладёт
    # на плиту тележки (zone cart_plate). «Посмотри», «возьми всё», «куб 2» сначала осматривают стол
    # под 45° (survey_before_pick = survey).
    # Нейросеть-детектор (OpenVINO, своя модель v5: куб, параллелепипед, пластина, цилиндр) — нужен
    # осмотру под 45° (голосование по классу). Отдельное окружение Python — запускается его интерпретатором.
    detector = ExecuteProcess(
        cmd=[os.path.expanduser('~/.venvs/openvino/bin/python'),
             os.path.join(get_package_prefix('xarm_grasping'), 'lib', 'xarm_grasping', 'openvino_detector.py'),
             '--ros-args', '--params-file',
             os.path.join(get_package_share_directory('xarm_grasping'), 'config', 'openvino_detector.yaml'),
             '-p', ['model_path:=', LaunchConfiguration('detector_model')],
             '-p', 'device:=CPU', '-p', 'conf:=0.2', '-p', 'num_threads:=2'],
        output='screen', condition=IfCondition(LaunchConfiguration('survey')))
    # Осмотр под 45° (/survey_objects): камера по дуге вокруг предметов стола, класс — голосованием
    # нейросети по ракурсам (/objects_refined). Центр — не отсюда: его уточняет прицельный взгляд
    # pick_place_server (aim) — точнее объединения облаков с наклонных ракурсов (docs/CART_PICK_DEMO.md §10).
    survey = Node(
        package='xarm_grasping', executable='survey_objects.py', name='survey_objects',
        parameters=[{'observe_pose': [0.12, -0.22, 0.42], 'table_area': [-0.25, 0.45, -0.65, -0.24],
                     'geometry': 'top'}],
        output='screen', condition=IfCondition(LaunchConfiguration('survey')))
    pick_by_name = Node(
        package='xarm_grasping', executable='pick_by_name.py', name='pick_by_name',
        parameters=[{'survey_before_pick': ParameterValue(LaunchConfiguration('survey'), value_type=bool),
                     'look_before': True,
                     'observe_pose': LaunchConfiguration('observe_pose'),
                     'zone': LaunchConfiguration('zone'),
                     # только предметы на столе, у кромки которого стоим (не груз на плите тележки)
                     'table_area': LaunchConfiguration('table_area'),
                     # «выгрузи»: с плиты тележки на поля стола (зоны config/place_zones_cart.yaml —
                     # для стоянки у стола B). Поза наблюдения видит И плиту, И поля: иначе второй предмет
                     # ставился на первый (поле не видно — поставленный «пропадал» из сцены)
                     'unload_observe_pose': [0.16, -0.14, 0.42],
                     'unload_area': [0.25, 0.60, -0.12, 0.30],
                     'unload_zone_cylinder': 'table_b_cylinders',
                     'unload_zone_box': 'table_b_boxes',
                     'unload_table_height': 0.0,       # «стол» при выгрузке — плита тележки
                     'load_table_height': 0.011}],     # обычный — стол (на 1.1 см выше плиты)
        output='screen')
    return LaunchDescription([
        DeclareLaunchArgument('camera_model', default_value='gemini335le'),
        DeclareLaunchArgument('moveit', default_value='true',
                              description='запустить MoveIt и облако камеры (manipulation.launch.py); '
                                          'false — они уже работают'),
        manip,
        # узлы захвата — когда поднимется MoveIt (им нужен /move_action и сцена)
        DeclareLaunchArgument('observe_pose', default_value='[0.12, -0.22, 0.42]',
                              description='поза наблюдения для команд /pick_command (link_base)'),
        DeclareLaunchArgument('table_area', default_value='[-0.25, 0.45, -0.65, -0.24]',
                              description='[x0, x1, y0, y1] link_base: предметы стола для /pick_command '
                                          '(стол — справа от тележки; плита тележки — y > -0.2)'),
        DeclareLaunchArgument('survey', default_value='true',
                              description='осмотр под 45° с нейросетью перед «посмотри» / «возьми всё» / «куб 2» '
                                          '(детектор OpenVINO ~1 ядро; false — без него)'),
        DeclareLaunchArgument('detector_model',
                              default_value='~/.local/share/quasi/models/sim_shapes_v5/model_fp16.xml'),
        DeclareLaunchArgument('aim', default_value='true',
                              description='прицельный взгляд над предметом перед захватом (pick_place_server)'),
        DeclareLaunchArgument('zone', default_value='cart_plate',
                              description='куда ставить по командам /pick_command'),
        TimerAction(period=3.0, actions=[perception, scene, pick_place, pick_by_name, detector, survey]),
    ])
