#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sim_stop — остановить изолированную тестовую симуляцию по её GZ_PARTITION, не задев чужие.

  python3 sim_stop.py <partition>          # SIGINT процессам ros2 (штатная остановка launch)
  python3 sim_stop.py <partition> KILL     # добить всё, что осталось в этом разделе

Процессы ищутся по переменной окружения GZ_PARTITION=<partition> (/proc/<pid>/environ), а не по
имени: `pkill -f <имя>` убивал собственную оболочку (CLAUDE.md, docs/CLAUDE_MISTAKES.md).
"""
import os
import signal
import sys


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    part = sys.argv[1]
    sig = getattr(signal, 'SIG' + (sys.argv[2] if len(sys.argv) > 2 else 'INT'))
    want = f'GZ_PARTITION={part}'.encode()
    me = os.getpid()
    n = 0
    for p in os.listdir('/proc'):
        if not p.isdigit() or int(p) in (me, os.getppid()):
            continue
        try:
            env = open(f'/proc/{p}/environ', 'rb').read().split(b'\0')
            cmd = open(f'/proc/{p}/cmdline', 'rb').read()
        except OSError:
            continue
        if want not in env:
            continue
        if sig == signal.SIGINT and b'ros2' not in cmd:
            continue
        try:
            os.kill(int(p), sig)
            n += 1
        except OSError:
            pass
    print(f'{sig.name}: процессов {n} (GZ_PARTITION={part})')


if __name__ == '__main__':
    main()
