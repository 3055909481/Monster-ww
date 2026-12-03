"""AK 加速器控制：国际服任务开始前一键加速鸣潮国际服，结束后停止并退出。

设计要点（全部可在无 AK/无网络环境下导入，便于单元测试）：
- 触发用 AK 官方一键加速协议 ``ak://-oneaccel=<gameid>``，无需模拟点击界面。
  鸣潮国际服 gameid = 4642（AK 日志 ``gamename:鸣潮国际服`` 已确认）。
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

# 鸣潮国际服在 AK 加速器中的 gameid（AK 日志 gamename:鸣潮国际服 确认）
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

    def _log_contains(self, needle, since_pos=0):
        """在最近的 AK 日志里查找关键字，返回匹配位置（字节偏移）。"""
        path = self._latest_log()
        if not path:
            return None
        try:
            with open(path, 'r', encoding='utf-8', errors='ignore') as handle:
                handle.seek(since_pos)
                text = handle.read()
            idx = text.find(needle)
            return (since_pos + idx) if idx >= 0 else None
        except Exception:
            return None

    def _log_size(self):
        path = self._latest_log()
        try:
            return os.path.getsize(path) if path else 0
        except Exception:
            return 0

    def _apply_overrides(self, ak_exe=None, log_info=None, log_warning=None):
        """应用本次调用的可选参数（不污染单例的长期状态）。"""
        if ak_exe:
            self.ak_exe = ak_exe
        if log_info is not None:
            self._log_info = log_info
        if log_warning is not None:
            self._log_warning = log_warning

    # --------------------------------------------------------------- start
    def start(self, timeout=ACCEL_START_TIMEOUT, ak_exe=None,
              log_info=None, log_warning=None):
        """用一键加速协议启动鸣潮国际服加速。返回是否检测到加速成功。

        失败一律降级：记日志并返回 False，绝不抛异常。
        """
        try:
            self._apply_overrides(ak_exe, log_info, log_warning)
            if self._accel_started:
                # 全局自动开关与流水线显式步骤可能同时启用；已加速时不重复触发协议。
                self._info('AK 已加速鸣潮国际服，跳过重复启动')
                return True
            if not os.path.isfile(self.ak_exe):
                self._warn('AK 加速器未找到：{}；跳过自动加速（请检查 AK 路径配置）'.format(
                    self.ak_exe))
                return False

            log_pos = self._log_size()
            url = ONEACCEL_PROTOCOL.format(gameid=GLOBAL_GAME_ID)
            self._info('启动 AK 一键加速：{}'.format(url))
            try:
                os.startfile(url)  # Windows shell 关联 ak:// 协议 -> AK.exe
            except AttributeError:
                # 非 Windows（仅测试环境）走 subprocess 兜底
                import subprocess
                subprocess.Popen([self.ak_exe, url])
            except Exception as error:
                self._warn('AK 一键加速协议调用失败：{}；跳过自动加速'.format(error))
                return False

            # 轮询日志确认加速成功（只认本 gameid，避免误判其它游戏）
            deadline = time.time() + timeout
            success_text = '加速成功'
            id_text = 'gameid:{}'.format(GLOBAL_GAME_ID)
            while time.time() < deadline:
                pos = self._log_contains(success_text, log_pos)
                if pos is not None:
                    if self._log_contains(id_text, max(log_pos, pos - 2000)) is not None \
                            or self._log_contains('gamename:鸣潮国际服', max(log_pos, pos - 2000)) is not None:
                        self._info('AK 加速成功（鸣潮国际服 gameid={}）'.format(GLOBAL_GAME_ID))
                        self._accel_started = True
                        return True
                    # 出现"加速成功"但属于别的游戏，继续等
                time.sleep(1)

            self._warn('等待 AK 加速成功超时（{}s），任务继续但不保证已加速'.format(timeout))
            return False
        except Exception as error:
            self._warn('AK 自动加速异常：{}；任务继续'.format(error))
            return False

    # --------------------------------------------------------------- stop
    def _find_ak_windows(self):
        """枚举 AK 主窗口句柄（按窗口类 SOUI + 进程 exe 校验）。"""
        try:
            import win32gui
            import win32process
            import psutil

            hwnds = []
            ak_exe_norm = os.path.normcase(os.path.abspath(self.ak_exe))

            def enum_cb(hwnd, _):
                try:
                    if win32gui.GetClassName(hwnd) != AK_CLASS_NAME:
                        return
                    if not win32gui.IsWindowVisible(hwnd):
                        return
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    proc = psutil.Process(pid)
                    exe = proc.exe() or ''
                    if os.path.normcase(os.path.abspath(exe)) == ak_exe_norm:
                        hwnds.append(hwnd)
                except Exception:
                    return

            win32gui.EnumWindows(enum_cb, None)
            return hwnds
        except Exception as error:
            logger.debug('enumerate AK windows failed: %s', error)
            return []

    def _close_ak_windows(self):
        """向 AK 主窗口发 WM_CLOSE，触发 AK 内部完整停止加速+计时+退出链。"""
        try:
            import win32gui
            import win32con

            hwnds = self._find_ak_windows()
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

    def _ak_processes(self):
        """列出 AK 主进程及其加速辅助进程（同一安装目录下的 exe）。"""
        try:
            import psutil

            ak_dir = os.path.normcase(os.path.dirname(os.path.abspath(self.ak_exe)))
            found = []
            for proc in psutil.process_iter(['pid', 'exe']):
                try:
                    exe = proc.info.get('exe')
                    if not exe:
                        continue
                    norm = os.path.normcase(os.path.abspath(exe))
                    if norm.startswith(ak_dir):
                        found.append(proc)
                except Exception:
                    continue
            return found
        except Exception:
            return []

    def _wait_ak_exit(self, timeout=ACCEL_STOP_TIMEOUT):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self._find_ak_windows():
                return True
            time.sleep(0.5)
        return not self._find_ak_windows()

    def _force_kill_ak(self):
        """仅在优雅退出超时后兜底强杀 AK 进程，避免驱动残留。"""
        try:
            procs = self._ak_processes()
            for proc in procs:
                try:
                    proc.terminate()
                except Exception:
                    pass
            time.sleep(1)
            for proc in procs:
                try:
                    if proc.is_running():
                        proc.kill()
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
        try:
            self._apply_overrides(ak_exe, log_info, log_warning)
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


_accelerator = AKAccelerator()


def accelerator():
    """返回进程级单例，避免重复实例导致状态不一致。"""
    return _accelerator
