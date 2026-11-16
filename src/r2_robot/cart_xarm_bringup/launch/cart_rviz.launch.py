# -*- coding: utf-8 -*-
"""
cart_rviz — RViz ОТДЕЛЬНО от симуляции: открыть, закрыть, открыть снова — симуляция работает дальше.

Сначала запущена симуляция без окон, например:
  ros2 launch cart_xarm_bringup cart_nav_gz.launch.py headless:=true use_rviz:=false use_octomap:=false
  # с рукой и MoveIt: ... arm:=true use_moveit:=true

Затем, во втором терминале:
  ros2 launch cart_xarm_bringup cart_rviz.launch.py                # view:=nav — карта, цели Nav2
  ros2 launch cart_xarm_bringup cart_rviz.launch.py view:=arm      # рука: панель MoveIt (Motion Planning)
  ros2 launch cart_xarm_bringup cart_rviz.launch.py view:=all      # ОДНО окно: навигация + рука
  ros2 launch cart_xarm_bringup cart_rviz.launch.py view:=both     # два окна: навигация + рука

view:=arm/all/both нужен работающий move_group (симуляция с arm:=true use_moveit:=true). Панели MoveIt
нужны описание руки и настройки планировщика — они берутся так же, как в cart_xarm6_gz.launch.py
(через _robot_moveit_common.launch.py с start_move_group:=false: второй move_group не запускается).
Аргумент camera_model должен совпадать с симуляцией (по умолчанию gemini335le).
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.conditions import IfCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PythonExpression
from launch_ros.actions import Node


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    view = LaunchConfiguration('view')
    camera_model = LaunchConfiguration('camera_model')
    want = lambda *names: IfCondition(PythonExpression(
        ["'", view, "' in (" + ', '.join(f"'{n}'" for n in names) + ")"]))

    # Навигация: карта SLAM, costmap, путь, «2D Goal Pose».
    rviz_nav = Node(
        package='rviz2', executable='rviz2', name='rviz2_nav', output='screen',
        arguments=['-d', os.path.join(share, 'rviz', 'cart_nav.rviz')],
        parameters=[{'use_sim_time': True}],
        condition=want('nav', 'both'))

    # Рука: тот же RViz с MoveIt, что открывает cart_xarm6_gz (аргументы — как там, раздел 9).
    # view:=all — то же окно, но с конфигурацией cart_nav_arm.rviz (навигация + рука вместе).
    rviz_cfg = PythonExpression([
        "'", os.path.join(share, 'rviz', 'cart_nav_arm.rviz'), "' if '", view, "' == 'all' else '",
        os.path.join(share, 'rviz', 'cart_xarm_moveit.rviz'), "'"])
    rviz_arm = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(
            get_package_share_directory('xarm_moveit_config'), 'launch', '_robot_moveit_common.launch.py')),
        launch_arguments={
            'robot_type': 'xarm', 'dof': '6', 'add_gripper': 'false', 'add_vacuum_gripper': 'true',
            'add_gripper_camera': PythonExpression(["'false' if '", camera_model, "' == 'd435i' else 'true'"]),
            'gripper_camera_model': camera_model,
            'prefix': '', 'hw_ns': 'xarm',
            'ros2_control_plugin': 'gz_ros2_control/GazeboSimSystem',
            'use_sim_time': 'true',
            'publish_attach_tf': 'false',          # TF руки уже публикует симуляция
            'start_move_group': 'false',           # только окно: move_group уже работает в симуляции
            'use_rviz': 'true',
            'rviz_config': rviz_cfg,
        }.items(),
        condition=want('arm', 'both', 'all'))

    return LaunchDescription([
        DeclareLaunchArgument('view', default_value='nav',
                              description='nav — навигация, arm — рука (MoveIt), all — всё в одном окне, both — два окна'),
        DeclareLaunchArgument('camera_model', default_value='gemini335le',
                              description='как в симуляции: gemini335le | d435i'),
        rviz_nav,
        rviz_arm,
    ])
