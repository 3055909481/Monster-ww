# Changelog

## v1.1.100

- Se corrigió la carrera del flujo de lanzamiento offline: ahora consulta la API de GitHub por código de estado HTTP (en lugar del poco fiable `gh release view` + `$LASTEXITCODE` tras una tubería de PowerShell), espera hasta 90 minutos al Release portable y lo crea por sí mismo como respaldo, para que el recurso offline nunca se pierda por la carrera. No cambia el comportamiento en tiempo de ejecución.

## v1.1.99

- Se volvió a lanzar la versión portable. Los flujos anteriores se cancelaron durante la investigación de una compilación lenta; esta etiqueta ejecuta una compilación limpia y sin interrupciones. Sin cambios de código respecto a v1.1.98.

## v1.1.98

- Se volvió a lanzar la versión portable después de que un bloqueo de concurrencia de GitHub Actions dejara atascados flujos anteriores. Sin cambios de código respecto a v1.1.97; esta etiqueta vuelve a ejecutar la compilación y la publicación.

## v1.1.97

- Se corrigió de nuevo la compilación portable: la comprobación de eliminación de código fuente del árbol reducido seguía exigiendo un `.pyd` compilado para cada `src/**/*.py`, incluido el kit de desarrollo excluido `src/anti/stealth`. Ahora la comprobación omite `src/anti`, por lo que la compilación ya no falla por un módulo de diagnóstico sin compilar. No cambia el comportamiento en tiempo de ejecución.

## v1.1.96

- Se corrigió la compilación portable: el kit de herramientas de desarrollo `src/anti/stealth` se compilaba con Cython y se incluía en el árbol reducido, llevándolo a 104,97 MB y superando el límite de 100 MB. El flujo de trabajo ahora excluye `src/anti` del árbol de lanzamiento y `setup.py` ya no compila los módulos de diagnóstico stealth. No cambia el comportamiento en tiempo de ejecución.

## v1.1.95

- Se revirtió el módulo experimental de humanización de comportamiento (`src/anti/humanize.py`, `src/anti/session.py` y sus pruebas): consumía `after_sleep` en el punto de entrada común, lo que podía inyectar ~0,2 s de retardo en entradas de combate sin retardo y alterar las combinaciones. El ritmo de comportamiento sigue usando el sistema opcional del proyecto (`Enable Click Jitter` / `Enable Humanized Timing`, desactivado por defecto).
- Se conserva y continúa la capa de entorno/identidad: auditoría de solo lectura de características del proceso, utilidades de sigilo PEB en modo usuario y el script de empaquetado reforzado para Nuitka / PyInstaller.

## v1.1.94

- Se añadió humanización de comportamiento: retardos de clic aleatorizados (intervalo base +/-35% más un tiempo de reacción log-normal y pausas ocasionales), jitter gaussiano de coordenadas y duraciones aleatorizadas de pulsaciones, instalados una sola vez en el punto `BaseWWTask.click`/`send_key`.
- Se añadió ritmo de sesión: desfase aleatorio de inicio, pausas entre cuentas y una pausa obligatoria tras 55 minutos de ejecución continua; todas las esperas se pueden interrumpir con el botón de detención.
- Se añadieron herramientas de huellas: auditoría de solo lectura de características del proceso, sigilo PEB en modo usuario (borrado de línea de comandos, desvinculación/renombrado de módulos, limpieza de nombre de hilo y variables de entorno) y script de empaquetado reforzado para Nuitka / PyInstaller.
- Se añadieron 81 pruebas unitarias que cubren las distribuciones, la instalación idempotente, el ritmo de sesión y la lógica PEB sin tocar el proceso real ni requerir el juego.

El historial comienza en v3.0.0.

## v1.1.60 (2026-12-06)

- Se localizan las etiquetas de opciones en `RoutinePlans.describe_params()` y `FlowSteps.describe_params()` (`OPTION_DISPLAY_LABELS` / `format_option_value`: `Tacet Discord Nest` → `残像聚落`, `Nightmare Purification` → `梦魇拔除`, `Shell Credit` / `Resonator EXP` / `Weapon EXP`, `Walk` / `Yolo` / `Run in Circle`, etc.) manteniendo compatibilidad total con los JSON guardados, formateando listas limpiamente y reemplazando `Exit After Task` en la descripción de `exit_app`.
- Se añaden las 15 traducciones `zh_CN` faltantes de `CharacterCodeTab` en `i18n/zh_CN/LC_MESSAGES/ok.po` y se recompila `ok.mo`.

## v1.1.59 (2026-12-06)

- Se corrigen los bloqueos inmóviles de 5–30 s en combate cuando `CombatCheck.target_enemy()` no logra fijar objetivo pese a verse la barra de vida enemiga: tras `UNLOCKED_HEALTH_RETARGET_BURST` (`1.2s`), se reanuda el combate sin fijado con un enfriamiento de `2.5s` (`UNLOCKED_HEALTH_RETARGET_COOLDOWN`), manteniendo el límite total de 30 s sin fijar para evitar combates infinitos por falsos positivos y detectando también barras de vida de nuevas oleadas durante esperas con `check_health=False`.
- Se reduce `NightmareNestTask.target_enemy_time_out` de `10` a `5` segundos para acortar las pausas al terminar o cambiar de oleada conservando la reentrada tras recoger ecos.

## v1.1.58 (2026-12-06)

- Se corrige el bucle infinito de 30 minutos en `GardenTask` tras alcanzar el límite semanal: `is_garden_done()` ahora reconoce textos de límite alcanzado (`已达到上限`, `已達到上限`, `Limit Reached`, etc.) sin falsos positivos con `累计达到最高收益`; `is_weekly_garden_completed()` (`is_weekly_garden_progress_done()`) reconoce `[6000, 游历值]` en la pantalla de entrada para omitir jardines semanales ya completados/reclamados; y se añade `_try_exit_garden_on_abort()` antes de lanzar errores por tiempo límite o bloqueo.
- Se corrigen las 5 llamadas con múltiples argumentos estilo printf a `Mon.Logger` (`CustomFlowTask.py` y `ui_i18n_patch.py`), evitando que `TypeError: Logger.debug() takes 2 positional arguments but 3 were given` durante la recuperación tras fallos aborte los pasos restantes de `CustomFlowTask`, y se añade la prueba AST `tests/TestMonLoggerUsage.py`.
- Se refuerza `BaseWWTask.esc_world_confirm()` frente a clics de salida interrumpidos: se reemplaza la espera única de 120 s por una espera en dos fases (25 s + comprobaciones de recuperación para `exit_challenge_failed_screen()`, reintento del botón de confirmación / `gray_confirm_exit_button` y cierre de diálogo de resurrección + 60 s).

## v1.1.57 (2026-12-06)

- Se añade una comprobación previa al uso de cajas de ecos para completar la actividad diaria (`DailyTask.claim_daily_with_echo_box_topup` y `DailyTask.complete_daily_with_echo_box`): ahora **solo se abre una caja de eco cuando la tarea diaria de 180 de energía ya está completada (`180/180`) y la actividad sigue por debajo de `100`**, evitando gastar cajas si aún está en progreso (p. ej. `120/180`).
- Se corrige el recorte en `DailyTask._read_daily_points()` ampliando la zona OCR de `(0.175, 0.82, 0.285, 0.885)` a `(0.17, 0.85, 0.285, 0.935)` para leer correctamente el total inferior izquierdo, y se protege la primera fila con selección de pestaña `(0.17, 0.12)` y `_row1_is_proceed()` (plantilla `boss_proceed` + OCR `前往`/`Proceed`).

## v1.1.56 (2026-12-06)

- Se corrige el bloqueo por el cual un combate anidado desde tareas padre como `CustomFlowTask`, `MultiAccountDailyTask`, `DailyTask` o `RoutineTask` (`NightmareNestTask.combat_once()`, etc.) nunca terminaba tras derrotar a los enemigos: `TaskExecutor.sleep()` solo llamaba a `sleep_check()` en la tarea externa (`_in_combat=False`), omitiendo la comprobación de combate de la subtarea activa. Se añade `delegate_sleep_check` en `BaseWWTask`, `BaseCombatTask.combat_once`, `CustomFlowTask._run_with_shared_info` y `MultiAccountDailyTask.run_task_by_class` para reenviar tanto `sleep_check()` como `sleep_check_interval`.
- Se corrige `BaseChar._record_liberation_failure()` para evitar que `check_combat()` (> `0.6s`) reinicie el temporizador de `8.0s`: ahora `_lib_fail_last` se actualiza tras `check_combat()` con tolerancia de `2.0s` (`LIBERATION_FAIL_GAP_RESET`), y `AutoCombatTask.run_auto_combat()` captura `StuckCharTurnException` para cambiar de personaje igual que `BaseCombatTask.combat_once()`.
- Se añade `time_out=5` explícito a la espera `con_both` de `Linnai.py` dentro de `workshop_bundle/codes/Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip` (actualizando `workshop_bundle/teams.json`) para evitar esperas por defecto de 10 segundos.

## v1.1.55 (2026-12-05)

- Se corrige el fallo por el que la interfaz mostraba inglés por defecto y etiquetas sin traducir: se incluyen catálogos Qt `.qm` válidos en `i18n/qt/`, se añade `src/ui_i18n_patch.py` para establecer `zh_CN` como idioma predeterminado cuando no hay configuración previa y cargar los `.qm` desde disco evitando los offsets corruptos de `:/i18n`, se delega `CharacterCodeTab.tr()` en `translate_ui()` y se actualizan y compilan los 5 catálogos `ok.po`/`ok.mo`.
- Se corrige el cierre con `Boss claim dialog did not open` en `FarmEchoTask.farm_and_claim` tras falsas salidas de combate durante transiciones de jefe: `walk_find_echo` evita pulsar `F` si el combate se reanuda y `_open_boss_claim_dialog()` reentra inmediatamente a `combat_once()` en lugar de esperar 21s y salir del dominio.
- Se protege `BaseChar.click_liberation()` y `BaseCombatTask.combat_once()` frente a bucles sin tiempo límite en rotaciones importadas antiguas (`while not self.click_liberation()`): ejecuta `check_combat()` tras `1.5s` de fallos consecutivos y aborta el turno bloqueado (`StuckCharTurnException`) para cambiar de personaje a los `8.0s`.

## v1.1.54 (2026-12-05)

- Se refuerza la apertura del diálogo de recompensa en Desafío Semanal y Jefes (`FarmEchoTask._open_boss_claim_dialog`) para evitar fallos repetidos de `Boss claim dialog did not open`: espera de 8s tras el combate, centrado seguro de cámara cuando no se ve el cofre, parada prioritaria ante el texto de reclamo y un segundo intento de acercamiento y tecla F.
- Se mejora la recuperación al caminar hacia la recompensa en Campos Tácitos (`BaseWWTask.walk_to_treasure`, `TacetTask.clear_tacet_and_reach_reward`): detección de reanudación de combate para no quedar bloqueado 30s ante falsas salidas de combate y sustitución del error vacío `claim reward failed ()` por un motivo descriptivo.
- Se omite la reapertura redundante de F2 en `TacetTask.farm_tacet` cuando la energía restante ya registrada tras reclamar es insuficiente por más de `gap + 1`, y se evita el intercambio ping-pong subsegundo entre dos `MainDps` en `BaseCombatTask._choose_switch_target` mientras el soporte sigue bloqueado.

## v1.1.53 (2026-12-05)

