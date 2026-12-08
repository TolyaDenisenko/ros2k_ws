#!/usr/bin/env python3
"""
cart_nav_gz.launch.py — навигация тележки c2l-v3 (с рукой) в Gazebo: Nav2 +
slam_toolbox (карта по лидару) + OctoMap по передней камере.

Простой вариант на штатных пакетах Kilted (apt: navigation2, nav2_bringup,
slam_toolbox, octomap_server). Стек тележки quasi_ros_c1 (fuse, STVL, свой BT)
подключим позже.

Состав:
  * cart_xarm6_gz.launch.py — тележка+рука, лидар /scan, ToF /range*_pcl,
    передняя камера /front_camera/... (мир worlds/cart_nav.world: комната 9x7 м);
  * мост config/gz_bridge_cart_nav.yaml — TF одометрии (odom -> base_footprint), /imu;
  * slam_toolbox (config/slam_cart.yaml) — карта /map и map -> odom;
  * Nav2 navigation_launch (config/nav2_cart.yaml) — лидар + облако передней
    камеры в costmap; /cmd_vel -> VelocityControl тележки; рука на время езды
    паркуется (arm_parking);
  * octomap_server — 3D-карта по /front_camera/points в кадре map
    (/occupied_cells_vis_array, /octomap_binary);
  * RViz rviz/cart_nav.rviz — цель кнопкой «Nav2 Goal».

Запуск:
  ros2 launch cart_xarm_bringup cart_nav_gz.launch.py
  ros2 launch cart_xarm_bringup cart_nav_gz.launch.py headless:=true use_octomap:=false
Цель без RViz:
  ros2 action send_goal /navigate_to_pose nav2_msgs/action/NavigateToPose \
      "{pose: {header: {frame_id: map}, pose: {position: {x: 2.0, y: 1.5}, orientation: {w: 1.0}}}}"
Сохранить карту:
  ros2 run nav2_map_server map_saver_cli -f ~/cart_map
"""
import os
import tempfile

import yaml

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import (DeclareLaunchArgument, GroupAction, IncludeLaunchDescription,
                            OpaqueFunction, TimerAction)
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import Node, SetParameter
from launch_ros.parameter_descriptions import ParameterValue


