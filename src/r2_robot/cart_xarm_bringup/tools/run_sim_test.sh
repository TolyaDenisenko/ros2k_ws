#!/bin/bash
# run_sim_test.sh — изолированная симуляция cart_pick_gz (до 3 попыток поднять Nav2) + тест.
#   tools/run_sim_test.sh <ROS_DOMAIN_ID> <каталог вывода> <тест.py> [аргументы теста…]
# Пример: tools/run_sim_test.sh 98 ~/survey_test tools/test_pick_commands.py --aim true
# Пока идёт тест, пишет промах присоски (check_grasp_offset.py) в <каталог>/offset.csv и
# сдвиги тележки и груза относительно неё (cart_drift_log.py) в <каталог>/drift.{log,csv},
# кадры карты зон (place_map_record.py) в <каталог>/map/.
# В конце останавливает симуляцию. GZ_PARTITION=cpick_<домен>.

DOM=$1; OUT=$2; TEST=$3; shift 3
T=$(cd "$(dirname "$0")" && pwd)
PART=cpick_$DOM
cd ~/ros2k_ws; source install/setup.bash
mkdir -p "$OUT"
for try in 1 2 3; do
  python3 $T/sim_stop.py $PART INT; sleep 15; python3 $T/sim_stop.py $PART KILL
  until [ "$(awk '{print int($1)}' /proc/loadavg)" -lt 3 ]; do sleep 5; done
  fastdds shm clean >/dev/null 2>&1; python3 $T/shm_clean.py
  LOG=$OUT/sim_try$try.log
  (ROS_DOMAIN_ID=$DOM GZ_PARTITION=$PART setsid ros2 launch cart_xarm_bringup cart_pick_gz.launch.py > $LOG 2>&1 &)
  ok=0
  for i in $(seq 1 80); do
    sleep 5
    if grep -aq "lifecycle_manager_navigation.*Managed nodes are active" $LOG && grep -aq "mode_manager\]: езда" $LOG; then ok=1; break; fi
    if grep -aq "не выполнен" $LOG; then break; fi
  done
  echo "попытка $try: nav=$ok"
  [ $ok = 1 ] && break
done
if [ $ok = 1 ]; then
  sleep 60
  (ROS_DOMAIN_ID=$DOM setsid python3 $T/check_grasp_offset.py --out $OUT/offset.csv > $OUT/offset.log 2>&1 &)
  (ROS_DOMAIN_ID=$DOM GZ_PARTITION=$PART setsid python3 $T/cart_drift_log.py --out $OUT/drift.csv > $OUT/drift.log 2>&1 &)
  (ROS_DOMAIN_ID=$DOM setsid python3 $T/place_map_record.py --out $OUT/map > $OUT/map_record.log 2>&1 &)
  ROS_DOMAIN_ID=$DOM GZ_PARTITION=$PART python3 "$TEST" --out "$OUT" "$@"
  echo "тест закончен"
  python3 - <<'P'
import os, signal
for p in os.listdir('/proc'):
    if p.isdigit():
        try:
            c = open(f'/proc/{p}/cmdline', 'rb').read().split(b'\0')
            if len(c) > 1 and (c[1].endswith(b'check_grasp_offset.py') or c[1].endswith(b'cart_drift_log.py') or c[1].endswith(b'place_map_record.py')): os.kill(int(p), signal.SIGINT)
        except OSError: pass
P
  sleep 3; cat $OUT/offset.log
else
  echo "Nav2 не поднялся за 3 попытки"
fi
python3 $T/sim_stop.py $PART INT; sleep 15; python3 $T/sim_stop.py $PART KILL
echo "всё"
