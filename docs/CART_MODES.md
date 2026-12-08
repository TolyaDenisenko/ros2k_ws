# Режимы тележки: «езда» и «работа рукой»

Тележка с рукой бывает в двух состояниях, и в каждом нужна своя половина программ:

- **езда** — работают навигация (Nav2, SLAM) и колёса; рука сложена и стоит на тормозе, а всё, что
  нужно для работы рукой (MoveIt, камера руки, вакуум), **не запущено** — меньше нагрузка на процессор;
- **работа рукой** — тележка стоит, колёса на тормозе (в симуляции `cart_pick_gz` тормоз ещё и жёстко крепит тележку к миру — `sim_brake`, [CART_DRIFT_REPORT.md](CART_DRIFT_REPORT.md); на железе тормоз — удержание колёс моторами при нулевой скорости), навигация на паузе; запущены MoveIt, камера
  руки и вакуум, рука свободна.

Переключает узел `mode_manager.py` одной командой. Он всё делает в безопасном порядке и проверяет
каждый шаг.

> Состояние на 2026-11-16: проверено в симуляции на облегчённом стенде (тележка с рукой без Nav2) —
> переходы, тормоз колёс, запуск и остановка процессов руки, возврат руки в позу для езды. Полный
> сценарий с Nav2 на этом ПК не проверен: с рукой Nav2 не поднимается из-за перегрузки (§6).

## 1. Как запустить

Окно 1 — симуляция (по умолчанию без окон: без Gazebo, без RViz, без OctoMap):

```bash
cd ~/ros2k_ws && source install/setup.bash
ros2 launch cart_xarm_bringup cart_modes_gz.launch.py
```

Окно 2 — команды:

```bash
ros2 topic echo /cart_mode/status                          # ход переключения (последнее сохраняется)

ros2 service call /cart_mode/work std_srvs/srv/Trigger     # → работа рукой
ros2 service call /cart_mode/drive std_srvs/srv/Trigger    # → езда

# то же текстом (удобно для приложения):
ros2 topic pub --once /cart_mode/command std_msgs/String "data: 'работа'"
ros2 topic pub --once /cart_mode/command std_msgs/String "data: 'езда'"
```

Окна — отдельно, когда нужны ([RUN_SCENARIOS.md](RUN_SCENARIOS.md) §0.2):

```bash
ros2 launch cart_xarm_bringup cart_rviz.launch.py              # навигация
ros2 launch cart_xarm_bringup cart_rviz.launch.py view:=arm    # рука (только в режиме «работа»: нужен MoveIt)
ros2 launch cart_xarm_bringup gz_gui.launch.py                 # окно Gazebo
```

Обычный рабочий цикл:

```bash
ros2 service call /park std_srvs/srv/Trigger            # 1. припарковаться у стола (режим «езда»)
ros2 service call /cart_mode/work std_srvs/srv/Trigger  # 2. работа рукой: MoveIt, камера, вакуум
#   ... взять предмет ...
ros2 service call /cart_mode/drive std_srvs/srv/Trigger # 3. рука сложится сама, можно ехать
```

## 2. Что происходит при переключении

```mermaid
flowchart LR
    subgraph D["ЕЗДА"]
      d1["Nav2 работает"]
      d2["колёса слушают Nav2"]
      d3["рука в позе для езды,<br/>на тормозе"]
      d4["MoveIt, камера руки,<br/>вакуум — остановлены"]
    end
    subgraph W["РАБОТА РУКОЙ"]
      w1["Nav2 на паузе"]
      w2["колёса на тормозе"]
      w3["рука свободна"]
      w4["MoveIt, камера руки,<br/>вакуум — запущены"]
    end
    D -- "/cart_mode/work<br/>~4 с" --> W
    W -- "/cart_mode/drive<br/>3–6 с" --> D
```

**Езда → работа** (4 шага):

1. **Тормоз колёс.** Узел публикует `/cart_brake = true`. Замок колёс `arm_drive_lock` с этого
   момента пропускает к колёсам только нулевую скорость. Узел ждёт, что замок закрылся и
   тележка стоит (по `/odom`).
2. **Nav2 на паузу** (`lifecycle_manager_navigation` → PAUSE). SLAM работает дальше — карта не
   теряется.
3. **Запуск процессов руки** — `launch/manipulation.launch.py`: MoveIt (`move_group`), облако камеры
   руки, вакуум, кнопка вакуума, маркеры сцены, `grasp_analyzer`. Узел ждёт, пока MoveIt будет готов.
