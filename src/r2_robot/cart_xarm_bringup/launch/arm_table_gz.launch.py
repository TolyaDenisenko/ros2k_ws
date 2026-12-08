#!/usr/bin/env python3
"""
arm_table_gz.launch.py — рука xArm6 на столе (без тележки): отладка захвата
вакуумной присоской и обучение, без подъезда тележки.

Та же сборка руки, что на тележке (arm_on_table.urdf.xacro -> cart-arm.xacro):
присоска, камера гриппера Orbbec (/gripper_camera/...), вакуум DetachableJoint
на каждый объект из vacuum_targets. Мир: worlds/arm_table.world (стол, верх
z=0.75; 7 предметов из config/arm_table_objects.yaml в 0.25–0.55 м перед базой).

Вакуум (vacuum_gripper_sim):
  кнопка в RViz — кубик у присоски (инструмент Interact): клик вкл/выкл;
  ros2 topic pub --once /vacuum_gripper/cmd std_msgs/msg/Bool "{data: true}"
  ros2 service call /vacuum_gripper/set std_srvs/srv/SetBool "{data: true}"
  состояние: /vacuum_gripper/state, /vacuum_gripper/held, /vacuum_gripper/status
  можно ли брать: /vacuum_gripper/ready (Bool), /vacuum_gripper/contact (JSON),
  подсветка цели в RViz: /vacuum_gripper/markers; кнопка — светофор

Что на столе и куда ставить (docs/PICK_PLACE.md):
  ros2 topic echo /objects                      # объекты: класс, форма, поза
  ros2 action send_goal /pick_place xarm_grasping_msgs/action/PickPlace \
      "{object_id: cube_0}" --feedback      # взять и поставить в зону

Запуск:
  ros2 launch cart_xarm_bringup arm_table_gz.launch.py
  ros2 launch cart_xarm_bringup arm_table_gz.launch.py headless:=true use_moveit:=false
"""
import os

import yaml

from ament_index_python.packages import get_package_prefix, get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, ExecuteProcess, IncludeLaunchDescription,
                            TimerAction)
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import (Command, FindExecutable, LaunchConfiguration,
                                  PathJoinSubstitution, PythonExpression)
from launch_ros.actions import ComposableNodeContainer, Node, SetParameter
from launch_ros.descriptions import ComposableNode
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare

