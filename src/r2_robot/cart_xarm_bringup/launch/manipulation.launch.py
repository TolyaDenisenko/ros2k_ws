#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
manipulation.launch.py — всё, что нужно руке на тележке ДЛЯ РАБОТЫ (не для езды). Отдельный файл,
чтобы эти процессы можно было запускать и останавливать на ходу, не трогая симуляцию:

  * мост камеры руки gz -> ROS (/gripper_camera/... или /camera/... для d435i) и облако
    /gripper_camera/points (depth_image_proc);
  * вакуум vacuum_gripper_sim (/vacuum_gripper/set) и кнопка вакуума в RViz;
  * scene_markers (истинная сцена Gazebo в RViz), grasp_analyzer;
  * MoveIt (move_group, use_moveit:=true) и кадр world для него.

Кто запускает:
  * mode_manager.py — при переходе в режим «работа рукой» и останавливает при «езде»
    (cart_modes_gz.launch.py, docs/CART_MODES.md);
  * вручную: ros2 launch cart_xarm_bringup manipulation.launch.py use_moveit:=true

Чего здесь НЕТ (живёт всё время, пока есть рука): контроллеры руки, тормоз arm_parking, мост
gz_bridge (часы, /vacuum/<объект>/{attach,detach}), robot_state_publisher. Без контроллера,
который держит руку, она падает под своим весом — его не выключаем никогда.

