#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cart_modes_gz.launch.py — тележка с рукой в двух режимах: «езда» и «работа рукой» (docs/CART_MODES.md).

Это cart_nav_gz.launch.py (без изменений) с рукой, замком колёс и переключателем mode_manager.py:
  * старт — режим «езда»: Nav2 + SLAM, рука в позе для езды на тормозе (arm_parked), процессов руки
    (MoveIt, камера руки, вакуум) нет;
  * /cart_mode/work — тормоз колёс, Nav2 на паузу, запуск launch/manipulation.launch.py, рука свободна;
  * /cart_mode/drive — рука в позу для езды и на тормоз, процессы руки остановлены, Nav2 дальше.

Запуск (окна — отдельно, launch/cart_rviz.launch.py view:=nav|arm|all и launch/gz_gui.launch.py):
  ros2 launch cart_xarm_bringup cart_modes_gz.launch.py
  ros2 service call /cart_mode/work std_srvs/srv/Trigger
  ros2 service call /cart_mode/drive std_srvs/srv/Trigger

Аргументы (передаются в cart_nav_gz): headless (true), use_rviz (false), use_octomap (false),
arm_initial_positions (поза для езды), spawn_x/y/yaw, aruco, parking, camera_model.
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, GroupAction, IncludeLaunchDescription, TimerAction
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    L = LaunchConfiguration
    nav = GroupAction([IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'cart_nav_gz.launch.py')),
        launch_arguments={
            'arm': 'true',
            'arm_lock': 'true',               # замок колёс: через него mode_manager тормозит колёса
            'arm_parked': 'true',             # старт — рука на тормозе
            'use_moveit': 'false',            # MoveIt — только в режиме работы (manipulation.launch.py)
            'manipulation_nodes': 'false',
            'headless': L('headless'),
            'use_rviz': L('use_rviz'),
            'use_octomap': L('use_octomap'),
            'arm_initial_positions': L('arm_initial_positions'),
            'spawn_x': L('spawn_x'), 'spawn_y': L('spawn_y'), 'spawn_yaw': L('spawn_yaw'),
            'aruco': L('aruco'), 'parking': L('parking'),
        }.items())])

    mode_manager = Node(
        package='cart_xarm_bringup', executable='mode_manager.py', name='mode_manager', output='screen',
        parameters=[{'use_sim_time': False,
                     'drive_pose': L('arm_initial_positions'),
                     'manipulation_args': ['use_moveit:=true camera_bridge:=false camera_model:=',
                                           L('camera_model')]}])

    return LaunchDescription([
        DeclareLaunchArgument('headless', default_value='true', description='без окна Gazebo (gz_gui.launch.py — отдельно)'),
        DeclareLaunchArgument('use_rviz', default_value='false', description='RViz навигации (cart_rviz.launch.py — отдельно)'),
        DeclareLaunchArgument('use_octomap', default_value='false', description='3D-карта OctoMap (Nav2 она не нужна)'),
        DeclareLaunchArgument('arm_initial_positions', default_value='1.5708 0.06 -0.48 0 0.47 0',
                              description='поза руки для езды (joint1..6, рад); замок открывает колёса только в ней'),
        DeclareLaunchArgument('camera_model', default_value='gemini335le'),
        DeclareLaunchArgument('aruco', default_value='true'),
        DeclareLaunchArgument('parking', default_value='true'),
        DeclareLaunchArgument('spawn_x', default_value='-2.0'),
        DeclareLaunchArgument('spawn_y', default_value='0.0'),
        DeclareLaunchArgument('spawn_yaw', default_value='0.0'),
        nav,
        # после Nav2 (cart_nav_gz: Nav2 на 30-й секунде)
        TimerAction(period=35.0, actions=[mode_manager]),
    ])
