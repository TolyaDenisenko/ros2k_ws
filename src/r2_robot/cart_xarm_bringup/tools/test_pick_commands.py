#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_pick_commands — проверка команд руки после парковки (/pick_command, docs/CART_PICK_DEMO.md §8):
парковка у стола A, режим «работа», «посмотри», «возьми <один>», «возьми всё»; снимки и ответы.

  ros2 launch cart_xarm_bringup cart_pick_gz.launch.py          # окно 1, дождаться «mode_manager … езда»
  python3 test_pick_commands.py --out ~/pick_commands_test      # окно 2

Ответы /pick_status печатаются; итог — --out/report.json, снимки — --out/*.png.
"""
import argparse
import os
import sys
import time

import rclpy
from rclpy.qos import DurabilityPolicy, QoSProfile
from std_msgs.msg import String

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import demo_cart_pick as D  # noqa: E402  (парковка, режимы, снимки — общие с демо)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=os.path.expanduser('~/pick_commands_test'))
    ap.add_argument('--one', default='возьми цилиндр 1', help='команда «взять конкретный»')
    ap.add_argument('--skip-park', action='store_true')
    ap.add_argument('--aim', choices=['true', 'false', 'keep'], default='keep',
                    help='включить/выключить прицельный взгляд pick_place_server перед командами')
    a = ap.parse_args()
    rclpy.init()
    d = D.Demo(a.out)
    st = {'text': '', 'all': []}

    def on_status(m):
        if m.data != st['text']:
            print(f'   [pick] {m.data}', flush=True)
            st['all'].append(m.data)
        st['text'] = m.data
    d.create_subscription(String, '/pick_status', on_status,
                          QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
    pub = d.create_publisher(String, '/pick_command', 10)

    def command(text, done_prefixes, timeout):
        n0 = len(st['all'])
        t0 = time.monotonic()
        pub.publish(String(data=text))
        ok = d.until(lambda: any(x.startswith(done_prefixes) for x in st['all'][n0:]), timeout)
        last = next((x for x in reversed(st['all'][n0:]) if x.startswith(done_prefixes)), st['text'])
        return d.step(f'команда «{text}»', ok and not last.startswith(('не ', 'ошибка', 'нет ')),
                      f'{last} ({time.monotonic() - t0:.0f} с)')

    try:
        d.set_params('aruco_detector', marker_id=-1)
        if not a.skip_park:
            if not d.park(0, 'парковка у стола A (метка 0)'):
                return
        if not d.mode('work'):
            return
        d.until(lambda: st['text'].startswith('готов'), 120)       # pick_by_name запущен
        if a.aim != 'keep':
            d.set_params('pick_place_server', aim=(a.aim == 'true'))
            print(f'   прицельный взгляд: {a.aim}', flush=True)
        d.clear_scene()
        command('посмотри', ('на столе', 'не смог', 'нет '), 240)
        d.snap('look', ('table_a', 'gripper', 'overhead'))
        command(a.one, ('готово', 'не удалось', 'нет такого', 'не понял'), 300)
        d.snap('one', ('table_a', 'gripper', 'overhead'))
        command('возьми всё', ('взял всё',), 1200)
        d.snap('all', ('table_a', 'overhead'))
        command('посмотри', ('на столе', 'не смог', 'нет '), 240)
    except Exception as e:      # noqa: BLE001
        d.step('сбой', False, str(e))
    finally:
        rclpy.shutdown()


if __name__ == '__main__':
    main()
