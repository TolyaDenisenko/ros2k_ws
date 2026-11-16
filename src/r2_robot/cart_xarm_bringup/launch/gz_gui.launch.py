# -*- coding: utf-8 -*-
"""
gz_gui — окно Gazebo ОТДЕЛЬНО от симуляции. Симуляция запущена с headless:=true (только сервер gz);
это окно подключается к ней, его можно закрыть и открыть снова — симуляция не останавливается.

  ros2 launch cart_xarm_bringup gz_gui.launch.py

Добавляет worlds/ в GZ_SIM_RESOURCE_PATH, иначе окно не найдёт картинку метки ArUco (серый квадрат).
Если симуляция запущена с GZ_PARTITION=..., задайте то же значение и здесь.
Нагрузка: окно добавляет ~1–2 ядра.
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import AppendEnvironmentVariable, ExecuteProcess


def generate_launch_description():
    worlds = os.path.join(get_package_share_directory('cart_xarm_bringup'), 'worlds')
    return LaunchDescription([
        AppendEnvironmentVariable('GZ_SIM_RESOURCE_PATH', worlds),
        ExecuteProcess(cmd=['gz', 'sim', '-g'], output='screen'),
    ])