Аргументы: camera_model (gemini335le | d435i), use_moveit (false), moveit_rviz (false),
grasp_analyzer (true). Вакуум берёт модель pick_box (как vacuum_targets модели).
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, TimerAction
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import ComposableNodeContainer, Node, SetParameter
from launch_ros.descriptions import ComposableNode


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    bridge_cfg = lambda name: os.path.join(share, 'config', name)  # noqa: E731
    camera_model = LaunchConfiguration('camera_model')
    use_moveit = LaunchConfiguration('use_moveit')
    is_orbbec = IfCondition(PythonExpression(["'", camera_model, "' != 'd435i'"]))
    # мост камеры: cart_xarm6_gz.launch.py держит его включённым, пока есть рука, — тогда camera_bridge:=false
    bridge = LaunchConfiguration('camera_bridge')
    bridge_orbbec = IfCondition(PythonExpression(["'", camera_model, "' != 'd435i' and '", bridge, "' == 'true'"]))
    bridge_d435i = IfCondition(PythonExpression(["'", camera_model, "' == 'd435i' and '", bridge, "' == 'true'"]))

    # ---------- Камера руки ----------
    # Orbbec -> /gripper_camera/{color,aligned_depth}/...; D435i -> /camera/...
    gz_bridge_orbbec = Node(
        package='ros_gz_bridge', executable='parameter_bridge', name='gz_bridge_gripper_camera',
        parameters=[{'config_file': bridge_cfg('gz_bridge_gripper_camera.yaml'), 'use_sim_time': True}],
        output='screen', condition=bridge_orbbec)
    gz_bridge_d435i = Node(
        package='ros_gz_bridge', executable='parameter_bridge', name='gz_bridge_d435i',
        parameters=[{'config_file': bridge_cfg('gz_bridge_d435i.yaml'), 'use_sim_time': True}],
        output='screen', condition=bridge_d435i)
    # Облако из цвета + выровненной глубины (как на железе строит драйвер камеры).
    camera_points = ComposableNodeContainer(
        name='gripper_camera_proc', namespace='',
        package='rclcpp_components', executable='component_container_mt',
        composable_node_descriptions=[ComposableNode(
            package='depth_image_proc', plugin='depth_image_proc::PointCloudXyzrgbNode',
            name='gripper_camera_points',
            remappings=[
                ('rgb/image_rect_color', '/gripper_camera/color/image_raw'),
                ('rgb/camera_info', '/gripper_camera/color/camera_info'),
                ('depth_registered/image_rect', '/gripper_camera/aligned_depth/image_raw'),
                ('points', '/gripper_camera/points'),
            ],
            parameters=[{'use_sim_time': True, 'queue_size': 5}])],
        output='screen', condition=is_orbbec)

    # ---------- Вакуум ----------
    # Проверяет касание присоски и шлёт attach/detach в плагин DetachableJoint. При старте сам
    # рассылает detach: плагин приваривает объект к руке при загрузке модели.
    vacuum_sim = Node(
        package='xarm_grasping', executable='vacuum_gripper_sim.py', name='vacuum_gripper_sim',
        respawn=True, respawn_delay=2.0,
        condition=IfCondition(LaunchConfiguration('vacuum')),
        parameters=[{'use_sim_time': True,
                     'robot_model_name': 'cart_xarm6',
                     'object_names': ['pick_box'],
                     'object_sizes': [0.10, 0.05, 0.05]}],
        output='screen')
    vacuum_button = Node(
        package='xarm_grasping', executable='vacuum_rviz_button.py', name='vacuum_rviz_button',
        parameters=[{'use_sim_time': True}], output='screen')
    scene_markers = Node(
        package='xarm_grasping', executable='scene_markers.py', name='scene_markers',
        parameters=[{'use_sim_time': True}], output='screen')

    # ---------- grasp_analyzer ----------
    # Константы — для сцены cart_table_offline (c2l-v3, спавн (-0.3,0)); см. CLAUDE.md: устарели.
    grasp_analyzer = Node(
        package='xarm_grasping', executable='grasp_analyzer.py', name='grasp_analyzer',
        parameters=[
            {'use_sim_time': True},
            {'color_topic': PythonExpression(
                ["'/camera/color/image_raw' if '", camera_model, "' == 'd435i' "
                 "else '/gripper_camera/color/image_raw'"])},
            {'points_topic': PythonExpression(
                ["'/camera/depth/points' if '", camera_model, "' == 'd435i' "
                 "else '/gripper_camera/points'"])},
            {'camera_frame': PythonExpression(
                ["'camera_color_optical_frame' if '", camera_model, "' == 'd435i' "
                 "else 'gripper_camera_color_optical_frame'"])},
            {'base_frame': 'link_base'}, {'analyze_period': 2.0},
            {'table_height': 0.015}, {'block_x': 1.14}, {'block_y': 0.135},
        ],
        output='screen', condition=IfCondition(LaunchConfiguration('grasp_analyzer')))

    # ---------- MoveIt ----------
    # Те же аргументы, что были в cart_xarm6_gz.launch.py (раздел 9). RViz тут не открываем:
    # окно — отдельно, launch/cart_rviz.launch.py view:=arm|all.
    moveit_common = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(
            get_package_share_directory('xarm_moveit_config'), 'launch', '_robot_moveit_common.launch.py')),
        launch_arguments={
            'robot_type': 'xarm', 'dof': '6', 'add_gripper': 'false', 'add_vacuum_gripper': 'true',
            'add_gripper_camera': PythonExpression(["'false' if '", camera_model, "' == 'd435i' else 'true'"]),
            'gripper_camera_model': camera_model,
            'prefix': '', 'hw_ns': 'xarm',
            'ros2_control_plugin': 'gz_ros2_control/GazeboSimSystem',
            # явно: _robot_moveit_common иначе ставит use_sim_time False поверх SetParameter
            'use_sim_time': 'true',
            # world -> link_base от MoveIt не нужен: link_base — ребёнок arm_mount_link
            'publish_attach_tf': 'false',
            'use_rviz': LaunchConfiguration('moveit_rviz'),
            'rviz_config': os.path.join(share, 'rviz', 'cart_xarm_moveit.rviz'),
            'controllers_name': 'fake_controllers',
            'moveit_controller_manager_key': 'moveit_simple_controller_manager',
            'moveit_controller_manager_value':
                'moveit_simple_controller_manager/MoveItSimpleControllerManager',
        }.items(),
        condition=IfCondition(use_moveit))
    moveit_world_tf = Node(
        package='tf2_ros', executable='static_transform_publisher', name='moveit_world_tf',
        arguments=['--frame-id', 'link_base', '--child-frame-id', 'world'],
        parameters=[{'use_sim_time': True}], condition=IfCondition(use_moveit))

    return LaunchDescription([
        SetParameter('use_sim_time', True),
        DeclareLaunchArgument('camera_model', default_value='gemini335le',
                              description='камера на руке: gemini335le | d435i (как в симуляции)'),
        DeclareLaunchArgument('use_moveit', default_value='false', description='запустить move_group'),
        DeclareLaunchArgument('camera_bridge', default_value='true',
                              description='мост камеры руки gz -> ROS; false — если его уже держит '
                                          'cart_xarm6_gz.launch.py (симуляция с рукой)'),
        DeclareLaunchArgument('moveit_rviz', default_value='false',
                              description='открыть RViz MoveIt (закрытие окна останавливает этот launch)'),
        DeclareLaunchArgument('vacuum', default_value='true',
                              description='vacuum_gripper_sim для pick_box; false — вакуум запущен отдельно '
                                          '(cart_pick_gz: свой, на все предметы, работает всё время)'),
        DeclareLaunchArgument('grasp_analyzer', default_value='true',
                              description='старый анализатор захвата (цилиндр)'),
        gz_bridge_orbbec, gz_bridge_d435i, camera_points,
        vacuum_sim, scene_markers, vacuum_button,
        moveit_world_tf,
        # анализатор — когда пойдут кадры; MoveIt — после моста камеры (как было в cart_xarm6_gz)
        TimerAction(period=3.0, actions=[grasp_analyzer]),
        TimerAction(period=1.0, actions=[moveit_common]),
    ])
