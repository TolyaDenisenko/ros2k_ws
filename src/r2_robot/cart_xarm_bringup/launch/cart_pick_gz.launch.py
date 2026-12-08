#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cart_pick_gz.launch.py — тележка с рукой: подъехать к столу A, собрать предметы на тележку, отвезти
к столу B (другая метка ArUco) и расставить по полям (docs/CART_PICK_DEMO.md).

Сцена — worlds/cart_nav.world с блоком config/cart_pick_scene.yaml (tools/gen_cart_pick_scene.py):
предметы на столе A, стол B с меткой id 1 и полями «цилиндры» / «коробки», камеры для снимков.

Состав:
  * cart_nav_gz.launch.py — Nav2, SLAM, метка, «паркуйся»; рука на тележке (arm:=true) на тормозе,
    замок колёс (arm_lock); вакуум может приварить предметы стола A (vacuum_targets);
  * мост config/gz_bridge_cart_pick.yaml — вакуум и позы предметов, камеры для снимков;
  * vacuum_gripper_sim — на все предметы, работает ВСЁ ВРЕМЯ: плагин приваривает их к руке при
    загрузке модели, этот узел отпускает их при старте (без него тележка тащила бы предметы);
  * MoveIt и облако камеры руки (manipulation.launch.py) — всё время: только что запущенный
    move_group под нагрузкой становился доступен клиентам /move_action лишь через 2–5 минут;
  * mode_manager — режимы «езда» / «работа рукой»; в работе запускает launch/cart_pick_stack.launch.py
    moveit:=false (восприятие, сцена, pick_place).

Запуск:
  ros2 launch cart_xarm_bringup cart_pick_gz.launch.py              # без окон
  python3 src/r2_robot/cart_xarm_bringup/tools/demo_cart_pick.py     # весь сценарий + снимки
"""
import os

import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, GroupAction, IncludeLaunchDescription, TimerAction
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    share = get_package_share_directory('cart_xarm_bringup')
    L = LaunchConfiguration
    with open(os.path.join(share, 'config', 'cart_pick_scene.yaml')) as f:
        objs = yaml.safe_load(f)['objects']
    names = [o['name'] for o in objs]
    sizes = [v for o in objs for v in (o['size'] if o['shape'] == 'box'
                                       else [2 * o['size'][0], 2 * o['size'][0], o['size'][1]])]

    nav = GroupAction([IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'cart_nav_gz.launch.py')),
        launch_arguments={
            'arm': 'true', 'arm_lock': 'true', 'arm_parked': 'true',
            'use_moveit': 'false', 'manipulation_nodes': 'false',
            'vacuum_targets': ' '.join(names),
            # тормоз колёс в режиме «работа» держит тележку на месте (иначе в gz она скользила)
            'sim_brake': 'true',
            'nav2_composition': L('nav2_composition'),
            'headless': L('headless'), 'use_rviz': L('use_rviz'), 'use_octomap': 'false',
            'arm_initial_positions': L('arm_initial_positions'),
            'spawn_x': L('spawn_x'), 'spawn_y': L('spawn_y'), 'spawn_yaw': L('spawn_yaw'),
        }.items())])

    bridge = Node(
        package='ros_gz_bridge', executable='parameter_bridge', name='gz_bridge_cart_pick',
        parameters=[{'config_file': os.path.join(share, 'config', 'gz_bridge_cart_pick.yaml'),
                     'use_sim_time': True}], output='screen')
    vacuum = Node(
        package='xarm_grasping', executable='vacuum_gripper_sim.py', name='vacuum_gripper_sim',
        respawn=True, respawn_delay=2.0,
        parameters=[{'use_sim_time': True, 'robot_model_name': 'cart_xarm6', 'root_frame': 'base_footprint',
                     'object_names': names, 'object_sizes': sizes,
                     'object_shapes': [o['shape'] for o in objs]}],
        output='screen')
    # MoveIt, облако камеры руки, кнопка вакуума — ВСЁ ВРЕМЯ (не переключаются режимами): свежий
    # move_group под нагрузкой становился доступен клиентам /move_action лишь через 2–5 мин (2026-11-18)
    moveit = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(os.path.join(share, 'launch', 'manipulation.launch.py')),
        launch_arguments={'use_moveit': 'true', 'camera_bridge': 'false', 'vacuum': 'false',
                          'grasp_analyzer': 'false'}.items())
    mode_manager = Node(
        package='cart_xarm_bringup', executable='mode_manager.py', name='mode_manager', output='screen',
        parameters=[{'use_sim_time': False,
                     'drive_pose': L('arm_initial_positions'),
                     'manipulation_launch': 'cart_xarm_bringup cart_pick_stack.launch.py',
                     'manipulation_args': 'moveit:=false'}])

    return LaunchDescription([
        DeclareLaunchArgument('headless', default_value='true'),
        DeclareLaunchArgument('nav2_composition', default_value='true',
                              description='Nav2 одним процессом: с рукой иначе на этом ПК не поднимается'),
        DeclareLaunchArgument('use_rviz', default_value='false'),
        DeclareLaunchArgument('arm_initial_positions', default_value='1.5708 0.06 -0.48 0 0.47 0'),
        DeclareLaunchArgument('spawn_x', default_value='-2.0'),
        DeclareLaunchArgument('spawn_y', default_value='0.0'),
        DeclareLaunchArgument('spawn_yaw', default_value='0.0'),
        nav,
        # после спавна робота (4 с): мост и вакуум сразу отпускают предметы
        TimerAction(period=6.0, actions=[bridge, vacuum]),
        TimerAction(period=12.0, actions=[moveit]),
        TimerAction(period=35.0, actions=[mode_manager]),
    ])