- Se añade la opción **Automático (`自动`)** e interruptores independientes de **Selección automática del último dominio desbloqueado** para **Simulación (`模拟领域`)**, **Falsificación (`凝素领域`)**, **Campos Tácitos (`无音清剿`)** y **Desafío Semanal (`战歌重奏`)** en tareas individuales, diarias, rutinas (`RoutinePlans`) y flujos personalizados (`FlowSteps`), desplegando regiones colapsadas y omitiendo entradas bloqueadas (`前往`) en cuentas con distinta exploración.
- Se corrige `FarmEchoTask.farm_and_claim` para buscar y absorber ecos caídos (`_pickup_boss_echo`) antes de abrir el diálogo de recompensa en **Desafío Semanal** y **Jefe (`Boss Challenge`)** incluso fuera del modo exclusivo 4C.
- Se corrige la espera de ~33 segundos antes de salir del dominio tras reclamar la recompensa en `FarmEchoTask._confirm_boss_claim_dialog`: en la pantalla `挑战成功` se lee directamente `剩余XXX` bajo `重新挑战` sin esperar 3 timeouts de 10s en el HUD superior derecho.

## v1.1.52 (2026-12-05)

- Se corrige la lectura errónea del anillo de concierto lleno (`0.89`/`0.92`/`0.94`) en `1600×900` y `1280×720` (`BaseCombatTask.measure_con_arc`): `CON_MIN_PIXELS_PER_BIN=3` estaba fijado para `1080p` (`63px`) sin escalar con la altura del cuadro, lo que impedía cambiar desde Mornye en la rotación de taller `Aemeath_Lynae_Mornye` hasta morir todo el equipo.
- Se corrige el aplastamiento a `440px` del diálogo **Taller de equipos (`WorkshopDialog`)** y sus subdiálogos (`ExportTeamDialog`, `ImportTeamDialog`, `TeamInfoDialog`, `VariantDeleteDialog` y detalles) en `Dialog._fit()`, propagando `width` desde `TranslatedDialog.__init__` y ajustando la barra de filtros para evitar solapamientos.
- Se verifica la carga correcta de los 87 archivos ZIP incluidos del taller mediante `CustomCharLoader` y se endurece `Mornye.py` en `Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip` (`mouse_up()` en `try/finally`, actualización de `last_heavy`, límite `time_out=5` y corrección tipográfica en `click_echo()`).

## v1.1.51 (2026-12-05)

- Se añaden subformularios de configuración específicos por tarea en **Flujo personalizado (`自定义任务流`) → Ejecutar tarea (`执行任务`)** (`FlowSteps`, `CustomFlowDialog`, `CustomFlowTask`): al elegir cada tarea se muestran dinámicamente sus opciones correspondientes (igual que en la rutina diaria) para Nido de Pesadilla (`梦魇巢穴`), reclamo diario con caja de Eco, Campo Tácito (`无音清剿`), Dominio de Forgery (`凝素领域`), Simulación (`模拟领域`), Objetivos de cultivo (`培养目标自动补齐`), Desafío de Jefe (`讨伐强敌`), Desafío Semanal (`战歌重奏`) y obtención de Ecos (`刷取声骸`).
- Se actualiza `visible_param_keys`, `describe_params` y la actualización en vivo de la pestaña de información y tooltips para soportar `sub_configs` multinivel y listas de selección múltiple.
- Se corrige que `CustomFlowTask._start_client` reutilizara una ventana cerrada con `exe_full_path` obsoleto y que un fallo en `start_game` no omitiera los pasos posteriores de `login` / `switch_account` en el mismo servidor.

## v1.1.50 (2026-12-05)

- Se corrige el recuento de intentos restantes de «战歌重奏» leyendo directamente por OCR el contador `X/3` en la pantalla de selección F2 y en la pantalla de desafío para sincronizar `AccountProfileStore`, omitiendo al instante cuando ya está en `0/3`, sincronizando también desde `CultivationTask.read_goals` y evitando incrementos cuando no se gasta resina.
- Se corrige el límite diario y la continuación semanal (`RoutineTask`, `RoutinePlans`, `AccountProfileStore`): al configurar `次数 < 3` (p. ej. 1 vez al día) no se marca como completado semanal ni se fuerza `0/3` en la tarjeta hasta agotar `0/3` en el juego, y si se configura un día de inicio (p. ej. viernes) pero quedan intentos el sábado/domingo, continúa ejecutándose hasta completarlos.

## v1.1.49 (2026-12-05)

- Se corrige el bloqueo de 120 s en `ensure_main` y la caminata vacía de 30 s en `walk_to_treasure` cuando un dominio o campo tácito termina en la pantalla de **Desafío fallido (`挑战失败`)**: la detección combinada de título y botón `退出副本` sale al instante y reintenta de forma limpia.
- Se corrige el fallo de `click_configured_boss_level` al entrar a desafíos semanales (`定序诸理之律 / 天演溯心`) desde la guía F2: desambiguación de `team_close` frente al mapa, ampliación del área OCR de dificultad, selección alternativa de nivel cercano y soporte directo para desafío individual preseleccionado.
- Se sincroniza el framework `Mon-script` a `v3.0.19-mon1` (fusionando `ok-script` hasta `d78b67e`: parámetros de región en `find_one`, corrección de herencia ACL en plugins de Windows, refactorización del overlay Win32 GDI, arrastre unificado en `drag.py`, texto enriquecido en diálogos y soporte de Child Session) y se avanza `.upstream-anchor` a `be7c3431`.
- Se refuerza la privacidad y humanización: enmascaramiento de cuentas en avisos de error de sincronización, códigos de canje enmascarados en logs y variación aleatoria en la cadencia de teclado y esperas.

## v1.1.48 (2026-12-05)

- Se añade el canje automático de múltiples códigos (`DailyTask.redeem_codes` y `src/task/routine/RedeemCodes.py`): navega por ESC → Ajustes → Otros ajustes, localiza la fila de código de canje (CN/TW/EN), introduce cada código mediante portapapeles (restaurando el contenido previo) o teclado, registra por cuenta los códigos ya canjeados/caducados (`configs/RedeemCodesHistory.json`) y recoge automáticamente el correo tras un canje exitoso.
- Se integra **`使用兑换码`** en la rutina diaria (`RoutinePlans`/`RoutineTask`) y en el flujo personalizado (`FlowSteps`/`CustomFlowTask`, tanto como paso independiente como dentro de «Ejecutar tarea»), con cuadro multilínea y registro en el reporte diario.

## v1.1.47 (2026-12-05)

- Se corrige el error `TypeError: lambda1() takes no arguments (1 given)` en las compilaciones portátiles y sin conexión generadas con Cython (`binding=False`), donde las señales Qt (`clicked`, `currentIndexChanged`, `textChanged`, `refresh_requested`) pasaban argumentos a ranuras `lambda:` sin parámetros (se actualizan las 27 conexiones en `DailyReportTab`, `MultiAccountConfigTab`, `CustomFlowDialog`, `RoutinePlanDialog`, `TaskMonitorTab` y `CharacterCodeTab` a `lambda *_: ...` y se añade una comprobación AST anti-regresión).

## v1.1.46 (2026-12-05)

- Se rediseña la pestaña de estadísticas diarias (`DailyReportTab`) como un panel de tarjetas multicuenta respaldado por `AccountProfileStore` (`configs/AccountProfiles.json`), mostrando cuenta, servidor, estado, apodo del juego, nivel de Unión, UID (con copia rápida), placas de oleaje en tiempo real y cuenta regresiva de recarga (estimación 1 cada 6 min hasta 240, con sincronización opcional por `token` de KuroBBS para CN), actividad diaria, jefe semanal restante (`X/3`), jardín semanal, registros diarios y un panel desplegable de detalle e historial de 30 días.
- Se integran ganchos automáticos de captura durante la ejecución: lectura/consumo de resistencia, actividad diaria, jefes semanales, jardín semanal y captura ESC en el cambio de cuenta o primer ingreso al mundo (`capture_profile_if_incomplete`, compatible con CN, TW y EN).
- Se añade importación automática de solo lectura desde la caché local del lanzador (`KR_G152` y `KR_G153`, extrayendo únicamente identificadores enmascarados sin guardar `oauthCode`), coincidencia flexible en inicio de sesión (`account_key_matches`) y diálogos de selección en `MultiAccountConfigTab` y `DailyReportTab`.

## v1.1.45 (2026-12-05)

- Se añade el reclamo de recompensas y la contabilidad real de consumo de resistencia (60 por reclamo, con soporte para confirmación simple o doble, espera de resistencia y sonda de `CultivationTask`) en desafíos de jefe y semanales (`FarmEchoTask.farm_and_claim`).
- Se añade en la rutina diaria el paso independiente **«刷4C声骸»** (sin coste de resistencia) con selector combinado de jefes de desafío y semanales y contador de repeticiones configurable.
- Se habilita **«刷4C声骸»** (con selector de jefe y repeticiones) en el paso «Ejecutar tarea» del flujo personalizado.

## v1.1.44 (2026-12-05)

- Se corrige un fallo de orden de decoradores en Cython en `BaseCombatTask._con_polar_grid` (`@staticmethod` sobre `@functools.lru_cache`), que rompía `measure_con_arc` en los módulos compilados.

## v1.1.43 (2026-12-05)

- Se corrige la importación faltante de `CharRevivedException` en `DomainTask.py` que impedía la compilación nativa con Cython en el flujo de lanzamiento portátil y causaba `NameError` al recuperarse tras morir en dominios.

## v1.1.42 (2026-12-05)

- Se elimina el actualizador independiente heredado (`MonsterUpdate.exe` y `py7zr`) en favor de PyAppify; se unifica la inicialización en `src/bootstrap.py` y se migran las extensiones a `Mon.hooks` (`v3.0.18-mon1`).
- Se refuerzan el inicio totalmente automático, la selección de servidor, AK Accelerator y el inicio/cambio de sesión (incluidos reinicios por actualización y reparación de recursos, y aislamiento de fallos por cuenta en flujos multi-cuenta).
- Se refuerzan el combate automático, la detección de muerte/resurrección (incluida la ventana de resurrección inmediata tras derrota total y el reingreso a dominios sin pérdida de conteo) y la recuperación en tiempo de ejecución.
- Se refuerzan el aprovechamiento de la resina/vitalidad, la espera hasta desbloquear una carrera adicional, los reinicios diarios/semanales a las 04:00 y la protección frente a bloqueos en `GardenTask`.

## v1.1.41 (2026-12-04)

- Se corrige que una muerte se tratara como una salida normal de combate cuando la ventana de resurrección aparece después de la comprobación de «fuera de combate». Ahora `combat_once` vuelve a buscar la ventana de resurrección en la ruta de salida anómala (con una espera mayor y doble confirmación de que el personaje no está en el equipo), ejecuta la resurrección y reanuda la tarea en lugar de dirigirse a reclamar la recompensa y fallar con «debes estar en el mundo abierto y en un equipo». Las salidas normales de combate (personaje aún en el equipo) no se ven afectadas.
- Se corrige que el paso de inicio de sesión empezara a seleccionar la cuenta mientras el lanzador aún descargaba actualizaciones o mostraba una pantalla de transición en negro, lo que terminaba en «cuenta no encontrada en la lista». Cuando el estado del juego indica login, el flujo espera ahora (hasta 600 s) a que aparezca una pantalla de inicio de sesión usable antes de seleccionar, evitando confundir marcas de agua o fotogramas negros con una lista de cuentas.