def _merge(base, over):
    """Слияние словарей yaml: словари по ключам, остальное заменяется."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def nav2_params_file(share, arm_safety, arm_lock):
    """nav2_cart.yaml как есть; arm_safety — с наложенным nav2_cart_arm_safety.yaml;
    arm_lock — collision_monitor отдаёт скорость замку arm_drive_lock, а не колёсам."""
    base = os.path.join(share, 'config', 'nav2_cart.yaml')
    if not (arm_safety or arm_lock):
        return base
    with open(base) as f:
        params = yaml.safe_load(f)
    if arm_safety:
        with open(os.path.join(share, 'config', 'nav2_cart_arm_safety.yaml')) as f:
            params = _merge(params, yaml.safe_load(f))
    if arm_lock:
        params = _merge(params, {'collision_monitor': {'ros__parameters': {
            'cmd_vel_out_topic': 'cmd_vel_to_lock'}}})
    out = tempfile.NamedTemporaryFile('w', prefix='nav2_cart_arm_safety_', suffix='.yaml',
                                      delete=False)
    yaml.safe_dump(params, out, sort_keys=False)
    out.close()
    return out.name


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    cfg = lambda name: os.path.join(share, 'config', name)  # noqa: E731
    use_rviz = LaunchConfiguration('use_rviz')

    # ---------- 1. Тележка с рукой в мире навигации ----------
    # RViz тележки/MoveIt не открываем — свой RViz навигации ниже.
    # GroupAction (scoped): аргументы include иначе перезаписывают наши
    # LaunchConfiguration — use_rviz:=false выключал и RViz навигации.
    cart = GroupAction([IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(share, 'launch', 'cart_xarm6_gz.launch.py')),
        launch_arguments={
            'arm': LaunchConfiguration('arm'),
            'world': os.path.join(share, 'worlds', 'cart_nav.world'),
            'use_rviz': 'false',
            'use_moveit': LaunchConfiguration('use_moveit'),
            'headless': LaunchConfiguration('headless'),
            'front_camera': 'true',
            'manipulation_nodes': LaunchConfiguration('manipulation_nodes'),
            'vacuum_targets': LaunchConfiguration('vacuum_targets'),
            'sim_brake': LaunchConfiguration('sim_brake'),
            'arm_parked': LaunchConfiguration('arm_parked'),
            'arm_initial_positions': LaunchConfiguration('arm_initial_positions'),
            'gripper_camera_preview': LaunchConfiguration('gripper_camera_preview'),
            'spawn_x': LaunchConfiguration('spawn_x'),
            'spawn_y': LaunchConfiguration('spawn_y'),
            'spawn_yaw': LaunchConfiguration('spawn_yaw'),
        }.items())])

    # ---------- 2. TF одометрии и IMU ----------
    nav_bridge = Node(
        package='ros_gz_bridge', executable='parameter_bridge', name='gz_bridge_cart_nav',
        parameters=[{'config_file': cfg('gz_bridge_cart_nav.yaml'), 'use_sim_time': True}],
        output='screen')

    # ---------- 3. SLAM: карта по лидару, map -> odom ----------
    # slam_toolbox в Kilted — lifecycle-нода. autostart штатного launch шлёт
    # configure/activate событием один раз — при одновременном старте десятков нод activate
    # терялся (нода оставалась inactive, map -> odom не появлялся). Поэтому
    # переходами управляет свой lifecycle_manager (как у Nav2).
    slam = GroupAction([
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('slam_toolbox'), 'launch', 'online_async_launch.py')),
            launch_arguments={'use_sim_time': 'true', 'use_lifecycle_manager': 'true',
                              'slam_params_file': cfg('slam_cart.yaml')}.items()),
        Node(package='nav2_lifecycle_manager', executable='lifecycle_manager',
             name='lifecycle_manager_slam', output='screen',
             parameters=[{'use_sim_time': True, 'autostart': True, 'bond_timeout': 30.0,
                          'node_names': ['slam_toolbox']}]),
    ])

    # ---------- 4. Nav2 ----------
    # bond_timeout: lifecycle_manager из navigation_launch не читает params_file, а
    # штатных 4 с при одновременном старте всей симуляции не хватало — bringup обрывался.
    # arm_safety:=true — ограничения тележки с рукой (config/nav2_cart_arm_safety.yaml
    # поверх nav2_cart.yaml: скорости, ускорения, зоны stop/slowdown); по умолчанию нет.
    def nav2_action(context):
        arm_safety = LaunchConfiguration('arm_safety').perform(context).lower() == 'true'
        arm_lock = LaunchConfiguration('arm_lock').perform(context).lower() == 'true'
        composed = LaunchConfiguration('nav2_composition').perform(context).lower() == 'true'
        params = nav2_params_file(share, arm_safety, arm_lock)
        # navigation_launch.py при композиции только ЗАГРУЖАЕТ узлы в контейнер nav2_container,
        # сам контейнер создаёт bringup_launch.py — у нас его создаём здесь (без него загрузка
        # висела: вероятная причина «LoadComposableNodes подвисал» в 2026-10)
        container = [Node(
            package='rclcpp_components', executable='component_container_isolated',
            name='nav2_container', output='screen',
            parameters=[params, {'use_sim_time': True, 'autostart': True, 'bond_timeout': 30.0}])
        ] if composed else []
        return container + [GroupAction([SetParameter('bond_timeout', 30.0), IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(
                get_package_share_directory('nav2_bringup'), 'launch', 'navigation_launch.py')),
            launch_arguments={
                'use_sim_time': 'true',
                'params_file': params,
                'autostart': 'true',
                # по умолчанию без композиции: с ней LoadComposableNodes подвисал на 2-м компоненте
                # (2026-10). nav2_composition:=true — все узлы Nav2 в одном процессе: меньше
                # участников DDS (каждый живой процесс ест 30–50 % ядра на обнаружение).
                'use_composition': 'True' if composed else 'False',
            }.items())])]
    nav2 = OpaqueFunction(function=nav2_action)

    # ---------- 5. OctoMap по передней камере ----------
    octomap = Node(
        package='octomap_server', executable='octomap_server_node', name='octomap_server',
        parameters=[{'use_sim_time': True,
                     'frame_id': 'map', 'base_frame_id': 'base_footprint',
                     'resolution': 0.05,
                     'sensor_model.max_range': 3.0,
                     # пол и потолок комнаты не нужны
                     'point_cloud_min_z': 0.05, 'point_cloud_max_z': 1.6,
                     'occupancy_min_z': 0.05, 'occupancy_max_z': 1.6}],
        remappings=[('cloud_in', '/front_camera/points')],
        condition=IfCondition(LaunchConfiguration('use_octomap')),
        output='screen')

    # ---------- 6. Страж запуска ----------
    # Гонка при старте иногда оставляет slam_toolbox inactive или обрывает bringup Nav2 (bt_navigator
    # не находит action-серверы). Страж проверяет менеджеры и повторяет RESET + STARTUP.
    watchdog = Node(
        package='cart_xarm_bringup', executable='nav_bringup_watchdog.py',
        name='nav_bringup_watchdog', output='screen',
        parameters=[{'use_sim_time': False}])

    rviz = Node(
        package='rviz2', executable='rviz2', name='rviz2_nav',
        arguments=['-d', os.path.join(share, 'rviz', 'cart_nav.rviz')],
        parameters=[{'use_sim_time': True}],
        condition=IfCondition(use_rviz), output='screen')

    # Метка ArUco на торце стола (worlds/cart_nav.world, tools/gen_aruco_marker.py) — для парковки.
    # Время из меток кадра, use_sim_time не нужен (иначе rclpy-нода зря ест процессор на /clock).
    aruco = Node(
        package='cart_xarm_bringup', executable='aruco_detector.py', name='aruco_detector',
        output='screen', condition=IfCondition(LaunchConfiguration('aruco')))
    # Команда «паркуйся»: /park, /park_command, /park/status (docs/NAV.md §8б). Без use_sim_time.
    parking = Node(
        package='cart_xarm_bringup', executable='table_parking.py', name='table_parking',
        output='screen', parameters=[{'use_sim_time': False}],
        condition=IfCondition(PythonExpression(["'", LaunchConfiguration('parking'), "' == 'true' and '",
                                                LaunchConfiguration('aruco'), "' == 'true'"])))

    # ---------- 7. Замок езды: тележка едет, только когда рука в позе для езды ----------
    # Поза для езды = arm_initial_positions этого launch. Без use_sim_time: узлу хватает
    # времени прихода сообщений (rclpy со временем симуляции — ~9% ядра на /clock).
    arm_lock = Node(
        package='cart_xarm_bringup', executable='arm_drive_lock.py', name='arm_drive_lock',
        parameters=[{'drive_pose': LaunchConfiguration('arm_initial_positions'),
                     'cmd_vel_in': '/cmd_vel_to_lock', 'cmd_vel_out': '/cmd_vel',
                     # тормоз /cart_brake ещё и «приваривает» тележку к миру (только симуляция)
                     'sim_brake': ParameterValue(LaunchConfiguration('sim_brake'), value_type=bool)}],
        output='screen', condition=IfCondition(LaunchConfiguration('arm_lock')))

    return LaunchDescription([
        DeclareLaunchArgument('use_rviz', default_value='true'),
        DeclareLaunchArgument(
            'use_moveit', default_value='false',
            description='MoveIt для руки (тяжело; для езды не нужен)'),
        DeclareLaunchArgument('headless', default_value='false'),
        DeclareLaunchArgument('use_octomap', default_value='true'),
        DeclareLaunchArgument(
            'arm_initial_positions', default_value='1.5708 0.06 -0.48 0 0.47 0',
            description='поза руки на время езды (joint1..6, рад): перевёрнутая U поперёк тележки на стороне '
                        'ручки, присоска в 1.4 см над верхней плитой (x 0.11, y +0.22, пик 1.50 м)'),
        DeclareLaunchArgument(
            'arm_parked', default_value='true',
            description='рука запаркована (тормоз) с самого старта и не включается, пока нет '
                        'запроса: ros2 service call /arm_parking/set std_srvs/srv/SetBool "{data: false}"'),
        DeclareLaunchArgument(
            'manipulation_nodes', default_value='false',
            description='ноды захвата (вакуум, сцена, grasp_analyzer, облако камеры '
                        'гриппера): при езде рука ничего не держит — выключены'),
        DeclareLaunchArgument(
            'gripper_camera_preview', default_value='true',
            description='камера гриппера 640x400 — при езде она не нужна, экономим GPU/CPU'),
        DeclareLaunchArgument(
            'arm', default_value='false',
            description='рука на тележке: false (по умолчанию) — лёгкая симуляция без руки, для езды и '
                        'парковки; true — с рукой (поза arm_initial_positions, тормоз arm_parked)'),
        DeclareLaunchArgument(
            'aruco', default_value='true',
            description='aruco_detector: метка ArUco на торце стола (парковка) по передней камере, '
                        '/aruco/marker_pose, /detected_dock_pose'),
        DeclareLaunchArgument(
            'arm_safety', default_value='false',
            description='ограничения тележки с рукой (docs/REAL_ROBOT.md): скорость 0.3 м/с, '
                        'ускорение 0.5 м/с², зоны stop/slowdown в collision_monitor '
                        '(config/nav2_cart_arm_safety.yaml поверх nav2_cart.yaml)'),
        DeclareLaunchArgument(
            'arm_lock', default_value='false',
            description='замок езды arm_drive_lock (docs/REAL_ROBOT.md): команды скорости идут '
                        'collision_monitor -> /cmd_vel_to_lock -> замок -> /cmd_vel и доходят до '
                        'колёс, только когда рука в позе для езды (arm_initial_positions). Нужен arm:=true: '
                        'без руки замок закрыт всегда'),
        DeclareLaunchArgument(
            'parking', default_value='true',
            description='table_parking: команда «паркуйся» (/park) — встать у стола боком, правым бортом '
                        '(нужен aruco:=true)'),
        DeclareLaunchArgument(
            'vacuum_targets', default_value='auto',
            description='передаётся в cart_xarm6_gz: модели для вакуума (auto — как раньше)'),
        DeclareLaunchArgument(
            'sim_brake', default_value='false',
            description='тормоз колёс (/cart_brake) в симуляции «приваривает» тележку к миру: без него '
                        'тележка скользит, пока работает рука (docs/CART_DRIFT_REPORT.md); нужен arm_lock'),
        DeclareLaunchArgument(
            'nav2_composition', default_value='false',
            description='true — Nav2 одним процессом (component_container): меньше нагрузка DDS'),
        DeclareLaunchArgument('spawn_x', default_value='-2.0'),
        DeclareLaunchArgument('spawn_y', default_value='0.0'),
        DeclareLaunchArgument('spawn_yaw', default_value='0.0'),
        cart,
        arm_lock,
        TimerAction(period=10.0, actions=[aruco]),
        # после спавна тележки (cart_xarm6_gz: спавн через 4 с)
        TimerAction(period=6.0, actions=[nav_bridge]),
        TimerAction(period=10.0, actions=[slam, octomap, rviz]),
        # Nav2 ждёт map -> base_footprint: после первой карты slam_toolbox
        TimerAction(period=30.0, actions=[nav2, watchdog, parking]),
    ])