4. **Рука с тормоза** (`/arm_parking/set false`): траекторный контроллер снова принимает движения.

**Работа → езда** (5 шагов):

1. **Вакуум выключен?** Если присоска что-то держит — отказ: сначала положить предмет.
2. **Рука в позу для езды.** Через MoveIt; если его нет — прямо траекторией контроллера руки.
3. **Рука на тормоз** (`/arm_parking/set true`).
4. **Остановка процессов руки**: сигнал остановки всей группе процессов `manipulation.launch.py`,
   если не помогло — жёстче.
5. **Nav2 с паузы, тормоз колёс снять.** Замок колёс откроется сам, когда увидит руку в позе для
   езды.

Если какой-то шаг не прошёл, узел останавливается, пишет причину в `/cart_mode/status`, а колёса
**остаются на тормозе** — стоять безопаснее, чем ехать в непонятном состоянии.

## 3. Что не выключается никогда

| Что | Почему |
|---|---|
| контроллеры руки (`joint_state_broadcaster`, `xarm6_traj_controller`, `arm_hold_controller`) | без контроллера рука падает под своим весом и может опрокинуть тележку |
| тормоз руки `arm_parking` | держит руку в режиме «езда» |
| замок колёс `arm_drive_lock` | через него идёт тормоз колёс |
| мост камеры руки (в симуляции) | его держит основной launch `cart_xarm6_gz`, пока есть рука |
| SLAM | карта не должна теряться между режимами |

## 4. Как это устроено (файлы)

| Файл | Что делает |
|---|---|
| [`launch/cart_modes_gz.launch.py`](../src/r2_robot/cart_xarm_bringup/launch/cart_modes_gz.launch.py) | **новый**. Запускает существующий `cart_nav_gz.launch.py` с рукой (`arm:=true`), замком колёс (`arm_lock:=true`), рукой на тормозе (`arm_parked:=true`) и без MoveIt; через 35 с — `mode_manager` |
| [`launch/manipulation.launch.py`](../src/r2_robot/cart_xarm_bringup/launch/manipulation.launch.py) | **новый**. Всё для работы рукой: MoveIt, облако камеры руки, вакуум, кнопка, сцена, `grasp_analyzer`. Можно запустить и вручную |
| [`scripts/mode_manager.py`](../src/r2_robot/cart_xarm_bringup/scripts/mode_manager.py) | **новый**. Переключатель режимов (§2) |
| [`scripts/arm_drive_lock.py`](../src/r2_robot/cart_xarm_bringup/scripts/arm_drive_lock.py) | замок колёс; **добавлен вход `/cart_brake`** (true — замок закрыт всегда). Без этого сообщения работает как раньше |
| [`scripts/table_parking.py`](../src/r2_robot/cart_xarm_bringup/scripts/table_parking.py) | «паркуйся»; **отказывает в режиме «работа»**: он шлёт скорость напрямую в колёса, мимо замка |
| [`tools/test_cart_modes.py`](../src/r2_robot/cart_xarm_bringup/tools/test_cart_modes.py) | **новый** тест: езда → работа → езда, тормоз, нагрузка, время |

Существующие launch-файлы (`cart_xarm6_gz`, `cart_nav_gz`) не менялись.

Главное в переключателе — порядок шагов. Например, переход в работу
([mode_manager.py](../src/r2_robot/cart_xarm_bringup/scripts/mode_manager.py), функция `to_work`):

```python
self.pub_brake.publish(Bool(data=True))                       # 1. тормоз колёс
self.wait_until(lambda: self.lock_open is False, 5.0, ...)    #    замок закрылся
self.wait_until(self.stopped, 15.0, ...)                      #    тележка стоит (/odom)
self.nav(ManageLifecycleNodes.Request.PAUSE, ...)             # 2. Nav2 на паузу
self.start_manip()                                            # 3. процессы руки (ros2 launch ...)
while not self.move_group_in_graph(): ...                     #    ждём MoveIt
self.call_park(False)                                         # 4. рука с тормоза
```

Процессы руки запускаются отдельной группой (`start_new_session=True`), поэтому их можно
остановить целиком, не задев симуляцию. Их вывод — в `~/.ros/log/mode_manager_manipulation.log`.

### Интерфейсы