## v1.1.40 (2026-12-04)

- Se corrige un error por el que desactivar «Iniciar automáticamente el juego al ejecutar tareas» también bloqueaba el paso «Iniciar juego» dentro de los flujos personalizados. El interruptor ahora solo suprime el lanzamiento previo del framework; los lanzamientos explícitos dentro de la tarea (paso `start_game` del flujo personalizado y la recuperación tras una actualización-reinicio) siempre se ejecutan. Antes el flujo imprimía `Starting <server> client` pero nunca iniciaba el juego, y el OCR esperaba una imagen que no aparecía.

## v1.1.39 (2026-12-04)

- Se sustituye el vigilante de cambio forzado de v1.1.38 por una recuperación que no altera la rotación de combate: el tiempo de espera de concerto de Linnai sigue registrando el valor medido y una captura, pero la rotación original continúa.
- Se añade autorrecuperación en tiempo de ejecución: si después de una entrada la imagen permanece totalmente invariable durante 5 segundos, se considera un fotograma obsoleto/congelado; se reactiva la ventana del juego, se reconstruye la captura (con enfriamiento) y se registra el evento con una captura. Si se pierde el foco, se liberan las teclas/botones retenidos antes de reintentar.
- Se añade un reinicio suave conservador de 20 segundos sin progreso: cuando el combate no muestra cambio de personaje ni animación de liberación, el script libera las entradas retenidas y reinicia la tarea de combate en lugar de forzar un cambio de personaje o de curandero.

## v1.1.38 (2026-12-04)

- Se corrigió el bloqueo de rotación que podía aparecer después de la liberación de Linnai: una lectura tardía o ilegible del anillo de concerto ya no provoca un segundo intento de liberación. El tiempo de espera agotado registra el valor medido y guarda una captura antes de entregar el campo al siguiente personaje.
- Se añadió un vigilante de rotación conservador de 15 segundos al combate automático. Si el mismo personaje permanece en campo sin cambio ni animación de liberación, el script fuerza el cambio y guarda una captura en lugar de esperar a que el usuario cambie de personaje manualmente.

## v1.1.37 (2026-12-04)

- Se añadieron registros de diagnóstico estructurados en el inicio/cambio de cuenta de flujos personalizados, la verificación de cuenta, la recuperación tras reinicios por actualización y la reparación por validación de recursos. Ahora se registran la cuenta objetivo/actual, la etapa, la decisión y el tipo de excepción para diagnosticar el próximo fallo sin conjeturas.
- Las capturas de diagnóstico ahora registran su ruta guardada. Los registros de fotogramas vacíos incluyen la duración y la reanudación; los registros de omisión del arranque previo indican la tarea y el flujo; los errores de combate automático registran el tipo de excepción y la traza sin desactivar el interruptor del usuario.

## v1.1.36 (2026-12-04)

- Se corrigió el error `AttributeError: 'CustomFlowTask' object has no attribute '_login_target_account_once'` en los pasos de inicio de sesión/cambio de cuenta de los flujos personalizados desde v1.1.33. CustomFlowTask ahora delega ese método auxiliar a RoutineTask, por lo que la selección de cuenta vuelve a funcionar.
- Un fallo de inicio de sesión o cambio de cuenta ahora cancela todos los pasos restantes, en lugar de ejecutar tareas diarias con cualquier cuenta recordada que esté activa. Además, `run_task` compara la cuenta del código de características con la cuenta objetivo antes de ejecutar.

## v1.1.35 (2026-12-04)

- Se añadió una opción en Basic Options, "Iniciar Juego Automáticamente al Iniciar una Tarea" (grupo Game, activada por defecto), que controla si F9/ejecutar tarea inicia previamente Wuthering Waves. Al desactivarla, ninguna entrada de ejecución de tareas realiza el inicio previo; el cliente debe iniciarlo el paso `start_game` del flujo personalizado o el usuario manualmente. Este interruptor tiene prioridad sobre "Iniciar Juego Automáticamente al Iniciar la App"; al desactivarlo, el inicio automático al abrir la app también se omite.

## v1.1.34 (2026-12-04)

- Se corrigieron los flujos personalizados que colocan pasos de AK antes de `start_game`: F9/ejecutar tarea ya no inicia el juego previamente desde el marco, de modo que AK se ejecuta primero y el paso `start_game` del flujo lanza el cliente. Si hay pasos que no son de AK antes de `start_game`, se conserva el comportamiento original de inicio previo.
- Se aclara la diferencia entre "Auto Start Game When App Starts" (solo afecta al inicio de la aplicación) y la ruta independiente de inicio usada por F9/ejecutar tarea.

## v1.1.33 (2026-12-03)

- Se corrigió el error de compilación de v1.1.32: la prueba de guarda de recuperación de recursos llamaba a `inspect.getsource` sobre clases cargadas desde módulos `.pyd` compilados, que no conservan el código fuente. Ahora lee el archivo fuente conservado y extrae la definición de la clase con AST, de modo que las compilaciones sin conexión y portátil vuelven a pasar. Sin cambios funcionales.

## v1.1.32 (2026-12-03)

- Detect the in-game "resource verification failed, restart to repair" dialog: confirm it, wait for the launcher to repair and restart the game (never force-launch or kill it), verify the target account by feature code, then retry the interrupted step once.
- Add a foreground-focus guard that restores the game window before clicks/keys when an AK or update window steals focus; log both windows and save a desktop screenshot when recovery fails.
- Add throttled diagnostics for empty/invalid frames, missing OCR frames, capture rebuilds and lost focus; screenshots go to `screenshots/diagnostics/`.
- Remove script-side triggers for repeated resource checks: pass `-krqlv` only when the launcher UI state agrees with its download manifest (no guessed `hd` fallback), and close the game window gracefully before switching clients.
- Limit OpenCV/OpenBLAS to one thread in CI tests to avoid intermittent native access violations.

## v1.1.31 (2026-12-03)

- Se corrigió el error de compilación de v1.1.30: tras la refactorización de reintentos tras una actualización, el manejo de la pantalla de acceso del lanzador se movió a `_login_target_account`, pero una prueba de guarda de código seguía comprobando su ubicación anterior en `_login_step`, lo que hacía fallar las compilaciones sin conexión y portátil. La prueba ahora apunta al método nuevo; no hay cambios funcionales.

## v1.1.30 (2026-12-03)

- Se ajustó la corrección de inicio de sesión tras una actualización: si el cliente reinicia y entra directamente al mundo y la asociación por código de función confirma que la cuenta actual es la cuenta objetivo, se omite el cambio de cuenta y se continúa con las tareas. Solo si no se puede identificar la cuenta o es otra distinta se vuelve a la pantalla de acceso para seleccionarla de nuevo.
- Se corrigió que el combate automático se desactivara solo: un error no controlado en una tarea desencadenante hacía que el ejecutor llamara a disable() y guardara el interruptor como desactivado. Ahora se registra el error y se reinicia el estado de combate, conservando la preferencia del usuario.

## v1.1.29 (2026-12-03)

- Se corrigió la selección de cuenta cuando una actualización reinicia el juego durante el inicio de sesión: se descarta la pantalla obsoleta (detectando el diálogo de actualización o un cambio de ventana de acceso) y se repite la regla "elegir directamente si existe el selector de cuentas; si no, cambiar de cuenta" antes de confirmar cualquier acceso. Si el reinicio entra automáticamente al mundo, se vuelve a la pantalla de acceso en lugar de aceptar la cuenta recordada. Los reinicios repetidos se reintentan un número limitado de veces y se informan explícitamente, en vez de tratarlos como un error de acceso.

## v1.1.28 (2026-12-03)

- Se añadieron los mismos pasos "Iniciar AK Accelerator" y "Detener AK Accelerator" a los flujos personalizados. Colócalos en cualquier punto entre iniciar sesión, iniciar el juego y ejecutar tareas para controlar la aceleración de cada flujo; cada paso puede limitarse al servidor global, al chino o a cualquier servidor. El servidor elegido en el flujo tiene prioridad y una aceleración ya activa no se inicia dos veces.

## v1.1.27 (2026-12-03)

- Se añadieron dos pasos opcionales al plan de rutina diaria: "Iniciar AK Accelerator" y "Detener AK Accelerator". Colócalos en cualquier punto del plan para decidir cuándo acelerar Wuthering Waves Global (gameid 4642) y cuándo detener la aceleración y la temporización y cerrar AK. Cada paso puede limitarse al servidor global, al chino o a cualquier servidor; los fallos solo se registran y no interrumpen el plan. El interruptor global de aceleración automática sigue igual y no se inicia dos veces una aceleración ya activa.

## v1.1.26 (2026-12-03)

- Se añadió el interruptor "Auto Accelerate Global Server with AK" (desactivado por defecto): al ejecutar una tarea del servidor global, el bot inicia automáticamente el acelerador AK y acelera Wuthering Waves Global con un clic mediante el protocolo `ak://-oneaccel` (gameid 4642); al terminar la tarea, detiene la aceleración y el temporizador y cierra AK. Los fallos solo se registran en el log y nunca interrumpen la tarea.

## v1.1.25 (2026-12-02)

- Se añadió el interruptor "Fallback Domain Region If Not Found" (desactivado por defecto): cuando la mazmorra de Simulación/Forja no se encuentra en la región elegida (por ejemplo, mapa sin desbloquear), el bot prueba el mismo material/tipo de arma en las demás regiones y solo omite el paso si no encuentra ninguna.

## v1.1.24 (2026-12-02)

- Corrección de las tareas programadas que heredaban el flujo/servidor de la tarea anterior: las opciones temporales se limpian al abrir el diálogo y se consumen una sola vez al generar el XML, evitando que la tarea de las 21:30 ejecute silenciosamente el flujo "国服清体力" anterior con el servidor 国服.

## v1.1.23 (2026-12-02)

- Corrección del doble inicio del cliente tras una actualización: al confirmar "actualización completada, el juego se reiniciará", se espera a que vuelva la ventana o el proceso del juego y solo se inicia manualmente si no queda ningún proceso del cliente.

## v1.1.22 (2026-12-02)

- Corrección de compilación para v1.1.21: la corrección de rondas ya no extrae el bucle de recuperación a un método aparte, por lo que las pruebas de guardia del código vuelven a pasar y ambos archivos se generan correctamente.

## v1.1.21 (2026-12-02)

- Se corrige que las mazmorras ejecutaran el doble del número configurado: las reentradas tras fallos (F no encontrado, fallo al reclamar o muerte) conservan las rondas ya completadas, y la última usa recompensa sencilla.
- Los resultados de la rutina se reinician en cada ejecución, de modo que los flujos personalizados que reutilizan la misma rutina ya no acumulan tres copias ni informan 12/12 para cinco pasos.

## v1.1.20 (2026-12-02)

- Las tareas diarias ahora recurren a Supresión Tácita cuando Objetivo de mejora no está disponible en configuraciones regionales que no sean chino simplificado.
- La actividad diaria superior a 100 ya no se limita, por lo que el complemento de la caja de eco y la comprobación de recompensas siguen siendo correctos en días ya completados.
- La detección de la tarjeta mensual ya no confunde la pantalla de correo.
- Omitir diálogos de misión y limpiar el combate ya no interfieren con el aviso de resurrección; un aviso persistente activa correctamente la recuperación.
- La recolección de ecos en mundo abierto reanuda en el jefe tras resurregir, sin contar rondas extra ni abortar cuando el teletransporte al jefe está desactivado.
- El inicio de sesión multicuenta abre el panel de cuentas una vez desde la pantalla de título e ignora el asterisco de la cadena de versión al detectar la lista de cuentas.
- El marco integrado queda fijado a Mon-script 3.0.17-mon1, igual que la etiqueta del fork renombrado.