# Верх столешницы в мире Gazebo = высота спавна базы руки (arm_table.world)
TABLE_TOP_Z = '0.75'
# Объекты для присоски: config/arm_table_objects.yaml (единый список; мир и мост
# генерирует tools/gen_arm_table_scene.py). (имя, форма, размер X Y Z — у
# цилиндра описанный бокс 2r 2r h)
def load_objects():
    path = os.path.join(get_package_share_directory('cart_xarm_bringup'),
                        'config', 'arm_table_objects.yaml')
    with open(path) as f:
        objs = yaml.safe_load(f)['objects']
    return [(o['name'], 'box' if o['shape'] == 'pyramid' else o['shape'],   # пирамида в RViz — габаритный бокс
             list(o['size']) if o['shape'] in ('box', 'pyramid')
             else [2 * o['size'][0], 2 * o['size'][0], o['size'][1]]) for o in objs]


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    OBJECTS = load_objects()
    use_moveit = LaunchConfiguration('use_moveit')
    use_rviz = LaunchConfiguration('use_rviz')
    names = [o[0] for o in OBJECTS]
    sizes = [v for o in OBJECTS for v in o[2]]

    # ---------- 1. URDF руки на столе ----------
    robot_description = {'robot_description': ParameterValue(Command([
        FindExecutable(name='xacro'), ' ',
        os.path.join(get_package_share_directory('quasi_cart_description'),
                     'urdf', 'arm_on_table.urdf.xacro'),
        ' use_sim:=true',
        ' camera_model:=gemini335le',
        ' gripper_camera_preview:=', LaunchConfiguration('gripper_camera_preview'),
        ' vacuum_targets:="', ' '.join(names), '"',
        ' xarm_initial_positions:="', LaunchConfiguration('arm_initial_positions'), '"',
    ]), value_type=str)}

    # ---------- 2. Gazebo ----------
    gz_sim = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([PathJoinSubstitution([
            FindPackageShare('ros_gz_sim'), 'launch', 'gz_sim.launch.py'])]),
        launch_arguments={
            'gz_args': [PythonExpression(
                ["'-r -v 3 -s --headless-rendering ' if '",
                 LaunchConfiguration('headless'), "' == 'true' else '-r -v 3 '"]),
                os.path.join(share, 'worlds', 'arm_table.world')],
            'on_exit_shutdown': 'true',
        }.items())

    # ---------- 3. robot_state_publisher и спавн (база на столешнице) ----------
    rsp = Node(
        package='robot_state_publisher', executable='robot_state_publisher',
        parameters=[robot_description, {'use_sim_time': True}], output='screen')
    spawn_robot = Node(
        package='ros_gz_sim', executable='create',
        arguments=['-name', 'xarm6_table', '-topic', 'robot_description',
                   '-x', '0', '-y', '0', '-z', TABLE_TOP_Z],
        parameters=[{'use_sim_time': True}], output='screen')

    # ---------- 4. Мосты: clock, вакуум, позы; камера гриппера ----------
    bridge_cfg = lambda name: os.path.join(share, 'config', name)  # noqa: E731
    gz_bridge = Node(
        package='ros_gz_bridge', executable='parameter_bridge', name='gz_bridge',
        parameters=[{'config_file': bridge_cfg('gz_bridge_arm_table.yaml'),
                     'use_sim_time': True}], output='screen')
    # Прореживание часов: /clock_gz (1000 Гц, каждый шаг физики) -> /clock 200 Гц.
    # Самый частый таймер у нод — 50 Гц (collision_monitor), запаса хватает.
    # Физику и ros2_control (живёт внутри gz) это не касается. Сама нода —
    # на wall time: её use_sim_time ждал бы /clock, который она же публикует
    # (явный False перекрывает глобальный SetParameter(use_sim_time) этого launch).
    clock_throttle = Node(
        package='topic_tools', executable='throttle', name='clock_throttle',
        arguments=['messages', '/clock_gz', '200.0', '/clock'],
        parameters=[{'use_sim_time': False}],
        output='screen',
    )
    gz_bridge_camera = Node(
        package='ros_gz_bridge', executable='parameter_bridge',
        name='gz_bridge_gripper_camera',
        parameters=[{'config_file': bridge_cfg('gz_bridge_gripper_camera.yaml'),
                     'use_sim_time': True}], output='screen')
    camera_points = ComposableNodeContainer(
        name='gripper_camera_proc', namespace='',
        package='rclcpp_components', executable='component_container_mt',
        composable_node_descriptions=[ComposableNode(
            package='depth_image_proc',
            plugin='depth_image_proc::PointCloudXyzrgbNode',
            name='gripper_camera_points',
            remappings=[
                ('rgb/image_rect_color', '/gripper_camera/color/image_raw'),
                ('rgb/camera_info', '/gripper_camera/color/camera_info'),
                ('depth_registered/image_rect', '/gripper_camera/aligned_depth/image_raw'),
                ('points', '/gripper_camera/points'),
            ],
            parameters=[{'use_sim_time': True, 'queue_size': 5}],
        )], output='screen')

    # ---------- 5. Контроллеры руки ----------
    spawners = [Node(
        package='controller_manager', executable='spawner',
        arguments=[c, '--controller-manager', '/controller_manager'],
        parameters=[{'use_sim_time': True}], output='screen')
        for c in ('joint_state_broadcaster', 'xarm6_traj_controller')]

    # ---------- 6. Вакуум, кнопка RViz, сцена, анализатор ----------
    # Корень модели — link «world» URDF (= link_base), его поза в gz = точка спавна.
    vacuum_sim = Node(
        package='xarm_grasping', executable='vacuum_gripper_sim.py',
        name='vacuum_gripper_sim',
        # если всё же завершится — перезапустить (кнопка RViz без неё не работает)
        respawn=True, respawn_delay=2.0,
        parameters=[{'use_sim_time': True, 'robot_model_name': 'xarm6_table',
                     'root_frame': 'world', 'object_names': names,
                     'object_sizes': sizes,
                     'object_shapes': [o[1] for o in OBJECTS]}], output='screen')
    vacuum_button = Node(
        package='xarm_grasping', executable='vacuum_rviz_button.py',
        name='vacuum_rviz_button', parameters=[{'use_sim_time': True}], output='screen')
    scene_markers = Node(
        package='xarm_grasping', executable='scene_markers.py', name='scene_markers',
        parameters=[{'use_sim_time': True, 'robot_model_name': 'xarm6_table',
                     'root_frame': 'world', 'object_names': names,
                     'object_shapes': [o[1] for o in OBJECTS], 'object_sizes': sizes,
                     'static_cylinder': False,
                     # центр столешницы в мире gz (arm_table.world)
                     'table_pose': [0.3, 0.0, 0.725], 'table_size': [1.0, 1.2, 0.05]}],
        output='screen')
    # base_frame = link_base: верх стола z=0 (база стоит на столешнице)
    grasp_analyzer = Node(
        package='xarm_grasping', executable='grasp_analyzer.py', name='grasp_analyzer',
        parameters=[{'use_sim_time': True,
                     'color_topic': '/gripper_camera/color/image_raw',
                     'points_topic': '/gripper_camera/points',
                     'camera_frame': 'gripper_camera_color_optical_frame',
                     'base_frame': 'link_base', 'analyze_period': 2.0,
                     'table_height': 0.0, 'block_x': 0.35, 'block_y': -0.20}],
        output='screen')

    # ---------- 6b. Что на столе и куда ставить: восприятие, сцена MoveIt, pick&place ----
    # object_perception: /objects (класс, форма, поза), action /detect_objects;
    # scene_manager: Planning Scene + зоны (config/place_zones.yaml), /find_place_pose;
    # pick_place_server: action /pick_place (нужен MoveIt: use_moveit:=true).
    object_perception = Node(
        package='xarm_grasping', executable='object_perception.py', name='object_perception',
        parameters=[{'use_sim_time': True, 'base_frame': 'link_base', 'table_height': 0.0,
                     # 0 — распознавать только по запросу; сбор датасета ставит 0: иначе сцена MoveIt
                     # копит предметы на старых местах (сборщик их переставляет) и рука «застревает»
                     'period': ParameterValue(LaunchConfiguration('perception_period'), value_type=float),
                     # класс по картинке — только если запущен детектор
                     'detections_topic': PythonExpression(
                         ["'/detections' if '", LaunchConfiguration('detector'),
                          "' in ('true', 'stub') else ''"])}],
        output='screen')
    # Детектор классов на OpenVINO (docs/RECOGNITION_OPENVINO.md): отдельное окружение Python с
    # openvino (pip install openvino), поэтому запускается его интерпретатором, а не Node.
    openvino_python = os.path.expanduser('~/.venvs/openvino/bin/python')
    detector = ExecuteProcess(
        cmd=[openvino_python,
             os.path.join(get_package_prefix('xarm_grasping'), 'lib', 'xarm_grasping',
                          'openvino_detector.py'),
             '--ros-args', '--params-file',
             os.path.join(get_package_share_directory('xarm_grasping'), 'config',
                          'openvino_detector.yaml'),
             # модель и устройство можно сменить аргументами launch (иначе — из yaml)
             '-p', ['model_path:=', LaunchConfiguration('detector_model')],
             '-p', ['device:=', LaunchConfiguration('detector_device')],
             '-p', ['conf:=', LaunchConfiguration('detector_conf')]],
        output='screen', condition=IfCondition(PythonExpression(
            ["'", LaunchConfiguration('detector'), "' == 'true'"])))
    scene_manager = Node(
        package='xarm_grasping', executable='scene_manager.py', name='scene_manager',
        parameters=[{'use_sim_time': True, 'base_frame': 'link_base',
                     'table_center': [0.3, 0.0], 'table_size': [1.0, 1.2]}],
        output='screen')
    pick_place = Node(
        package='xarm_grasping', executable='pick_place_server.py', name='pick_place_server',
        parameters=[{'use_sim_time': True}], output='screen',
        condition=IfCondition(use_moveit))
    # pick_by_name: «возьми куб 1» (топик /pick_command, ответы /pick_status); время симуляции
    # не нужно (нет таймеров, TF — последний), поэтому use_sim_time не включаем
    pick_by_name = Node(
        package='xarm_grasping', executable='pick_by_name.py', name='pick_by_name',
        output='screen', condition=IfCondition(use_moveit))
    # survey_objects: осмотр стола с разных сторон под 45° и голосование нейросети (сервис
    # /survey_objects, результат /objects_refined); pick_by_name вызывает его перед взятием
    survey = Node(
        package='xarm_grasping', executable='survey_objects.py', name='survey_objects',
        output='screen', condition=IfCondition(use_moveit))

    # ---------- 7. RViz / MoveIt ----------
    # Конфиги RViz общие с тележкой (Fixed Frame base_link есть и здесь;
    # дисплеи тележки просто пустые).
    rviz = Node(
        package='rviz2', executable='rviz2', name='rviz2',
        arguments=['-d', os.path.join(share, 'rviz', 'cart_xarm.rviz')],
        parameters=[{'use_sim_time': True}], output='screen',
        condition=IfCondition(PythonExpression(
            ["'", use_rviz, "' == 'true' and '", use_moveit, "' != 'true'"])))
    moveit = IncludeLaunchDescription(
        PythonLaunchDescriptionSource([PathJoinSubstitution([
            FindPackageShare('xarm_moveit_config'), 'launch',
            '_robot_moveit_common.launch.py'])]),
        launch_arguments={
            'robot_type': 'xarm', 'dof': '6', 'add_gripper': 'false',
            'add_vacuum_gripper': 'true', 'prefix': '', 'hw_ns': 'xarm',
            # камера гриппера в модели MoveIt: планировщик учитывает её корпус
            'add_gripper_camera': 'true', 'gripper_camera_model': 'gemini335le',
            'ros2_control_plugin': 'gz_ros2_control/GazeboSimSystem',
            'use_sim_time': 'true',
            # world -> link_base уже в URDF (тождественно) — второй издатель не нужен
            'publish_attach_tf': 'false',
            'use_rviz': use_rviz,
            'rviz_config': os.path.join(share, 'rviz', 'cart_xarm_moveit.rviz'),
            'controllers_name': 'fake_controllers',
            'moveit_controller_manager_key': 'moveit_simple_controller_manager',
            'moveit_controller_manager_value':
                'moveit_simple_controller_manager/MoveItSimpleControllerManager',
        }.items(),
        condition=IfCondition(use_moveit))

    return LaunchDescription([
        SetParameter('use_sim_time', True),
        DeclareLaunchArgument(
            'detector', default_value='false',
            description='класс объекта по картинке: false — выключено; true — запустить '
                        'openvino_detector (нужны ~/.venvs/openvino и модель, см. '
                        'docs/RECOGNITION_OPENVINO.md); stub — детектор не запускать, но '
                        'object_perception слушает /detections (для tools/stub_detections.py)'),
        DeclareLaunchArgument(
            'detector_model', default_value='~/.local/share/quasi/models/yolox/yolox_tiny.onnx',
            description='файл модели детектора (ONNX или OpenVINO IR .xml); рядом может лежать '
                        '<имя>.meta.json (тип, классы, якоря). Своя модель: '
                        '~/.local/share/quasi/models/sim_shapes_v3/model_fp16.xml'),
        DeclareLaunchArgument(
            'detector_device', default_value='CPU',
            description='устройство OpenVINO: CPU | GPU | NPU | AUTO (на этом ПК — CPU, GPU = NVIDIA и медленнее)'),
        DeclareLaunchArgument(
            'detector_conf', default_value='0.4',
            description='порог уверенности детектора 0..1; для своей модели SSDlite — 0.2 (docs/MODEL_TRAINING.md)'),
        DeclareLaunchArgument('use_moveit', default_value='true'),
        DeclareLaunchArgument('use_rviz', default_value='true'),
        DeclareLaunchArgument(
            'headless', default_value='false',
            description='true — Gazebo без GUI (сервер + рендер без окна)'),
        DeclareLaunchArgument(
            'gripper_camera_preview', default_value='false',
            description='true — камера гриппера 640x400 вместо 1280x800'),
        # Старт = поза наблюдения pick_place_server (присоска вниз в (0.30, 0, 0.40)
        # над столом, камера ~0.47 м — видны все объекты и обе зоны; IK из
        # arm_goto_tcp.solve_ik). Объекты распознаются сразу после запуска.
        DeclareLaunchArgument(
            'perception_period', default_value='1.0',
            description='период object_perception, с; 0 — только по запросу (для capture_dataset.py)'),
        DeclareLaunchArgument(
            'arm_initial_positions', default_value='0 -0.596 -1.013 0 1.609 0',
            description='Начальные углы joint1..joint6 (рад) через пробел'),
        gz_sim, rsp, gz_bridge, clock_throttle, gz_bridge_camera, camera_points,
        TimerAction(period=3.0, actions=[spawn_robot]),
        TimerAction(period=6.0, actions=spawners),
        TimerAction(period=8.0, actions=[vacuum_sim, vacuum_button, scene_markers]),
        TimerAction(period=10.0, actions=[grasp_analyzer, object_perception, scene_manager, detector]),
        TimerAction(period=16.0, actions=[pick_place, pick_by_name, survey]),
        TimerAction(period=10.0, actions=[rviz]),
        TimerAction(period=12.0, actions=[moveit]),
    ])