| Имя | Тип | Что |
|---|---|---|
| `/cart_mode/work`, `/cart_mode/drive` | сервис `std_srvs/Trigger` | переключить (ответ сразу, ход — в status) |
| `/cart_mode/command` | топик `std_msgs/String` | текстом: «работа» / «work», «езда» / «drive» |
| `/cart_mode/state` | топик `std_msgs/String`, latched | `drive`, `work`, `switching:work`, `switching:drive`, `error` |
| `/cart_mode/status` | топик `std_msgs/String`, latched | шаг или итог по-русски |
| `/cart_brake` | топик `std_msgs/Bool`, latched | тормоз колёс (публикует `mode_manager`, слушает `arm_drive_lock`) |

### Параметры `mode_manager`

| Параметр | По умолчанию | Что |
|---|---|---|
| `drive_pose` | `1.5708 0.06 -0.48 0 0.47 0` | поза руки для езды (как `arm_initial_positions`) |
| `pose_tolerance` | 0.05 рад | рука «в позе» |
| `manipulation_args` | `use_moveit:=true camera_bridge:=false` | аргументы `manipulation.launch.py` |
| `pause_nav` | true | ставить Nav2 на паузу в работе |
| `move_group_timeout` | 120 с | ждать MoveIt после запуска |
| `stop_timeout` | 20 с | ждать остановки процессов руки |
| `arm_speed` | 0.4 рад/с | скорость прямого движения руки (без MoveIt) |

## 5. Проверка

```bash
# окно 1
GZ_PARTITION=modes ros2 launch cart_xarm_bringup cart_modes_gz.launch.py
# окно 2, когда Nav2 поднялся
GZ_PARTITION=modes python3 src/r2_robot/cart_xarm_bringup/tools/test_cart_modes.py
```

Результат 2026-11-16 на облегчённом стенде (тележка с рукой в `cart_nav.world`, замок колёс,
`mode_manager` с `pause_nav:=false`; без Nav2 и SLAM):

| Режим | Нагрузка | Процессов (из них ROS) | Команда 0.1 м/с, 2 с |
|---|---|---|---|
| езда | 387 % ядра | 19 (14) | проехала 18 см |
| работа рукой | 661 % ядра | 27 (21) | **0 см — тормоз держит** |
| снова езда | 395 % ядра | 19 (14) | проехала 18 см |

- Переход в работу — 4 с, в езду — 3 с (рука уже была в позе).
- Рука уведена MoveIt на 1.57 рад от позы для езды → команда «езда»: рука вернулась сама
  (отклонение 0.005 рад) за 6 с, замок колёс открылся.
- Режим «работа» добавляет ~270 % ядра (MoveIt, вакуум, облако камеры руки, сцена) — столько
  экономит «езда».

## 6. Ограничения и что не проверено

- ⚠️ **Полный сценарий с Nav2 на этом ПК не проверен.** С рукой и навигацией нагрузка ~1100 % ядра
  уже в режиме «езда», загрузка системы доходит до 50, и DDS не успевает: в одном прогоне Nav2 и
  SLAM не поднялись совсем, в другом — переключатель не дождался MoveIt (исправлено, но в полном
  сценарии повторно не проверено). Механика режимов проверена на облегчённом стенде (§5). Снизить
  нагрузку навигации — отдельная задача (Nav2 одним процессом).
- **Вакуум в режиме «работа» в симуляции не возьмёт предмет.** Основной launch разрешает вакууму
  приваривать `pick_box`, только если узлы захвата запущены с самого начала
  (`manipulation_nodes:=true`). Чтобы это работало с режимами, нужна одна правка в
  `cart_xarm6_gz.launch.py` (явный аргумент `vacuum_targets`) — существующие launch-файлы по
  договорённости не менялись.
- **MoveIt не знает о корпусе тележки** (его модель — только рука). Возврат руки в позу для езды
  планируется без учёта тележки и стола. Из рабочей позы над столом это обычно безопасно, но не
  гарантировано.
- **Скорость напрямую в `/cmd_vel`** (телеуправление, `docking_server`, `table_parking`) идёт мимо
  замка и тормоза. `table_parking` в режиме «работа» отказывает; телеуправление — нет.
- **Камера руки в Gazebo** рисует кадры и в режиме «езда» (это нагрузка самого Gazebo; выключить
  датчик на ходу нельзя). На настоящей тележке камеру выключает её драйвер.
- **«Колёса на тормоз» на железе** — сейчас это нулевая скорость. Умеет ли драйвер моторов
  `quasi_ros_c1` удерживать колёса (а не отпускать их) — открытый вопрос, см.
  [REAL_ROBOT.md](REAL_ROBOT.md).
- После остановки процессов руки граф ROS ещё некоторое время показывает `move_group` (DDS не сразу
  забывает завершённые процессы); число процессов при этом уже прежнее.