## v3.8.1 (2026-11-14)

- Se corrigió que las tareas iniciadas desde la línea de comandos (`-t`/`-e`) no se ejecutaran tras iniciar el juego.
- Menús desplegables y filtrado de la lista de tareas más fluidos.

## v3.8.0-beta.1 (2026-11-12)

- Se añadió la automatización del combate de Lily.
- Se añadió el reconocimiento del aspecto alternativo de Hiyuki.
- Se cierran automáticamente las introducciones opcionales de personajes al reiniciar un desafío del Abismo.
- Las notas se muestran en el idioma seleccionado de la interfaz, o en inglés si no hay traducción.
- Se añadió el gestor independiente de actualizaciones PyAppify.

## v3.7.20 (2026-11-11)

- Se añadieron los archivos portátiles de la aplicación.
- Se limitan los repositorios de actualización a las 30 versiones más recientes.
- Se añadieron las opciones por cuenta en la interfaz multicuenta integrada.
- Se corrigieron problemas con la automatización del combate de Zani.
- Se corrigieron problemas con el inicio de desafíos desde la pantalla de equipo.
- Las versiones portátiles se distribuyen sin instaladores ni firma de código.

## v3.7.20-beta.8 (2026-11-11)

- Las versiones portátiles se distribuyen sin instaladores ni firma de código.

## v3.7.20-beta.7 (2026-11-11)

- Los archivos portátiles del servidor chino se distribuyen mediante MirrorChyan.

## v3.7.20-beta.6 (2026-11-11)

- Se añadieron las opciones por cuenta en la interfaz multicuenta integrada.
- Se corrigieron problemas con la automatización del combate de Zani.
- Se corrigieron problemas con el inicio de desafíos desde la pantalla de equipo.

## v3.7.20-beta.5 (2026-11-10)

- Se limitan los repositorios de actualización a las 30 versiones más recientes.

## v3.7.20-beta.4 (2026-11-10)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.20-beta.3 (2026-11-10)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.20-beta.2 (2026-11-10)

- Se añadieron los archivos portátiles de la aplicación.

## v3.7.20-beta.1 (2026-11-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.19 (2026-11-05)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.18 (2026-11-04)

- Las actualizaciones de la aplicación se comprueban solo después de cerrar el juego.

## v3.7.17 (2026-11-04)

- Se eliminó la pestaña antigua de configuración multicuenta.
- Se eliminaron los enlaces de patrocinio.

## v3.7.16 (2026-11-04)

- Se eliminaron los enlaces de descarga y comunidad de la interfaz.
- Se actualizaron las instrucciones de instalación desde el código fuente.

## v3.7.15 (2026-11-04)

- Se eliminó la pestaña antigua de código de personajes.

## v3.7.14 (2026-11-04)

- Se mejoró la automatización del combate de personajes.
- Se mejoró el reconocimiento de personajes.
- Se corrigieron problemas con evitar interacciones con Llaves del Corazón al recoger objetos.
- Se actualizaron los enlaces de descarga.
- Se añadió la interfaz Qt con tareas agrupadas e iconos del juego adaptados al tema.
- Se actualizó el icono para omitir diálogos.

## v3.7.14-beta.7 (2026-11-03)

- Se actualizó el icono para omitir diálogos.

## v3.7.14-beta.6 (2026-11-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.14-beta.5 (2026-11-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.14-beta.4 (2026-11-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.14-beta.3 (2026-11-03)

- Se añadió la interfaz Qt con tareas agrupadas e iconos del juego adaptados al tema.

## v3.7.14-beta.2 (2026-11-01)

- Se actualizaron los enlaces de descarga.

## v3.7.14-beta.1 (2026-11-01)

- Se mejoró la automatización del combate de personajes.
- Se mejoró el reconocimiento de personajes.
- Se corrigieron problemas con evitar interacciones con Llaves del Corazón al recoger objetos.

## v3.7.13 (2026-10-30)

- Se añadió el desafío automático de la final de Eliminación Tácita para mejorar la puntuación.
- Se corrigieron problemas con la detección de combate en el Abismo tras desaparecer el aviso inicial.

## v3.7.13-beta.1 (2026-10-29)

- Se corrigieron problemas con la detección de combate en el Abismo tras desaparecer el aviso inicial.

## v3.7.12 (2026-10-28)

- Se añadió la automatización de Eliminación Tácita.
- Se corrigieron problemas con el reconocimiento de la interfaz de Suisui en pantallas ultrapanorámicas.
- Se corrigieron problemas con el reinicio del estado de tareas de combate único antes de repetirlas.
- Se corrigieron problemas con evitar interacciones con Llaves del Corazón al recoger objetos.
- Se añadió la consulta de descripciones de equipos tras importarlos.
- Se añadió la detección y exportación del equipo actual.
- Se mejoró la automatización del combate de Roccia.

## v3.7.12-beta.2 (2026-10-28)

- Se corrigieron problemas con el reinicio del estado de tareas de combate único antes de repetirlas.
- Se corrigieron problemas con evitar interacciones con Llaves del Corazón al recoger objetos.
- Se añadió la consulta de descripciones de equipos tras importarlos.
- Se añadió la detección y exportación del equipo actual.
- Se mejoró la automatización del combate de Roccia.

## v3.7.12-beta.1 (2026-10-27)

- Se añadió la automatización de Eliminación Tácita.
- Se corrigieron problemas con el reconocimiento de la interfaz de Suisui en pantallas ultrapanorámicas.

## v3.7.11 (2026-10-25)

- Se añadió la detección automática de calidad de los recursos del juego.
- Se corrigieron problemas con la selección del atacante principal en equipos con dos sanadores.
- Se añadió la configuración de tareas por cuenta.
- Se añadió la automatización del combate de Lingyang, Aalto, Lumi, Yangyang.
- Se corrigieron problemas con los iconos de salto tintados y las confirmaciones de misiones en pantallas ultrapanorámicas.

## v3.7.11-beta.3 (2026-10-25)

- Se corrigieron problemas con los iconos de salto tintados y las confirmaciones de misiones en pantallas ultrapanorámicas.

## v3.7.11-beta.2 (2026-10-24)

- Se añadió la configuración de tareas por cuenta.
- Se añadió la automatización del combate de Lingyang, Aalto, Lumi, Yangyang.

## v3.7.11-beta.1 (2026-10-23)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.10 (2026-10-23)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.9 (2026-10-23)

- Se corrigieron problemas con los errores de acceso al Taller y los enlaces obsoletos.

## v3.7.8 (2026-10-23)

- Se actualizó el Taller de equipos personalizados.

## v3.7.7 (2026-10-22)

- Se añadió la automatización del combate de Suoming.

## v3.7.6 (2026-10-21)

- Se añadieron los métodos de captura HDR y Auto HDR.
- Se mejoró la liberación del ataque cargado mejorado de Buling según la barra de adivinación.
- Se corrigieron problemas con el reinicio del estado de combate automático al desactivar o reiniciar.
- Se actualizaron las traducciones de personajes y tareas.
- Se mejoró el tiempo en campo y la prioridad de cambio de los sanadores.
- Se añadió el desplazamiento de descripciones largas de equipos.

## v3.7.5 (2026-10-08)

- Se mejoró el centrado de cámara antes de moverse para recoger Ecos.
- Se corrigieron problemas con la entrada de Aemeath sin Intro en equipos con dos apoyos.
- Se corrigieron problemas con la confusión del vuelo de Mornye con un derribo.
- Se mejoró la selección de objetivos, los tiempos de reutilización y los cambios en combate.
- Se mejoró la automatización del combate de Hsin.

## v3.7.4 (2026-10-05)

- Se corrigieron problemas con el farmeo de Ecos de jefes de coste 4.
- Se añadió la automatización del combate de la forma Electro de Rover.
- Se corrigieron problemas con las estadísticas de Ecos por hora tras las tareas diarias.

## v3.7.3 (2026-10-03)

- Se actualizó la mejora de Ecos por lotes.
- Se corrigieron problemas con la reanudación del farmeo tras morir un personaje.
- Se añadió la teleportación directa a jefes de Pesadilla especiales.
- Se corrigieron problemas con el farmeo de asentamientos de Pesadilla.

## v3.7.2 (2026-10-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.7.1 (2026-10-01)

- Se actualizaron los argumentos de inicio del juego configurados.
- Se actualizó el farmeo de Campos Tácitos.
- Se añadió la automatización del combate de Hsin.

## v3.7.0 (2026-10-01)

- Se actualizó la compatibilidad con la versión 3.7 del juego.
- Se corrigieron problemas con el inicio de sesión y cambio de varias cuentas.
- Se corrigieron problemas con la automatización del combate de Ciaccona.
- Se añadió el cambio entre código de equipo importado e integrado.
- Se corrigieron problemas con la detección de botones de confirmación.
- Se añadió la exploración, búsqueda e importación de equipos del Taller.
- Se corrigieron problemas con el estado final tras completar las tareas diarias de todas las cuentas.

## v3.6.9-beta.1 (2026-09-25)

- Se corrigieron problemas con la detección de botones de confirmación.
- Se añadió la exploración, búsqueda e importación de equipos del Taller.
- Se corrigieron problemas con el estado final tras completar las tareas diarias de todas las cuentas.

## v3.6.8 (2026-09-11)

- Se añadió la automatización del combate de Jingran.
- Se actualizó la automatización del combate de Zani, Phoebe, Rover.

## v3.6.7 (2026-09-06)

- Se mejoró la automatización del combate de Lucy, Rebecca, Mornye.
- Se corrigieron problemas con la apertura y navegación de la Guía.
- Se mejoró la prevención de movimientos no deseados del ratón.
- Se añadió la automatización del combate de Lingyang.
- Se añadió el reconocimiento de personajes.
- Se mejoró el inicio de sesión automático.

## v3.6.7-beta.2 (2026-09-05)

- Se añadió la automatización del combate de Lingyang.
- Se añadió el reconocimiento de personajes.

## v3.6.7-beta.1 (2026-08-29)

- Se mejoró la automatización del combate de Lucy, Rebecca, Mornye.
- Se corrigieron problemas con la apertura y navegación de la Guía.
- Se mejoró la prevención de movimientos no deseados del ratón.

## v3.6.6 (2026-08-27)

- Se corrigieron problemas con el manejo de enlaces de equipos del Taller.

## v3.6.6-beta.1 (2026-08-25)

- Se corrigieron problemas con el manejo de enlaces de equipos del Taller.

## v3.6.5 (2026-08-24)

- Se corrigieron problemas con la apertura y navegación de la Guía.
- Se mejoró la automatización del combate de Qingxiao, Zani, Phoebe, Rover.

## v3.6.4 (2026-08-21)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.6.3 (2026-08-21)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.6.2 (2026-08-20)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.6.1 (2026-08-20)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.6.0 (2026-08-20)

