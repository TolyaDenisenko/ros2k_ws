#!/usr/bin/env python3
"""Окно с 2D-картой зон установки (/place_zones/map от scene_manager): что занято, запас, свободно.

  ros2 run xarm_grasping place_map_view.py            # окно OpenCV, q/Esc — выход
  ros2 run xarm_grasping place_map_view.py --scale 1.5
  (то же без этого скрипта: ros2 run rqt_image_view rqt_image_view /place_zones/map)
"""
import argparse

import cv2
import numpy as np
import rclpy
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile
from sensor_msgs.msg import Image


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--topic', default='/place_zones/map')
    ap.add_argument('--scale', type=float, default=1.0)
    a, ros_args = ap.parse_known_args()
    rclpy.init(args=ros_args)
    node = Node('place_map_view')
    last = {}
    st = {}
    qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
    node.create_subscription(Image, a.topic, lambda m: last.__setitem__('m', m), qos)
    win = 'place zones'
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    blank = np.full((120, 420, 3), 30, np.uint8)
    cv2.putText(blank, f'waiting for {a.topic} ...', (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (220, 220, 220), 1)
    cv2.imshow(win, blank)
    try:
        while rclpy.ok():
            rclpy.spin_once(node, timeout_sec=0.1)
            m = last.pop('m', None)
            if m is not None:
                img = np.frombuffer(m.data, np.uint8).reshape(m.height, m.step // 3, 3)[:, :m.width]
                if a.scale != 1.0:
                    img = cv2.resize(img, None, fx=a.scale, fy=a.scale,
                                     interpolation=cv2.INTER_NEAREST)
                cv2.imshow(win, img)
                if st.get('size') != img.shape[:2]:      # WINDOW_NORMAL сам открывается мелким
                    st['size'] = img.shape[:2]
                    cv2.resizeWindow(win, img.shape[1], img.shape[0])
            k = cv2.waitKey(30) & 0xFF
            if k in (ord('q'), 27) or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break
    except KeyboardInterrupt:
        pass
    cv2.destroyAllWindows()
    node.destroy_node()
    rclpy.try_shutdown()


if __name__ == '__main__':
    main()
