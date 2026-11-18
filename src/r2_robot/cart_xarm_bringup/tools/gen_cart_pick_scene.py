#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_cart_pick_scene — сцена «подъехать — собрать на тележку — отвезти — расставить» в cart_nav.world
из config/cart_pick_scene.yaml (docs/CART_PICK_DEMO.md):

  * предметы на столе A (с PosePublisher — их позу берёт vacuum_gripper_sim);
  * стол B, метка ArUco на его торце (картинка worlds/materials/aruco_4x4_50_<id>.png);
  * цветные поля на столе B (без коллизий, только вид);
  * неподвижные камеры для снимков документации (1 кадр/с);
  * мост config/gz_bridge_cart_pick.yaml: вакуум и позы предметов, картинки камер.

    python3 src/r2_robot/cart_xarm_bringup/tools/gen_cart_pick_scene.py
    colcon build --packages-select cart_xarm_bringup        # новая картинка метки

В мире заменяется блок <!-- CART PICK BEGIN --> … <!-- CART PICK END --> (нет — вставляется перед
</world>). Модели предметов те же, что у сценария «рука на столе» (tools/gen_arm_table_scene.py).
"""
import math
import os
import sys

import cv2
import numpy as np
import yaml

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import gen_arm_table_scene as arm_scene  # noqa: E402  (модель предмета и мост вакуума — общие)

BEGIN, END = '    <!-- CART PICK BEGIN', '    <!-- CART PICK END -->'


def marker_png(mid, px=400, marker=0.16, border=0.02):
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    gen = getattr(cv2.aruco, 'generateImageMarker', None) or cv2.aruco.drawMarker
    mark = gen(d, mid, px)
    b = int(round(px * border / marker))
    img = np.full((px + 2 * b, px + 2 * b), 255, np.uint8)
    img[b:b + px, b:b + px] = mark
    name = f'aruco_4x4_50_{mid}.png'
    os.makedirs(os.path.join(PKG, 'worlds', 'materials'), exist_ok=True)
    cv2.imwrite(os.path.join(PKG, 'worlds', 'materials', name), img)
    return name


def table_model(name, cx, cy):
    """Как table_simple: столешница 1.2 × 0.8 × 0.05 (верх 0.925) и 4 ножки."""
    legs = ''
    for i, (lx, ly) in enumerate(((0.55, 0.35), (0.55, -0.35), (-0.55, 0.35), (-0.55, -0.35))):
        g = '<box><size>0.06 0.06 0.875</size></box>'
        legs += (f'        <collision name="leg{i}_c"><pose>{lx} {ly} 0.4375 0 0 0</pose><geometry>{g}</geometry></collision>\n'
                 f'        <visual name="leg{i}_v"><pose>{lx} {ly} 0.4375 0 0 0</pose><geometry>{g}</geometry>'
                 '<material><ambient>0.3 0.3 0.3 1</ambient><diffuse>0.3 0.3 0.3 1</diffuse></material></visual>\n')
    top = '<box><size>1.2 0.8 0.05</size></box>'
    return f'''    <model name="{name}">
      <static>true</static>
      <pose>{cx} {cy} 0 0 0 0</pose>
      <link name="link">
        <collision name="top_c"><pose>0 0 0.9 0 0 0</pose><geometry>{top}</geometry></collision>
        <visual name="top_v"><pose>0 0 0.9 0 0 0</pose><geometry>{top}</geometry>
          <material><ambient>0.6 0.45 0.3 1</ambient><diffuse>0.6 0.45 0.3 1</diffuse></material></visual>
{legs}      </link>
    </model>
'''


def marker_model(m, img, facing_deg=0.0):
    """Метка как aruco_dock (gen_aruco_marker.py): у неё лицо смотрит в -x модели, поэтому поворот
    модели = направление лица + 180°. facing_deg: 0 — лицом на восток (+x мира), 90 — на север."""
    side = m.get('size', 0.16) + 2 * m.get('border', 0.02)
    yaw = math.radians(facing_deg) + math.pi
    return f'''    <model name="aruco_dock_{m['id']}">
      <static>true</static>
      <pose>{m['x']} {m['y']} {m['z']} 0 0 {yaw:.6f}</pose>
      <link name="link">
        <visual name="board">
          <pose>0.003 0 0 0 0 0</pose>
          <geometry><box><size>0.006 {side} {side}</size></box></geometry>
          <material><ambient>1 1 1 1</ambient><diffuse>1 1 1 1</diffuse></material>
        </visual>
        <visual name="marker">
          <pose>-0.0005 0 0 0 0 0</pose>
          <geometry><plane><normal>-1 0 0</normal><size>{side} {side}</size></plane></geometry>
          <material>
            <ambient>1 1 1 1</ambient><diffuse>1 1 1 1</diffuse><specular>0 0 0 1</specular>
            <pbr><metal><albedo_map>materials/{img}</albedo_map><roughness>1.0</roughness><metalness>0.0</metalness></metal></pbr>
          </material>
        </visual>
      </link>
    </model>
'''


def field_model(f, top):
    r, g, b = f['color']
    return f'''    <model name="{f['name']}">
      <static>true</static>
      <pose>{f['center'][0]} {f['center'][1]} {top + 0.0005:.4f} 0 0 0</pose>
      <link name="link">
        <visual name="v"><geometry><box><size>{f['size'][0]} {f['size'][1]} 0.001</size></box></geometry>
          <material><ambient>{r} {g} {b} 1</ambient><diffuse>{r} {g} {b} 1</diffuse></material></visual>
      </link>
    </model>
'''


def camera_model(c):
    x, y, z = c['xyz']
    R, P, Y = c['rpy']
    return f'''    <model name="cam_{c['name']}">
      <static>true</static>
      <pose>{x} {y} {z} {R} {P} {Y}</pose>
      <link name="link">
        <sensor name="cam_{c['name']}" type="camera">
          <update_rate>1</update_rate>
          <topic>/cart_pick/{c['name']}/image</topic>
          <camera>
            <horizontal_fov>{c['hfov']}</horizontal_fov>
            <image><width>{c['w']}</width><height>{c['h']}</height><format>R8G8B8</format></image>
            <clip><near>0.1</near><far>30</far></clip>
          </camera>
        </sensor>
      </link>
    </model>
'''


def bridge(objs, cams):
    out = ['# СГЕНЕРИРОВАНО tools/gen_cart_pick_scene.py из config/cart_pick_scene.yaml — не править руками.',
           '# Мост сценария cart_pick_gz: вакуум и позы предметов стола A, картинки камер для документации.',
           '# (часы, поза робота и pick_box — в основном config/gz_bridge.yaml)']
    for o in objs:
        n = o['name']
        out += [f'# {n}',
                f'- {{ros_topic_name: "/vacuum/{n}/attach", gz_topic_name: "/vacuum/{n}/attach", '
                f'ros_type_name: "std_msgs/msg/Empty", gz_type_name: "gz.msgs.Empty", direction: ROS_TO_GZ}}',
                f'- {{ros_topic_name: "/vacuum/{n}/detach", gz_topic_name: "/vacuum/{n}/detach", '
                f'ros_type_name: "std_msgs/msg/Empty", gz_type_name: "gz.msgs.Empty", direction: ROS_TO_GZ}}',
                f'- {{ros_topic_name: "/vacuum/{n}/state", gz_topic_name: "/vacuum/{n}/state", '
                f'ros_type_name: "std_msgs/msg/String", gz_type_name: "gz.msgs.StringMsg", direction: GZ_TO_ROS}}',
                f'- {{ros_topic_name: "/gz/object_pose", gz_topic_name: "/model/{n}/pose", '
                f'ros_type_name: "tf2_msgs/msg/TFMessage", gz_type_name: "gz.msgs.Pose_V", direction: GZ_TO_ROS}}']
    for c in cams:
        out.append(f'- {{ros_topic_name: "/cart_pick/{c["name"]}/image", gz_topic_name: "/cart_pick/{c["name"]}/image", '
                   f'ros_type_name: "sensor_msgs/msg/Image", gz_type_name: "gz.msgs.Image", direction: GZ_TO_ROS}}')
    return '\n'.join(out) + '\n'


def main():
    cfg = yaml.safe_load(open(os.path.join(PKG, 'config', 'cart_pick_scene.yaml')))
    top = cfg['table_top']
    arm_scene.TABLE_TOP = top              # модели предметов ставятся на верх стола
    objs, tb, fields, cams = cfg['objects'], cfg['table_b'], cfg['fields'], cfg['cameras']
    bad = []
    for i, a in enumerate(objs):
        for b in objs[i + 1:]:
            d = math.dist(a['xy'], b['xy'])
            if d < arm_scene.radius(a) + arm_scene.radius(b) + 0.01:
                bad.append(f"{a['name']} и {b['name']}: {d:.3f} м")
    if bad:
        sys.exit('пересекаются:\n  ' + '\n  '.join(bad))
    img = marker_png(tb['marker']['id'], marker=tb['marker']['size'], border=tb['marker']['border'])
    block = (BEGIN + ' — СГЕНЕРИРОВАНО tools/gen_cart_pick_scene.py из config/cart_pick_scene.yaml, '
             'не править руками -->\n'
             + ''.join(arm_scene.model(o) for o in objs)
             + table_model('table_b', *tb['center'])
             + marker_model(tb['marker'], img, 0.0)
             + ''.join(marker_model(m, marker_png(m['id']), m['facing']) for m in cfg.get('extra_markers', []))
             + ''.join(field_model(f, top) for f in fields)
             + ''.join(camera_model(c) for c in cams)
             + END)
    wpath = os.path.join(PKG, 'worlds', 'cart_nav.world')
    w = open(wpath).read()
    if BEGIN in w:
        i, j = w.index(BEGIN), w.index(END) + len(END)
        w = w[:i] + block + w[j:]
    else:
        k = w.rindex('  </world>')
        w = w[:k] + block + '\n\n' + w[k:]
    open(wpath, 'w').write(w)
    open(os.path.join(PKG, 'config', 'gz_bridge_cart_pick.yaml'), 'w').write(bridge(objs, cams))
    print(f'доп. меток {len(cfg.get("extra_markers", []))}: id {[m["id"] for m in cfg.get("extra_markers", [])]}')
    print(f'предметов {len(objs)}, стол B, метка id {tb["marker"]["id"]} ({img}), полей {len(fields)}, '
          f'камер {len(cams)} -> worlds/cart_nav.world, config/gz_bridge_cart_pick.yaml')


if __name__ == '__main__':
    main()