- Se actualizó la compatibilidad con la versión 3.6 del juego.
- Se añadió la automatización del combate de Qingxiao.
- Se mejoró la gestión de equipos personalizados.
- Se añadió la eliminación de equipos personalizados.
- Se corrigieron problemas con las carpetas ilegibles de equipos personalizados.
- Se corrigieron problemas con la inicialización de la forma Aero de Rover.
- Se actualizó la fusión de Ecos por lotes.
- Se mejoró el inicio de desafíos desde la pantalla de equipo.

## v3.5.32 (2026-08-18)

- Se añadió el Taller de equipos personalizados.
- Se añadió el reintento de asentamientos de Pesadilla si no se recoge el Eco.
- Se actualizaron los enlaces de descarga.
- Se mejoró la gestión de equipos personalizados.
- Se corrigieron problemas con los fallos de inicio por DLL ausentes.

## v3.5.32-beta.2 (2026-08-18)

- Se mejoró la gestión de equipos personalizados.

## v3.5.32-beta.1 (2026-08-18)

- Se añadió el Taller de equipos personalizados.
- Se añadió el reintento de asentamientos de Pesadilla si no se recoge el Eco.
- Se actualizaron los enlaces de descarga.

## v3.5.31 (2026-08-17)

- Se actualizó el lanzador.
- Se corrigieron problemas con el inicio de la aplicación.

## v3.5.30 (2026-08-17)

- Se mejoró la interfaz de la aplicación.

## v3.5.29 (2026-08-17)

- Se dejan de comprobar actualizaciones a través del lanzador antiguo.

## v3.5.28 (2026-08-17)

- Se añadió la selección de jefes semanales de nivel 90.
- Se mejoró la automatización del combate de Zani, Phoebe, Rover.
- Se añadió la mejora de Ecos con varias resoluciones.
- Se añadió la fusión de Ecos en pantallas 21:9.
- Se corrigieron problemas con el bloqueo de Aemeath al esperar la Intro de un sanador.
- Se añadieron las tareas personalizadas activadas por defecto.
- Se actualizaron los enlaces de descarga.
- Se actualizaron las instrucciones de instalación desde el código fuente.
- Se mejoró la automatización del combate de Zani, Phoebe.
- Se mejoró el tamaño de descarga de la versión portátil.
- Se añadió el enlace web del lanzador.

## v3.5.28-beta.9 (2026-08-16)

- Se añadió el enlace web del lanzador.

## v3.5.28-beta.8 (2026-08-16)

- Se mejoró el tamaño de descarga de la versión portátil.

## v3.5.28-beta.7 (2026-08-16)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.28-beta.6 (2026-08-16)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.28-beta.5 (2026-08-10)

- Se mejoró la automatización del combate de Zani, Phoebe.

## v3.5.28-beta.4 (2026-08-09)

- Se añadieron las tareas personalizadas activadas por defecto.
- Se actualizaron los enlaces de descarga.
- Se actualizaron las instrucciones de instalación desde el código fuente.

## v3.5.28-beta.3 (2026-08-08)

- Se corrigieron problemas con el bloqueo de Aemeath al esperar la Intro de un sanador.

## v3.5.28-beta.2 (2026-08-08)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.28-beta.1 (2026-08-08)

- Se añadió la selección de jefes semanales de nivel 90.
- Se mejoró la automatización del combate de Zani, Phoebe, Rover.
- Se añadió la mejora de Ecos con varias resoluciones.
- Se añadió la fusión de Ecos en pantallas 21:9.

## v3.5.27 (2026-08-06)

- Se añadió la automatización del Jardín en pantallas ultrapanorámicas.
- Se mejoró la automatización del combate de Aemeath, Denia, Chisa.
- Se mejoró la automatización del combate de Aemeath, Denia, Suisui.
- Se añadió el cambio a un sanador antes del combate.

## v3.5.27-beta.5 (2026-08-05)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.27-beta.4 (2026-08-05)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.27-beta.3 (2026-08-05)

- Se añadió la automatización del Jardín en pantallas ultrapanorámicas.
- Se mejoró la automatización del combate de Aemeath, Denia, Chisa.
- Se mejoró la automatización del combate de Aemeath, Denia, Suisui.
- Se añadió el cambio a un sanador antes del combate.

## v3.5.26-beta.1 (2026-08-04)

- Se añadió la automatización del Jardín en pantallas ultrapanorámicas.
- Se mejoró la automatización del combate de Aemeath, Denia, Chisa.

## v3.5.25 (2026-08-03)

- Se mejoró la automatización del combate de Suisui.
- Se añadió la compatibilidad con pantallas 21:9.
- Se mejoró la compatibilidad con pantallas 21:9.
- Se añadió el inicio de sesión en pantallas 21:9.
- Se corrigieron problemas con los bucles de ataque cargado de Aemeath por mantener pulsado el cambio.
- Se mejoró la automatización del combate de la nueva forma de Yangyang.
- Se mejoró la interfaz de la aplicación.

## v3.5.25-beta.11 (2026-08-02)

- Se mejoró la automatización del combate de la nueva forma de Yangyang.

## v3.5.25-beta.10 (2026-08-02)

- Se corrigieron problemas con los bucles de ataque cargado de Aemeath por mantener pulsado el cambio.

## v3.5.25-beta.9 (2026-08-02)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.25-beta.8 (2026-08-02)

- Se añadió el inicio de sesión en pantallas 21:9.

## v3.5.25-beta.7 (2026-08-01)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.25-beta.6 (2026-08-01)

- Se mejoró la compatibilidad con pantallas 21:9.

## v3.5.25-beta.5 (2026-07-31)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.25-beta.4 (2026-07-31)

- Se mejoró la automatización del combate de Suisui.
- Se añadió la compatibilidad con pantallas 21:9.

## v3.5.24-beta.3 (2026-07-31)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.24-beta.2 (2026-07-31)

- Se añadió la compatibilidad con pantallas 21:9.

## v3.5.24-beta.1 (2026-07-30)

- Se mejoró la automatización del combate de Suisui.

## v3.5.23 (2026-07-30)

- Se mejoró la automatización del combate de Suisui.
- Se mejoró la automatización del combate de la nueva forma de Yangyang.

## v3.5.22 (2026-07-30)

- Se corrigieron problemas con el farmeo de Campos Tácitos.

## v3.5.21 (2026-07-30)

- Se corrigieron problemas con la automatización del combate de la nueva forma de Yangyang.
- Se añadió la automatización del combate de Suisui.
- Se mejoró la automatización del combate de Suisui.
- Se mejoró el farmeo de Nidos de Pesadilla.

## v3.5.20 (2026-07-29)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.19 (2026-07-27)

- Se corrigieron problemas con las ventanas emergentes que impedían entrar a desafíos.
- Se añadieron los avisos de configuración diaria no válida.
- Se corrigieron problemas con la tarea semanal del Jardín.
- Se eliminó la tarea automática antigua de modo roguelike.

## v3.5.19-beta.1 (2026-07-26)

- Se corrigieron problemas con las ventanas emergentes que impedían entrar a desafíos.
- Se añadieron los avisos de configuración diaria no válida.

## v3.5.18 (2026-07-26)

- Se actualizó el lanzador.
- Se mejoró la ejecución de tareas diarias.

## v3.5.17 (2026-07-25)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.5.16 (2026-07-25)

- Se añadió el inicio del juego al ejecutar la aplicación por primera vez.

## v3.5.15 (2026-07-25)

- Se añadió el farmeo de jefes de coste 4 tras las tareas diarias.
- Los Nidos de Pesadilla se ejecutan antes de gastar la energía diaria.
- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.5.15-beta.2 (2026-07-24)

- Los Nidos de Pesadilla se ejecutan antes de gastar la energía diaria.

## v3.5.15-beta.1 (2026-07-24)

- Se añadió el farmeo de jefes de coste 4 tras las tareas diarias.

## v3.5.14 (2026-07-24)

- Se añadió la fusión automática de más de 1.000 Ecos descartados.

## v3.5.13 (2026-07-24)

- Se corrigieron problemas con el icono de la aplicación en el lanzador.

## v3.5.12 (2026-07-23)

- Se añadió el icono de la aplicación en el lanzador.

## v3.5.11 (2026-07-23)

- Se mejoró la salida de instancias de Pesadilla al cumplir el objetivo diario de Ecos.
- Se corrigieron problemas con la automatización del combate de Phoebe, Zani.
- Se actualizaron los nombres de formas y variantes de personajes.
- Se corrigieron problemas con el salto de diálogos y misiones.
- Se corrigieron problemas con el farmeo diario con menos de 240 de energía.
- Se mejoró la interfaz de la aplicación.
- Se corrigieron problemas con los nombres de formas y variantes de personajes.
- Se mejoró la tarea semanal del Jardín.

## v3.5.11-beta.3 (2026-07-22)

- Se mejoró la salida de instancias de Pesadilla al cumplir el objetivo diario de Ecos.
- Se corrigieron problemas con la automatización del combate de Phoebe, Zani.
- Se actualizaron los nombres de formas y variantes de personajes.
- Se corrigieron problemas con el salto de diálogos y misiones.
- Se corrigieron problemas con el farmeo diario con menos de 240 de energía.
- Se mejoró la interfaz de la aplicación.

## v3.5.10-beta.2 (2026-07-22)

- Se corrigieron problemas con el salto de diálogos y misiones.
- Se corrigieron problemas con el farmeo diario con menos de 240 de energía.

## v3.5.10-beta.1 (2026-07-20)

- Se mejoró la salida de instancias de Pesadilla al cumplir el objetivo diario de Ecos.
- Se corrigieron problemas con la automatización del combate de Phoebe, Zani.
- Se actualizaron los nombres de formas y variantes de personajes.

## v3.5.9 (2026-07-18)

- Se mejoró la automatización del combate de Zani, Phoebe, Shorekeeper.

## v3.5.8 (2026-07-17)

- Se mejoró la teleportación directa a un jefe de coste 4 seleccionado.
- Se mejoró el farmeo de Nidos de Pesadilla.

## v3.5.7 (2026-07-14)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.5.6 (2026-07-14)

- Se actualizó el farmeo de Nidos de Pesadilla.
- Se actualizó el farmeo de asentamientos de Pesadilla.

## v3.5.5 (2026-07-12)

- Se mejoró el inicio de desafíos desde la pantalla de equipo.

## v3.5.4 (2026-07-12)

- Se añadió el reconocimiento de aspectos de personajes del juego 3.5.

## v3.5.3 (2026-07-12)

- Se añadieron los ejecutables de Windows firmados.

## v3.5.2 (2026-07-11)

- Se mejoró la apertura y navegación de la Guía.
- Se mejoró el inicio de desafíos desde la pantalla de equipo.
- Se corrigieron problemas con el reconocimiento de personajes.

## v3.5.1 (2026-07-11)

- Se actualizó el farmeo de Nidos de Pesadilla.
- Se actualizaron las traducciones de personajes y tareas.
- Se mejoró el inicio de sesión automático.

## v3.5.0 (2026-07-10)

- Se añadió la automatización del combate de la nueva forma de Yangyang.
- Se actualizó el farmeo de Campos Tácitos.
- Se corrigieron problemas con el uso de energía almacenada.
- Se mejoró el regreso tras fallar un desafío del Jardín.
- Se mejoró el cambio de personajes.

## v3.4.18-beta.1 (2026-07-07)

- Se mejoró el regreso tras fallar un desafío del Jardín.
- Se mejoró el cambio de personajes.

## v3.4.17 (2026-07-01)

