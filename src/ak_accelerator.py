"""AK 加速器控制：国际服任务开始前一键加速游戏国际服，结束后停止并退出。

设计要点（全部可在无 AK/无网络环境下导入，便于单元测试）：
- 触发用 AK 官方一键加速协议 ``ak://-oneaccel=<gameid>``，无需模拟点击界面。
  游戏国际服 gameid = 4642（AK 日志中确认）。
- 停止分两步：向 AK 主窗口发 WM_CLOSE 让其走正常「停止加速 -> 停止计时 ->
  退出消息窗口」流程（对应 AK 日志 source(0)/(1)），不强杀、不残留虚拟网卡。
  只有优雅退出超时才兜底 kill AK.exe 及其加速辅助进程。
- 任何一步失败都只记日志，不向上抛异常、不中断任务（用户已确认的降级策略）。

AK 生命周期（取自 AK 官方日志 ak_YYYYMMDD.log，gameid 4642）：
    启动: 加速：进入第一阶段 -> 加速进度：模式四 加速成功 -> [加速信息]gameid:4642
    停止: 停止加速：source(4) -> 加速退出begin -> 变换用户时长状态: 1
          -> 加速退出end -> 停止加速：source(0) -> 退出消息窗口
直接 WM_CLOSE 主窗口即可触发 source(0)/(1) 这条完整退出链。
"""

import glob
import logging
import os
import time

logger = logging.getLogger(__name__)

# 游戏国际服在 AK 加速器中的 gameid（AK 日志确认）
GLOBAL_GAME_ID = 4642
ONEACCEL_PROTOCOL = 'ak://-oneaccel={gameid}'

# AK 默认安装位置；用户可在配置里覆盖
DEFAULT_AK_EXE = r'D:\Program Files\AKPlatform\AK.exe'
AK_CLASS_NAME = 'SOUI'  # AK 主窗口的窗口类（从 AK.exe 资源确认）

# 等待加速成功的最长时间（秒）；超时只记日志继续任务
ACCEL_START_TIMEOUT = 45
# 等待 AK 优雅退出的时间（秒）；超时才兜底强杀
ACCEL_STOP_TIMEOUT = 15


