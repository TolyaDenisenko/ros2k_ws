#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
shm_clean — удалить «мёртвые» файлы Fast DDS в /dev/shm (fastdds_*, sem.fastdds_*), которые не
открыты ни одним живым процессом. После многих перезапусков симуляций их сотни, и обнаружение
сервисов и действий начинает сбоить (CLAUDE.md, Gotchas). Живые симуляции не трогает.

  python3 shm_clean.py
"""
import os


def main():
    used = set()
    for p in os.listdir('/proc'):
        if not p.isdigit():
            continue
        try:
            for line in open(f'/proc/{p}/maps'):
                if '/dev/shm/' in line:
                    used.add(line.split('/dev/shm/')[1].strip().split(' ')[0])
            for fd in os.listdir(f'/proc/{p}/fd'):
                t = os.readlink(f'/proc/{p}/fd/{fd}')
                if t.startswith('/dev/shm/'):
                    used.add(t[9:])
        except OSError:
            pass
    n = 0
    for f in os.listdir('/dev/shm'):
        if (f.startswith('fastdds_') or f.startswith('sem.fastdds_')) and f not in used:
            try:
                os.unlink('/dev/shm/' + f)
                n += 1
            except OSError:
                pass
    print(f'удалено {n}, занято {len(used)}')


if __name__ == '__main__':
    main()