- Se mejoró la automatización del combate de Hiyuki, Lucilla, Verina, Lucy, Rebecca.
- Se corrigieron problemas con la automatización del combate de Zani, Phoebe.
- Se corrigieron problemas con la tarea semanal del Jardín.

## v3.4.16 (2026-06-30)

- Se mejoró la navegación de tareas diarias.
- Se mejoró la tarea semanal del Jardín.

## v3.4.15 (2026-06-28)

- Se corrigieron problemas con el inicio de sesión y cambio de varias cuentas.
- Se mejoró la automatización del combate de Hiyuki, Lucilla.

## v3.4.14 (2026-06-26)

- Se corrigieron problemas con la automatización del combate de Rebecca.
- Se mejoró la automatización del combate de Verina.

## v3.4.13 (2026-06-25)

- Se corrigieron problemas con la detección errónea de combate al escalar.
- Se mejoró la tarea semanal del Jardín.

## v3.4.12 (2026-06-25)

- Se corrigieron problemas con la automatización del combate de Lynae.
- Se mejoró la automatización del combate de Hiyuki, Lucilla.
- Se corrigieron problemas con la selección de recompensas del Jardín.

## v3.4.11 (2026-06-24)

- Se mejoró la tarea semanal del Jardín.
- Se mejoró la apertura del mapa antes de teleportarse para revivir.
- Se mejoró la automatización del combate de Lynae, Buling.
- Se actualizaron las traducciones de personajes y tareas.

## v3.4.10 (2026-06-22)

- Se añadió la automatización del combate de Rebecca.
- Se mejoró la automatización del combate de Lucy, Lucilla.
- Se corrigieron problemas con los ajustes de teclas de utilidad de personajes.

## v3.4.10-beta.1 (2026-06-21)

- Se añadió la automatización del combate de Rebecca.
- Se mejoró la automatización del combate de Lucy, Lucilla.

## v3.4.9 (2026-06-21)

- Se corrigieron problemas con la detección del estado de combate.
- Se actualizaron las traducciones de personajes y tareas.

## v3.4.8 (2026-06-19)

- Se mejoró la automatización del combate de Lucilla.
- Se mejoró el cambio de personajes.
- Se mejoró la automatización del combate de Lucilla, Hiyuki.
- Se añadió una tecla configurable para la Guía.
- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.
- Se corrigieron problemas con la tarea semanal del Jardín.
- Se corrigieron problemas con la apertura del mapa antes de teleportarse para revivir.
- Se añadió la automatización del combate de Lucy.
- Se mejoró la automatización del combate de personajes.
- Se corrigieron problemas con el reconocimiento de personajes.

## v3.4.8-beta.4 (2026-06-18)

- Se corrigieron problemas con la tarea semanal del Jardín.
- Se corrigieron problemas con la apertura del mapa antes de teleportarse para revivir.

## v3.4.8-beta.3 (2026-06-18)

- Se añadió una tecla configurable para la Guía.
- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.4.8-beta.2 (2026-06-18)

- Se mejoró el cambio de personajes.
- Se mejoró la automatización del combate de Lucilla, Hiyuki.

## v3.4.8-beta.1 (2026-06-18)

- Se mejoró la automatización del combate de Lucilla.

## v3.4.7 (2026-06-16)

- Se corrigieron problemas con el farmeo de Campos Tácitos.
- Se corrigieron problemas con la ejecución de tareas diarias.
- Se añadió la automatización del combate de Lucilla.
- Se corrigieron problemas con la reanudación del farmeo tras morir un personaje.
- Se corrigieron problemas con la apertura y navegación de la Guía.
- Se añadió la tarea semanal del Jardín.
- Se actualizó el salto de mensajes del juego.
- Se añadió el guardado del modo de código de personajes seleccionado.
- Se mejoró la automatización del combate de Aemeath, Hiyuki.
- Se mejoró la automatización del combate de Phrolova, Shorekeeper.
- Se añadió la automatización del combate de Lucilla.
- Se mejoró la automatización del combate de Verina, Cartethyia, Lynae.
- Se añadió el gasto de energía restante tras las tareas diarias.

## v3.4.7-beta.9 (2026-06-16)

- Se añadió el gasto de energía restante tras las tareas diarias.

## v3.4.7-beta.8 (2026-06-16)

- Se añadió la automatización del combate de Lucilla.
- Se mejoró la automatización del combate de Verina, Cartethyia, Lynae.

## v3.4.7-beta.7 (2026-06-15)

- Se añadió la tarea semanal del Jardín.
- Se mejoró la automatización del combate de Phrolova, Shorekeeper.

## v3.4.7-beta.6 (2026-06-15)

- Se actualizó el salto de mensajes del juego.
- Se añadió el guardado del modo de código de personajes seleccionado.
- Se mejoró la automatización del combate de Aemeath, Hiyuki.

## v3.4.7-beta.5 (2026-06-14)

- Se mejoró la tarea semanal del Jardín.

## v3.4.7-beta.4 (2026-06-14)

- Se añadió la tarea semanal del Jardín.

## v3.4.7-beta.3 (2026-06-14)

- Se corrigieron problemas con la apertura y navegación de la Guía.

## v3.4.7-beta.2 (2026-06-14)

- Se añadió la automatización del combate de Lucilla.
- Se corrigieron problemas con la reanudación del farmeo tras morir un personaje.

## v3.4.7-beta.1 (2026-06-12)

- Se corrigieron problemas con el farmeo de Campos Tácitos.
- Se corrigieron problemas con la ejecución de tareas diarias.

## v3.4.6 (2026-06-11)

- El lanzador se cierra automáticamente al iniciar la aplicación.

## v3.4.5-beta.2 (2026-06-11)

- El lanzador se cierra automáticamente al iniciar la aplicación.

## v3.4.5-beta.1 (2026-06-11)

- El lanzador se cierra automáticamente al iniciar la aplicación.

## v3.4.4 (2026-06-10)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.4.3 (2026-06-10)

- Se corrigieron problemas con la ejecución de tareas diarias.

## v3.4.2 (2026-06-09)

- Se corrigieron problemas con la recogida de recompensas de actividad diaria.

## v3.4.1 (2026-06-09)

- Se corrigieron problemas con la ejecución de tareas diarias.
- Se corrigieron problemas con la teleportación a desafíos.
- Se actualizó la apertura y navegación de la Guía.

## v3.4.0 (2026-06-09)

- Se actualizó la compatibilidad con la versión 3.4 del juego.
- Se actualizó la apertura y navegación de la Guía.
- Se corrigieron problemas con las ventanas de inicio de sesión del servidor global.

## v3.3.81-beta.1 (2026-06-06)

- Se corrigieron problemas con las ventanas de inicio de sesión del servidor global.

## v3.3.80 (2026-06-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.79 (2026-06-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.78 (2026-06-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.77 (2026-06-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.76 (2026-06-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.75 (2026-06-06)

- Se corrigieron problemas con las ventanas de inicio de sesión del servidor global.
- Se corrigieron problemas con la ejecución de tareas diarias.
- Se actualizó el lanzador.
- Se mejoró el editor de código de personajes personalizados.
- Se mejoraron las traducciones de personajes y tareas.
- Se corrigieron problemas con la teleportación durante eventos de recompensas dobles.
- Se corrigieron problemas con el inicio cuando falta la variable de entorno PATH.

## v3.3.75-beta.6 (2026-06-05)

- Se corrigieron problemas con el inicio cuando falta la variable de entorno PATH.

## v3.3.75-beta.5 (2026-06-05)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.75-beta.4 (2026-06-05)

- Se mejoró el editor de código de personajes personalizados.
- Se mejoraron las traducciones de personajes y tareas.
- Se corrigieron problemas con la teleportación durante eventos de recompensas dobles.

## v3.3.75-beta.3 (2026-06-05)

- Se actualizó el lanzador.

## v3.3.75-beta.2 (2026-06-05)

- Se corrigieron problemas con la ejecución de tareas diarias.

## v3.3.75-beta.1 (2026-06-05)

- Se corrigieron problemas con las ventanas de inicio de sesión del servidor global.

## v3.3.74 (2026-06-05)

- Se actualizaron los ejecutables de Windows firmados.

## v3.3.73 (2026-06-04)

- Se añadieron los ejecutables de Windows firmados.

## v3.3.72 (2026-06-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.71 (2026-06-03)

- Se añadió el editor de código de personajes personalizados.

## v3.3.70 (2026-06-03)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.69 (2026-06-01)

- Se mejoró la automatización del combate de Chisa.
- Se mejoró la interfaz de la aplicación.

## v3.3.68 (2026-06-01)

- Se corrigieron problemas con la tarea semiautomática de modo roguelike.

## v3.3.67 (2026-06-01)

- Se corrigieron problemas con el inicio de sesión automático.
- Se mejoró la ejecución de tareas diarias.

## v3.3.66 (2026-05-31)

- Se corrigieron problemas con la gestión de recompensas del pase mensual.
- Se corrigieron problemas con el inicio de sesión automático.

## v3.3.65 (2026-05-30)

- Se corrigieron problemas con la automatización del combate de Hiyuki.
- Se mejoró el farmeo de Ecos de jefes de coste 4.

## v3.3.64 (2026-05-30)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.63 (2026-05-30)

- Se actualizó el lanzador.

## v3.3.62 (2026-05-30)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.61 (2026-05-30)

- Se añadió la visualización de notas de actualización.

## v3.3.60 (2026-05-30)

- Se corrigieron problemas con la navegación de tareas diarias.
- Se mejoró la automatización del combate de Iuno.
- Se corrigieron problemas con el cierre tras terminar las tareas diarias.

## v3.3.59 (2026-05-28)

- Se mejoró la automatización del combate de Lynae.

## v3.3.58 (2026-05-28)

- Se corrigieron problemas con la automatización del combate de Phrolova.

## v3.3.57 (2026-05-28)

- Se corrigieron problemas con el cambio de personajes.
- Se mejoró la selección de objetivos, los tiempos de reutilización y los cambios en combate.

## v3.3.56 (2026-05-26)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.55 (2026-05-26)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.54 (2026-05-26)

- Se mejoró la automatización del combate de Phrolova.

## v3.3.53 (2026-05-26)

- Se corrigieron problemas con el inicio de la aplicación.

## v3.3.52 (2026-05-26)

- Se añadió la ocultación del UID del juego en Ajustes.

## v3.3.51 (2026-05-25)

- Se actualizaron las indicaciones de configuración gráfica NVIDIA.
- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.3.50 (2026-05-24)

- Se actualizaron las indicaciones de configuración gráfica NVIDIA.
- Se mejoró la automatización del combate de personajes.

## v3.3.49 (2026-05-24)

- Se mejoró la automatización del combate de personajes.
- Se corrigieron problemas con el farmeo del Explorador Sin Nombre.

## v3.3.48 (2026-05-24)

- Se añadió la teleportación directa a un jefe de coste 4 seleccionado.
- Se añadieron las opciones agrupadas de tareas diarias.
- Se mejoró la teleportación a desafíos.
- Se mejoró la automatización del combate de Aemeath.
- Se mejoró la automatización del combate de Aemeath, Denia, Chisa.

## v3.3.47-beta.1 (2026-05-23)

- Se añadió la teleportación directa a un jefe de coste 4 seleccionado.
- Se añadieron las opciones agrupadas de tareas diarias.
- Se mejoró la teleportación a desafíos.
- Se mejoró la automatización del combate de Aemeath.