class AKAccelerator:
    """AK 加速器启停控制器。所有公开方法吞掉自身异常，保证不影响任务。"""

    def __init__(self, ak_exe=None, log_info=None, log_warning=None):
        self.ak_exe = ak_exe or DEFAULT_AK_EXE
        self._log_info = log_info or (lambda msg: logger.info(msg))
        self._log_warning = log_warning or (lambda msg: logger.warning(msg))
        self._accel_started = False

    # ------------------------------------------------------------- helpers
    def _info(self, msg):
        try:
            self._log_info(msg)
        except Exception:
            logger.info(msg)

    def _warn(self, msg):
        try:
            self._log_warning(msg)
        except Exception:
            logger.warning(msg)

    def _ak_log_dir(self):
        """AK 日志目录：与 AK.exe 同级的 log/ 目录。"""
        return os.path.join(os.path.dirname(os.path.abspath(self.ak_exe)), 'log')

    def _latest_log(self):
        """返回 AK 当天/最近的日志文件路径，找不到返回 None。"""
        try:
            files = glob.glob(os.path.join(self._ak_log_dir(), 'ak_*.log'))
            return max(files, key=os.path.getmtime) if files else None
        except Exception:
            return None

    def _read_log_since(self, since_pos=0, expected_path=None):
        """以二进制字节偏移读取最新 AK 日志并解码，自动处理跨日轮转与截断。"""
        path = self._latest_log()
        if not path:
            return None, '', 0
        try:
            size = os.path.getsize(path)
            # 跨日切分到新文件或文件被截断时，从 0 重新读
            if (expected_path and os.path.normcase(os.path.abspath(path))
                    != os.path.normcase(os.path.abspath(expected_path))) or size < since_pos:
                since_pos = 0
            with open(path, 'rb') as handle:
                handle.seek(max(0, int(since_pos)))
                raw = handle.read()
            return path, raw.decode('utf-8', errors='ignore'), since_pos
        except Exception:
            return path, '', since_pos

    def _log_contains(self, needle, since_pos=0):
        """在最近的 AK 日志里查找关键字，返回匹配位置的字符索引（二进制安全读取，兼容跨日轮转）。"""
        expected = getattr(self, '_initial_log_path', None)
        _path, text, _effective_pos = self._read_log_since(since_pos, expected_path=expected)
        if not text:
            return None
        idx = text.find(needle)
        return idx if idx >= 0 else None

    def _log_size(self):
        path = self._latest_log()
        try:
            return os.path.getsize(path) if path else 0
        except Exception:
            return 0

    def _apply_overrides(self, ak_exe=None, log_info=None, log_warning=None):
        """应用本次调用的可选参数并返回旧值快照，供 finally 恢复，避免污染单例。"""
        prev = (self.ak_exe, self._log_info, self._log_warning)
        if ak_exe:
            self.ak_exe = ak_exe
        if log_info is not None:
            self._log_info = log_info
        if log_warning is not None:
            self._log_warning = log_warning
        return prev

    def _restore_overrides(self, prev):
        if prev is not None:
            self.ak_exe, self._log_info, self._log_warning = prev

    def _is_already_accelerating(self, game_id=GLOBAL_GAME_ID):
        """检查 AK 进程是否已在运行且最新日志显示目标游戏处于加速中。"""
        try:
            if not self._ak_processes():
                return False
            path = self._latest_log()
            if not path or not os.path.isfile(path):
                return False
            with open(path, 'rb') as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 262144))
                tail = handle.read().decode('utf-8', errors='ignore')
            if not tail:
                return False
            last_stop = max(
                (tail.rfind(marker) for marker in ('停止加速', '加速退出end', '退出消息窗口')),
                default=-1,
            )
            last_success = tail.rfind('加速成功')
            if last_success < 0 or last_success <= last_stop:
                return False
            window = tail[max(0, last_success - 500):last_success + 500]
            if 'gameid:{}'.format(game_id) in window:
                return True
            if game_id == GLOBAL_GAME_ID and 'gamename:鸣潮国际服' in window:
                return True
            return False
        except Exception:
            return False

    def _trigger_oneaccel(self, url):
        """调用 AK 一键加速协议（Windows 走 ak:// 协议，非 Windows 测试环境走 subprocess）。"""
        try:
            os.startfile(url)  # Windows shell 关联 ak:// 协议 -> AK.exe
        except AttributeError:
            import subprocess
            subprocess.Popen([self.ak_exe, url])

    # --------------------------------------------------------------- start
    def start(self, timeout=ACCEL_START_TIMEOUT, ak_exe=None,
              log_info=None, log_warning=None, cancel_check=None):
        """用一键加速协议启动游戏国际服加速。返回是否检测到加速成功。

        失败一律降级：记日志并返回 False，绝不抛异常。
        """
        prev = None
        try:
            prev = self._apply_overrides(ak_exe, log_info, log_warning)
            if self._accel_started:
                # 若本实例先前实际发起过启动，但 AK 进程已不在运行（外部退出/崩溃），则重新启动。
                if not getattr(self, '_launch_triggered', False) or self._ak_processes():
                    # 全局自动开关与流水线显式步骤可能同时启用；已加速时不重复触发协议，但确保主界面可见。
                    self._ensure_main_window_visible()
                    self._info('AK 已加速鸣潮国际服，跳过重复启动')
                    return True
                self._accel_started = False
            if not os.path.isfile(self.ak_exe):
                self._warn('AK 加速器未找到：{}；跳过自动加速（请检查 AK 路径配置）'.format(
                    self.ak_exe))
                return False
            if self._is_already_accelerating(GLOBAL_GAME_ID):
                shown = self._ensure_main_window_visible()
                if shown:
                    self._info('AK 已处于鸣潮国际服加速状态，已显示主界面')
                else:
                    self._info('AK 已处于鸣潮国际服加速状态，确认正常开启')
                self._accel_started = True
                self._launch_triggered = True
                return True

            self._initial_log_path = self._latest_log()
            log_pos = self._log_size()
            url = ONEACCEL_PROTOCOL.format(gameid=GLOBAL_GAME_ID)
            self._info('启动 AK 一键加速：{}'.format(url))
            try:
                self._trigger_oneaccel(url)
            except Exception as error:
                self._warn('AK 一键加速协议调用失败：{}；跳过自动加速'.format(error))
                return False
            self._launch_triggered = True

            # 轮询日志确认加速成功（只认本 gameid，避免误判其它游戏）
            # 使用二进制字节偏移 log_pos 切片读取新增日志，避免 UTF-8 字符索引与字节偏移混算。
            start_ts = time.time()
            deadline = start_ts + timeout
            success_text = '加速成功'
            id_text = 'gameid:{}'.format(GLOBAL_GAME_ID)
            retried = False
            while True:
                now = time.time()
                if now >= deadline:
                    break
                if callable(cancel_check) and cancel_check():
                    self._warn('AK 加速等待被取消，任务继续')
                    return False
                pos = self._log_contains(success_text, log_pos)
                if pos is not None:
                    if (self._log_contains(id_text, log_pos) is not None
                            or self._log_contains('gamename:鸣潮国际服', log_pos) is not None):
                        shown = self._ensure_main_window_visible()
                        if shown:
                            self._info('AK 加速成功并已显示主界面（鸣潮国际服 gameid={}）'.format(GLOBAL_GAME_ID))
                        else:
                            self._info('AK 加速成功（鸣潮国际服 gameid={}）；未检测到可见主界面，请手动查看托盘'.format(GLOBAL_GAME_ID))
                        self._accel_started = True
                        return True
                    # 出现"加速成功"但属于别的游戏，继续等
                if not retried and timeout >= 10 and (now - start_ts) >= max(12.0, timeout / 2.0):
                    if self._is_already_accelerating(GLOBAL_GAME_ID):
                        self._ensure_main_window_visible()
                        self._info('AK 已处于鸣潮国际服加速状态，确认正常开启')
                        self._accel_started = True
                        return True
                    retried = True
                    self._ensure_main_window_visible()
                    self._info('AK 尚未确认加速成功，重试一键加速协议：{}'.format(url))
                    try:
                        self._trigger_oneaccel(url)
                    except Exception:
                        pass
                time.sleep(1)

            if self._is_already_accelerating(GLOBAL_GAME_ID):
                self._ensure_main_window_visible()
                self._info('AK 已处于鸣潮国际服加速状态，确认正常开启')
                self._accel_started = True
                return True

            self._warn('等待 AK 加速成功超时（{}s），任务继续但不保证已加速'.format(timeout))
            return False
        except Exception as error:
            self._warn('AK 自动加速异常：{}；任务继续'.format(error))
            return False
        finally:
            self._restore_overrides(prev)

    # --------------------------------------------------------------- stop
    def _find_ak_windows(self, include_hidden=False):
        """枚举 AK 主窗口句柄（按窗口类 SOUI + 进程 exe 校验）。

        ``include_hidden=True`` 时同时匹配隐藏在系统托盘的 AK 主窗口，
        但跳过无标题且尺寸极小的辅助消息窗。
        """
        try:
            import win32gui
            import win32process
            from src.client_lifecycle import query_image_path

            hwnds = []
            ak_exe_norm = os.path.normcase(os.path.abspath(self.ak_exe))

            def enum_cb(hwnd, _):
                try:
                    if win32gui.GetClassName(hwnd) != AK_CLASS_NAME:
                        return
                    if not include_hidden and not win32gui.IsWindowVisible(hwnd):
                        return
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    exe = query_image_path(pid) or ''
                    if os.path.normcase(os.path.abspath(exe)) != ak_exe_norm:
                        return
                    if include_hidden and not win32gui.IsWindowVisible(hwnd):
                        title = (win32gui.GetWindowText(hwnd) or '').strip()
                        try:
                            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                            width, height = right - left, bottom - top
                        except Exception:
                            width, height = 0, 0
                        if not title and (width <= 100 or height <= 100):
                            return
                    hwnds.append(hwnd)
                except Exception:
                    return

            win32gui.EnumWindows(enum_cb, None)
            return hwnds
        except Exception as error:
            logger.debug('enumerate AK windows failed: %s', error)
            return []

    def _show_ak_window(self, hwnd):
        """恢复并显示指定的 AK 主窗口。"""
        try:
            import win32con
            import win32gui

            if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.SetWindowPos(
                hwnd, win32con.HWND_TOP, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
            return bool(win32gui.IsWindowVisible(hwnd))
        except Exception as error:
            logger.debug('show AK window failed: %s', error)
            return False

    def _launch_ak_main_window(self):
        """唤起 AK 单实例主界面。"""
        try:
            import subprocess
            subprocess.Popen(
                [self.ak_exe],
                cwd=os.path.dirname(os.path.abspath(self.ak_exe)),
            )
            return True
        except Exception as error:
            logger.debug('launch AK main window failed: %s', error)
            return False

    def _ensure_main_window_visible(self, wait_timeout=5.0, launch_if_missing=True):
        """确保 AK 主界面处于显示状态（用于直观确认已加速）。"""
        visible = self._find_ak_windows(include_hidden=False)
        if visible:
            for hwnd in visible:
                self._show_ak_window(hwnd)
            return True
        hidden = self._find_ak_windows(include_hidden=True)
        if hidden:
            shown = False
            for hwnd in hidden:
                if self._show_ak_window(hwnd):
                    shown = True
            if shown:
                return True
        if not launch_if_missing or not self._ak_processes():
            return False
        if not self._launch_ak_main_window():
            return False
        deadline = time.monotonic() + max(0.0, float(wait_timeout))
        while time.monotonic() < deadline:
            if self._find_ak_windows(include_hidden=False):
                return True
            hidden = self._find_ak_windows(include_hidden=True)
            for hwnd in hidden:
                if self._show_ak_window(hwnd):
                    return True
            time.sleep(0.3)
        return bool(self._find_ak_windows(include_hidden=False))

    def _close_ak_windows(self):
        """向 AK 主窗口发 WM_CLOSE，触发 AK 内部完整停止加速+计时+退出链。"""
        try:
            import win32gui
            import win32con

            hwnds = self._find_ak_windows(include_hidden=False)
            if not hwnds:
                hwnds = self._find_ak_windows(include_hidden=True)
            for hwnd in hwnds:
                try:
                    title = win32gui.GetWindowText(hwnd)
                    self._info('关闭 AK 窗口：{}'.format(title or 'AK'))
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                except Exception as error:
                    self._warn('关闭 AK 窗口失败：{}'.format(error))
            return bool(hwnds)
        except Exception as error:
            self._warn('AK 窗口关闭流程异常：{}'.format(error))
            return False

    @staticmethod
    def _is_under_dir(exe_path, base_dir):
        """严格目录归属校验（避免 startswith 误匹配同前缀目录或整个磁盘根目录）。"""
        try:
            norm_base = os.path.normcase(os.path.abspath(base_dir))
            norm_exe = os.path.normcase(os.path.abspath(exe_path))
            # 保护：若 base_dir 退化为磁盘根目录（如 D:\），只匹配精确的 AK.exe，绝不扫全盘
            if os.path.dirname(norm_base) == norm_base:
                return False
            return os.path.commonpath([norm_base, norm_exe]) == norm_base
        except ValueError:
            return False

    def _ak_exe_names(self, ak_dir):
        """AK 安装目录下所有 .exe 文件名（小写）；进程快照按名字预筛用。"""
        names = set()
        try:
            for _root, _dirs, files in os.walk(ak_dir):
                for name in files:
                    if name.lower().endswith('.exe'):
                        names.add(name.lower())
        except OSError:
            pass
        try:
            names.add(os.path.basename(self.ak_exe).lower())
        except Exception:
            pass
        return names

    def _ak_processes(self):
        """AK 主进程及其加速辅助进程的 pid 列表（同一安装目录下的 exe）。

        ``CreateToolhelp32Snapshot`` 是内核侧快照：**不打开任何进程句柄**。
        先按 exe 文件名（AK 目录里的 exe 名单）预筛，只对命中名字的极少数
        pid 用 ``PROCESS_QUERY_LIMITED_INFORMATION`` 确认映像路径归属，
        不再对全机每个进程开句柄（旧 psutil.process_iter(['pid','exe']) 做法）。
        """
        try:
            from src.client_lifecycle import list_process_snapshot, query_image_path

            ak_exe_norm = os.path.normcase(os.path.abspath(self.ak_exe))
            ak_dir = os.path.dirname(ak_exe_norm)
            candidates = self._ak_exe_names(ak_dir)
            if not candidates:
                return []
            found = []
            for pid, name in list_process_snapshot():
                if (name or '').lower() not in candidates:
                    continue
                exe = query_image_path(pid)
                if not exe:
                    continue
                norm = os.path.normcase(os.path.abspath(exe))
                if norm == ak_exe_norm or self._is_under_dir(norm, ak_dir):
                    found.append(pid)
            return found
        except Exception:
            return []

    def _wait_ak_exit(self, timeout=ACCEL_STOP_TIMEOUT):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self._find_ak_windows() and not self._ak_processes():
                return True
            time.sleep(0.5)
        return not self._find_ak_windows() and not self._ak_processes()

    def _force_kill_ak(self):
        """仅在优雅退出超时后兜底强杀 AK 进程，避免驱动残留。"""
        try:
            from src.client_lifecycle import force_kill_client

            procs = self._ak_processes()
            for pid in procs:
                try:
                    force_kill_client(pid)
                except Exception:
                    pass
            time.sleep(1)
            for pid in self._ak_processes():
                try:
                    force_kill_client(pid)
                except Exception:
                    pass
            self._warn('AK 优雅退出超时，已强制结束 {} 个 AK 进程'.format(len(procs)))
        except Exception as error:
            self._warn('强制结束 AK 进程失败：{}'.format(error))

    def stop(self, timeout=ACCEL_STOP_TIMEOUT, ak_exe=None,
             log_info=None, log_warning=None):
        """停止加速并退出 AK：WM_CLOSE -> 等优雅退出 -> 超时兜底强杀。

        无论是否启动过加速都可安全调用；失败只记日志。
        """
        prev = None
        try:
            prev = self._apply_overrides(ak_exe, log_info, log_warning)
            if not self._accel_started and not self._find_ak_windows():
                # 没启动过加速、也没 AK 窗口，无需操作
                return
            self._info('停止 AK 加速并退出客户端')
            self._close_ak_windows()
            if not self._wait_ak_exit(timeout):
                self._force_kill_ak()
            else:
                self._info('AK 已正常退出（停止加速、停止计时完成）')
            self._accel_started = False
        except Exception as error:
            self._warn('AK 停止流程异常：{}；任务继续'.format(error))
            self._accel_started = False
        finally:
            self._restore_overrides(prev)


_accelerator = AKAccelerator()


def accelerator():
    """返回进程级单例，避免重复实例导致状态不一致。"""
    return _accelerator