## v3.3.46 (2026-05-22)

- Se corrigieron problemas con la automatización del combate de personajes.

## v3.3.45 (2026-05-22)

- Se mejoró la automatización del combate de personajes.
- Se añadió la reanudación del farmeo tras morir un personaje.

## v3.3.44 (2026-05-22)

- Se corrigieron problemas con la automatización del combate de personajes.

## v3.3.43 (2026-05-21)

- Se corrigieron problemas con la automatización del combate de personajes.

## v3.3.42 (2026-05-21)

- Se actualizó el cambio de personajes.

## v3.3.41 (2026-05-21)

- Se añadió la automatización del combate de Denia.

## v3.3.40 (2026-05-21)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.39 (2026-05-21)

- Se corrigieron problemas con la reanudación de tareas pausadas y la exportación de registros.

## v3.3.38 (2026-05-20)

- Se mejoraron las tareas diarias de varias cuentas.
- Se mejoró la mejora de Ecos por lotes.

## v3.3.37 (2026-05-20)

- Se añadió el inicio de sesión y cambio de varias cuentas.
- Se mejoró la navegación y las indicaciones sobre filtros gráficos.

## v3.3.36 (2026-05-18)

- Se mejoraron las tareas diarias de varias cuentas.

## v3.3.35 (2026-05-18)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.34 (2026-05-18)

- Se corrigieron problemas con la mejora de Ecos por lotes.

## v3.3.33 (2026-05-17)

- Se corrigieron problemas con la prevención de movimientos no deseados del ratón.

## v3.3.32 (2026-05-17)

- Se corrigieron problemas con el inicio de sesión y cambio de varias cuentas.

## v3.3.31 (2026-05-17)

- Se corrigieron problemas con las plantillas de reconocimiento ausentes.

## v3.3.30 (2026-05-17)

- Se mejoraron las tareas diarias de varias cuentas.

## v3.3.29 (2026-05-17)

- Se corrigieron problemas con las tareas diarias de varias cuentas.
- Se actualizó el salto de mensajes del juego.

## v3.3.28 (2026-05-16)

- Se corrigieron problemas con las tareas diarias de varias cuentas.

## v3.3.27 (2026-05-15)

- Se mejoró la apertura y navegación de la Guía.

## v3.3.26 (2026-05-14)

- Se corrigieron problemas con el uso de energía almacenada.
- Se actualizó la teleportación durante eventos de recompensas dobles.

## v3.3.25 (2026-05-13)

- Se corrigieron problemas con la reanudación del farmeo tras morir un personaje.
- Se mejoró la automatización del combate de Phoebe, Roccia.

## v3.3.23 (2026-05-09)

- Se corrigieron problemas con el farmeo del Explorador Sin Nombre.

## v3.3.22 (2026-05-09)

- Se corrigieron problemas con el uso de energía almacenada.

## v3.3.21 (2026-05-08)

- Se añadió la pausa tras mejorar un Eco con éxito.
- Se añadió el cambio a un sanador tras luchar contra un jefe.

## v3.3.20 (2026-05-08)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.19 (2026-05-08)

- Se mejoró la automatización del combate de Cartethyia.

## v3.3.18 (2026-05-07)

- Se mejoraron las tareas diarias de varias cuentas.
- Se mejoró la automatización del combate de Mornye, Hiyuki, Sigrika.
- Se actualizaron los enlaces de descarga.

## v3.3.17 (2026-05-06)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.3.16 (2026-05-06)

- Se corrigieron problemas con la ejecución de tareas diarias.
- Se corrigieron problemas con la teleportación a desafíos.

## v3.3.15 (2026-05-06)

- Se añadió el reconocimiento del aspecto alternativo de Mornye.

## v3.3.14 (2026-05-04)

- Se corrigieron problemas con los ataques cargados de los personajes.

## v3.3.13 (2026-05-04)

- Se mejoró la automatización del combate de Hiyuki.

## v3.3.12 (2026-05-04)

- Se añadió la automatización del combate de Hiyuki.
- Se añadieron las comprobaciones del controlador gráfico para reconocimiento de texto con GPU.

## v3.3.11 (2026-05-03)

- Se corrigieron problemas con el cambio de personaje tras el combate para recoger Ecos.

## v3.3.10 (2026-05-03)

- Se actualizó el farmeo de Nidos de Pesadilla.

## v3.3.9 (2026-05-03)

- Se actualizó la mejora de Ecos por lotes.

## v3.3.8 (2026-05-03)

- Se corrigieron problemas con el reconocimiento de texto.

## v3.3.7 (2026-05-03)

- Se actualizó el salto de diálogos y misiones.
- Se corrigieron problemas con la gestión de recompensas del pase mensual.

## v3.3.6 (2026-05-02)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.5 (2026-05-02)

- Se corrigieron problemas con la fusión de Ecos por lotes.

## v3.3.4 (2026-05-02)

- Se corrigieron problemas con el inicio de sesión y cambio de varias cuentas.

## v3.3.3 (2026-04-30)

- Se corrigieron problemas con los ataques cargados de los personajes.

## v3.3.2 (2026-04-30)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.3.1 (2026-04-30)

- Se actualizó la compatibilidad con la versión 3.3 del juego.

## v3.2.12 (2026-04-25)

- Se actualizaron los enlaces de descarga.

## v3.2.11 (2026-04-23)

- Se mejoró el reconocimiento de texto con NPU.

## v3.2.10 (2026-04-21)

- Se mejoró la automatización del combate de Sigrika.

## v3.2.9 (2026-04-21)

- Se corrigieron problemas con el inicio de sesión y cambio de varias cuentas.

## v3.2.8 (2026-04-14)

- Se mejoró el salto de mensajes del juego.
- Se actualizaron las traducciones de la interfaz al coreano.

## v3.2.7 (2026-04-12)

- Se añadieron las indicaciones para actualizar el controlador NPU.

## v3.2.6 (2026-04-12)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.2.5 (2026-04-09)

- Se añadió el salto de mensajes del juego.

## v3.2.4 (2026-04-08)

- Se corrigieron problemas con el salto de diálogos y misiones.

## v3.2.3 (2026-04-08)

- Se mejoró la fusión de Ecos por lotes.
- Se añadió la fusión de Ecos en chino tradicional.

## v3.2.2 (2026-04-07)

- Se corrigieron problemas con los interruptores de tareas activadas por eventos.

## v3.2.1 (2026-04-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.2.0 (2026-04-06)

- Se mejoró el reconocimiento de personajes.

## v3.1.94 (2026-04-04)

- Se eliminó el soporte de juego en la nube.
- Se corrigieron problemas con la teleportación a desafíos.
- Se mejoró la automatización del combate de Aemeath, Lynae, Mornye.

## v3.1.93 (2026-04-01)

- Se mejoró el inicio de sesión y cambio de varias cuentas.
- Se mejoró la automatización del combate de Luuk Herssen.

## v3.1.92 (2026-03-30)

- Se corrigieron problemas con la automatización del combate de Sigrika.

## v3.1.91 (2026-03-30)

- Se mejoró la espera del reinicio del juego tras actualizarlo.
- Se mejoró la automatización del combate de Mornye.

## v3.1.90 (2026-03-26)

- Se añadió el cierre tras terminar las tareas diarias.
- Se añadió la configuración de tareas por cuenta.
- Se mejoró el inicio de sesión automático.

## v3.1.89 (2026-03-24)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.88 (2026-03-24)

- Se corrigieron problemas con el inicio de sesión automático.
- Se añadió el inicio de sesión y cambio de varias cuentas.

## v3.1.87 (2026-03-24)

- Se corrigieron problemas con la detección del estado de combate.
- Se mejoró la recogida de recompensas de Campos Tácitos.
- Se mejoró la selección de objetivos, los tiempos de reutilización y los cambios en combate.

## v3.1.86 (2026-03-23)

- Se corrigieron problemas con la automatización del combate de personajes.

## v3.1.85 (2026-03-23)

- Se añadió el inicio de sesión del cliente Bilibili.

## v3.1.84 (2026-03-22)

- Se añadió la interacción con la ventana de inicio de sesión del servidor chino.

## v3.1.83 (2026-03-21)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.1.82 (2026-03-20)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.81 (2026-03-20)

- Se corrigieron problemas con el farmeo de Campos Tácitos.

## v3.1.80 (2026-03-20)

- Se añadió la automatización del combate de Sigrika.

## v3.1.79 (2026-03-20)

- Se corrigieron problemas con el farmeo de Campos Tácitos.
- Se añadió la ejecución de tareas programadas.
- Se corrigieron problemas con la recogida de recompensas de actividad diaria.

## v3.1.78 (2026-03-18)

- Se actualizaron los enlaces de descarga.

## v3.1.77 (2026-03-18)

- Se mejoró la automatización del combate de Augusta.

## v3.1.76 (2026-03-18)

- Se añadió el farmeo del Explorador Sin Nombre.
- Se mejoró el inicio de sesión automático.
- Se mejoró la teleportación a desafíos.

## v3.1.75 (2026-03-17)

- Se corrigieron problemas con el reconocimiento y filtrado de atributos de Ecos.

## v3.1.74 (2026-03-17)

- Se corrigieron problemas con el reconocimiento y filtrado de atributos de Ecos.

## v3.1.73 (2026-03-17)

- Se mejoró la mejora de Ecos por lotes.
- Se corrigieron problemas con la recogida de recompensas de Campos Tácitos.
- Se corrigieron problemas con la gestión de recompensas del pase mensual.

## v3.1.72 (2026-03-16)

- Se corrigieron problemas con el cambio de personaje tras el combate para recoger Ecos.
- Se mejoró el salto de diálogos y misiones.

## v3.1.71 (2026-03-14)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.1.70 (2026-03-13)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.69 (2026-03-13)

- Se mejoró la automatización del combate de Aemeath, Lynae.

## v3.1.68 (2026-03-13)

- Se mejoró la automatización del combate de Aemeath, Lynae.

## v3.1.67 (2026-03-13)

- Se actualizó la gestión de recompensas del pase mensual.

## v3.1.66 (2026-03-13)

- Se actualizó la gestión de recompensas del pase mensual.
- Se corrigieron problemas con los errores de captura al cambiar la ventana del juego.

## v3.1.65 (2026-03-11)

- Se mejoró el reconocimiento de texto con NPU.
- Se corrigieron problemas con la mejora de Ecos por lotes.

## v3.1.63 (2026-03-10)

- Se mejoró el reconocimiento de texto con NPU.

## v3.1.62 (2026-03-09)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.61 (2026-03-09)

- Se añadió la ejecución de tareas programadas.
- Se actualizaron las traducciones de personajes y tareas.
- Se mejoró la automatización del combate de Verina.

## v3.1.59 (2026-03-09)

- Se añadió la ejecución de tareas programadas.

## v3.1.58 (2026-03-09)

- Se corrigieron problemas con la selección automática de la NPU Intel Ultra.
- Se mejoró la automatización del combate de Chisa.

## v3.1.57 (2026-03-07)

- Se corrigieron problemas con el reconocimiento de texto con NPU.
- Se añadió la automatización del combate de Chisa.

## v3.1.56 (2026-03-06)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.55 (2026-03-06)

- Se mejoró la selección automática de la NPU Intel Ultra.

## v3.1.54 (2026-03-05)

- Se añadió la selección automática de la NPU Intel Ultra.

## v3.1.53 (2026-03-03)

- La tarea de mejora de Ecos se muestra solo cuando la interfaz está en chino.

## v3.1.52 (2026-03-03)

- Se mejoró la apertura y navegación de la Guía.

## v3.1.51 (2026-03-02)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.50 (2026-03-02)

- Se corrigieron problemas con la automatización del combate de Augusta.

## v3.1.49 (2026-03-02)

- Se mejoró la selección de objetivos, los tiempos de reutilización y los cambios en combate.
- Se mejoró la automatización del combate de Aemeath.

## v3.1.48 (2026-03-02)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.47 (2026-03-02)

- Se corrigieron problemas con la selección de objetivos, los tiempos de reutilización y los cambios en combate.
- Se corrigieron problemas con el farmeo de Campos Tácitos.

## v3.1.46 (2026-03-01)

- Se mejoraron las comprobaciones del Levitador en combate.
- Se corrigieron problemas con la automatización del combate de Shorekeeper, Verina.

## v3.1.45 (2026-02-28)

- Se mejoró la automatización del combate de Shorekeeper, Verina.

## v3.1.44 (2026-02-28)

- Se añadió el aviso de activar la afinación sincronizada antes de mejorar Ecos.

## v3.1.43 (2026-02-28)

- Se corrigieron problemas con la ejecución de tareas diarias.
- Se corrigieron problemas con el farmeo de Ecos de jefes de coste 4.

## v3.1.42 (2026-02-28)

- Se mejoró la ejecución de tareas diarias.
- Se mejoró el inicio de sesión automático.
- Se mejoró la automatización del combate de Rover.

## v3.1.41 (2026-02-27)

- Se mejoró la automatización del combate de Lynae.

## v3.1.40 (2026-02-27)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.39 (2026-02-27)

- Se corrigieron problemas con las tareas diarias atascadas en la pantalla de Convocación.

## v3.1.38 (2026-02-27)

- Se corrigieron problemas con los ataques normales que continuaban tras el combate.

## v3.1.37 (2026-02-27)

- Se corrigieron problemas con el soporte de juego en la nube.

## v3.1.36 (2026-02-26)

- Se mejoró el reconocimiento y filtrado de atributos de Ecos.

## v3.1.35 (2026-02-26)

- Se mejoraron las comprobaciones de atributos críticos de Ecos.

## v3.1.34 (2026-02-26)

- Se corrigieron problemas con la permanencia en el inventario de Ecos tras una mejora.

## v3.1.33 (2026-02-26)

- Se añadió el cambio del método de captura en Ajustes.

## v3.1.32 (2026-02-26)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.31 (2026-02-26)

- Se añadió la automatización del combate de Luuk Herssen.

## v3.1.30 (2026-02-26)

- Se añadió la versión de depuración de la aplicación.

## v3.1.29 (2026-02-25)

- Se mejoró la captura de pantalla.

## v3.1.28 (2026-02-25)

- Se corrigieron problemas con los ataques normales que continuaban tras el combate.

## v3.1.27 (2026-02-25)

- Se mejoró el reconocimiento de personajes.

## v3.1.26 (2026-02-25)

- Se corrigieron problemas con los tiempos de espera al iniciar.

## v3.1.25 (2026-02-24)

- Se corrigieron problemas con el inicio con silencio en segundo plano y sin dispositivo de audio.

## v3.1.24 (2026-02-24)

- Se corrigieron problemas con los tiempos de espera al iniciar.
- Se mejoró el salto de diálogos y misiones.

## v3.1.23 (2026-02-24)

- Se corrigieron problemas con el reconocimiento de personajes.

## v3.1.22 (2026-02-24)

- Se mejoraron las comprobaciones de atributos críticos de Ecos.

## v3.1.21 (2026-02-24)

- Se mejoró la fusión de Ecos por lotes.
- Se actualizó el reconocimiento y filtrado de atributos de Ecos.
- Se corrigieron problemas con los ataques normales que continuaban tras el combate.
- Se corrigieron problemas con la mejora de Ecos por lotes.

## v3.1.20 (2026-02-23)

- Se corrigieron problemas con los ataques normales que continuaban tras el combate.

## v3.1.19 (2026-02-19)

- Se actualizó la automatización del combate de Mornye.
- Se corrigieron problemas con la ejecución de tareas diarias.

## v3.1.18 (2026-02-18)

- Se añadió la captura HDR en juego en la nube.

## v3.1.17 (2026-02-18)

- Se corrigieron problemas con el soporte de juego en la nube.
- Se mejoró el reconocimiento y gasto de energía.

## v3.1.16 (2026-02-18)

- Se añadió el cambio de atributos principales de Ecos por lotes.

## v3.1.15 (2026-02-18)

- Se corrigieron problemas con la conservación del bloqueo de Ecos al mejorarlos.

## v3.1.14 (2026-02-18)

- Se corrigieron problemas con la conservación del bloqueo de Ecos al mejorarlos.

## v3.1.13 (2026-02-18)

- Se corrigieron problemas con el farmeo de Ecos de jefes de coste 4.

## v3.1.12 (2026-02-17)

- Se corrigieron problemas con la mejora de Ecos por lotes.
- Se mejoró la navegación de tareas diarias.

## v3.1.11 (2026-02-16)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.1.10 (2026-02-16)

- Se mejoró el tiempo en campo y la prioridad de cambio de los sanadores.
- Se mejoró la automatización del combate de Aemeath.

## v3.1.9 (2026-02-16)

- Se mejoró la automatización del combate de Aemeath.
- Se mejoró el tiempo en campo y la prioridad de cambio de los sanadores.
- Se mejoró el farmeo de Ecos de jefes de coste 4.

## v3.1.8 (2026-02-15)

- Se corrigieron problemas con la fusión de Ecos por lotes.
- Se corrigieron problemas con la automatización del combate de Aemeath.

## v3.1.7 (2026-02-15)

- Se corrigieron problemas con la mejora de Ecos por lotes.

## v3.1.6 (2026-02-15)

- Se mejoró la automatización del combate de Aemeath.

## v3.1.5 (2026-02-14)

- Se mejoró la automatización del combate de Aemeath.
- Se actualizó la automatización del combate de Mornye.

## v3.1.4 (2026-02-13)

- Se mejoró la automatización del combate de Aemeath.

## v3.1.3 (2026-02-13)

- Se mejoró la automatización del combate de Aemeath.

## v3.1.2 (2026-02-13)

- Se mejoró la automatización del combate de Aemeath, Mornye.

## v3.1.1 (2026-02-12)

- Se mejoró la mejora de Ecos por lotes.

## v3.1.0 (2026-02-12)

- Se añadió la mejora de Ecos por lotes.

## v3.0.35 (2026-02-12)

- Se eliminó el cambio automático de la rueda de utilidades.
- Se mejoró la prevención de movimientos no deseados del ratón.
- Se corrigieron problemas con el cambio de personaje tras el combate para recoger Ecos.

## v3.0.34 (2026-02-11)

- Se mejoró la detección del estado de combate.

## v3.0.33 (2026-02-11)

- Se mejoró el inicio de la aplicación.
- Se mejoró el cambio de personaje tras el combate para recoger Ecos.
- Se mejoró el farmeo de Nidos de Pesadilla.

## v3.0.32 (2026-02-11)

- Se corrigieron problemas con la detección del estado de combate.

## v3.0.31 (2026-02-11)

- Se añadió el tema claro.
- Se corrigieron problemas con la visualización correcta de la ventana del lanzador.

## v3.0.30 (2026-02-11)

- Se corrigieron problemas con el soporte de juego en la nube.

## v3.0.29 (2026-02-09)

- Se mejoró la automatización del combate de Aemeath.

## v3.0.28 (2026-02-08)

- Se mejoró el farmeo de Nidos de Pesadilla.

## v3.0.27 (2026-02-07)

- Se actualizó el farmeo de Campos Tácitos.
- Se mejoró la automatización del combate de Lynae, Mornye.
- Se mejoró el farmeo de Nidos de Pesadilla.
- Se mejoró la detección del estado de combate.

## v3.0.26 (2026-02-06)

- Se añadió la automatización del combate de Aemeath.
- Se mejoró la automatización del combate de Chisa.
- Se añadió el ajuste automático de la ventana a 16:9.

## v3.0.25 (2026-01-30)

- Se eliminó el soporte de juego en la nube en versiones antiguas de Windows.

## v3.0.24 (2026-01-30)

- Se eliminó el ajuste automático de la ventana a 16:9.

## v3.0.23 (2026-01-29)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.0.22 (2026-01-29)

- Se mejoró el soporte de juego en la nube.
- Se corrigieron problemas con la visualización correcta de la ventana del lanzador.

## v3.0.21 (2026-01-21)

- Se mejoró la espera del reinicio del juego tras actualizarlo.

## v3.0.20 (2026-01-20)

- Se corrigieron problemas con la detención de tareas durante el combate.

## v3.0.19 (2026-01-20)

- Se mejoró la detección del estado de combate.
- Se mejoró el manejo de la tecla de interacción en combate.
- Se mejoró el farmeo de Nidos de Pesadilla.
- Se mejoró la automatización del combate de Sanhua, Zani.
- Se mejoró el momento de Liberación de Resonancia.

## v3.0.18 (2026-01-16)

- Se mejoró el cambio de personaje tras el combate para recoger Ecos.

## v3.0.17 (2026-01-16)

- Se mejoró la automatización del combate de Mornye.

## v3.0.16 (2026-01-15)

- Se añadió la automatización del combate de Mornye.

## v3.0.15 (2026-01-13)

- Se mejoró el cambio de personaje tras el combate para recoger Ecos.

## v3.0.14 (2026-01-11)

- Se actualizaron las instrucciones de juego en la nube.

## v3.0.13 (2026-01-10)

- Se añadió el farmeo del jefe Hyvatia.
- Se mejoró el reconocimiento y gasto de energía.

## v3.0.12 (2026-01-09)

- Se mejoró la automatización del combate de Lupa.

## v3.0.11 (2026-01-08)

- Se mejoró el manejo de ventanas con varios monitores.
- Se mejoró el reinicio automático del juego tras actualizarlo.

## v3.0.10 (2026-01-07)

- Se añadió el reinicio automático del juego tras actualizarlo.

## v3.0.9 (2026-01-07)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.0.8 (2026-01-01)

- Se mejoró el manejo de la tecla de interacción en combate.
- Se mejoró la ejecución de tareas diarias.

## v3.0.7 (2025-12-29)

- Se mejoró el manejo de la tecla de interacción en combate.
- Se añadió 15 repeticiones del Desafío de Forja.

## v3.0.6 (2025-12-29)

- Se actualizó ejecutar Nidos de Pesadilla antes de gastar la energía diaria.

## v3.0.5 (2025-12-28)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.0.4 (2025-12-28)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.0.3 (2025-12-28)

- Se corrigieron problemas con el farmeo de Nidos de Pesadilla.

## v3.0.2 (2025-12-27)

- Versión de mantenimiento; no se registraron cambios adicionales visibles para el usuario.

## v3.0.1 (2025-12-27)

- Se mejoró el farmeo de Nidos de Pesadilla.
- Se mejoró el farmeo de asentamientos de Pesadilla.

## v3.0.0 (2025-12-27)

- Se actualizaron los Nidos y asentamientos de Pesadilla en el grupo de tareas diarias.
- Se mejoró el farmeo de Nidos de Pesadilla.
- Se mejoró el farmeo de asentamientos de Pesadilla.
