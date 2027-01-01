"""日志页和连接弹窗的「导出日志」: 按遇到的问题挑好要带的东西, 打成一个能直接发给别人的 zip。不依赖 Qt。

每种问题都带: 运行日志、设置、最近的截图、环境信息和最近的报错; 战斗类再带一局跑轴记录(在跑轴复盘页点
「打开反馈包」能直接看), 打本类带各个本的截图和上次成绩, 报错类带更新日志和卡死时的线程堆栈。

包是要发出去的, 所以:
- 通知设置(webhook、机器人令牌、邮箱密码)不带; 启动日志里会原样打印这份设置, 按字段名和实际值两头打码
- 电脑用户名、截图和整局画面里的特征码打码
- logs/mcp(本机接口的令牌)和游戏客户端日志(登录 token)不碰
"""
import datetime
import json
import os
import platform
import re
import tempfile
import time
import zipfile
from collections import namedtuple

import cv2
import numpy as np

from Mon import Logger
from Mon.util.blur import BLUR_ALGORITHM, apply_blur_areas

logger = Logger.get_logger(__name__)

SUMMARY_NAME = '说明.txt'
FEEDBACK_INFO = 'info.json'
LOG_STAMP = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')


def _app_version():
    try:
        from Mon import og
        return str((og.config or {}).get('version') or '')
    except Exception:
        return ''

# run: 带一局跑轴记录; shots: 除了 screenshots 根目录和 error, 还带哪几个子文件夹; endgame: 上次打本成绩;
# crash: 更新日志和线程堆栈
Kind = namedtuple('Kind', 'key title hint run shots endgame crash')
ENDGAME_SHOTS = ('tower', 'matrix', 'wastes')
KINDS = (
    Kind('combat', '自动战斗', '出招乱、大招没放、卡住不动', False, (), False, False),
    Kind('farm', '刷 4C 声骸', '传送不对、找不到 Boss、没捡声骸', False, (), False, False),
    Kind('endgame', '自动打本', '深塔、矩阵、海墟停下或认错', False, ENDGAME_SHOTS, True, False),
    Kind('connect', '连不上游戏', '截图黑屏、按键没反应', False, (), False, False),
    Kind('crash', '报错、闪退', '弹报错、卡死、更新失败', False, (), False, True),
    Kind('other', '其他', '不在上面这几种里', False, (), False, False),
)
DAYS = ((1, '最近 1 天'), (3, '最近 3 天'), (7, '最近 7 天'))
RUN_CHOICES = 10

def _log_basenames():
    names = {'appruntime', 'app-runtime', 'appruntime_error'}
    try:
        from src.identity import LOG_BASENAME
        if LOG_BASENAME:
            names.add(str(LOG_BASENAME).lower())
            names.add(f'{str(LOG_BASENAME).lower()}_error')
    except Exception:
        pass
    return names


def _is_log_file(filename):
    base = filename.lower()
    if not base.endswith('.log'):
        return False
    stem = re.sub(r'\.\d{4}-\d{2}-\d{2}$', '', base[:-4])
    return stem in _log_basenames()


def _is_active_log(filename):
    base = filename.lower()
    return base.endswith('.log') and base[:-4] in _log_basenames()


def _config_dir(root):
    try:
        from Mon.util.config import Config
        folder = getattr(Config, 'config_folder', None)
        if folder:
            return str(folder)
    except Exception:
        pass
    return os.path.join(root, 'configs')


def _last_runs_path(root):
    try:
        from src.endgame.paths import cache_dir
        path = cache_dir() / 'last_runs.json'
        if path.is_file():
            return str(path)
    except Exception:
        pass
    return os.path.join(root, 'cache', 'endgame', 'last_runs.json')


def _default_blur_area():
    try:
        from Mon import og
        if og.config and callable(og.config.get):
            return og.config.get('blur_area')
    except Exception:
        pass
    return None


LOG_FILE_RE = re.compile(r'^(?:AppRuntime|app-runtime|AppRuntime_error)(?:\.\d{4}-\d{2}-\d{2})?\.log$', re.IGNORECASE)
CRASH_LOGS = ('update.log', 'thread_dumps.txt', 'shutdown_thread_dumps.txt')
# 单份日志最多带末尾这么多; 截图只带最近这么多张
LOG_MAX_BYTES = 40 << 20
SHOT_MAX = 40
SHOT_SUFFIXES = ('.png', '.jpg', '.jpeg')
SHOT_JPEG_QUALITY = 95
# 估包大小用: 文字压缩后、截图转成 jpg 后大约剩多少
TEXT_RATIO = 0.1
SHOT_RATIO = 0.35
ERROR_MAX = 15
ERROR_TEXT_MAX = 300

# 通知设置和界面状态不带
SKIP_CONFIGS = {'Notification.json', 'main_window.json', 'log_window.json', 'tasks_page.json'}
SECRET_FIELD = re.compile(
    r'''(?P<key>(?P<q>['"])[^'"\n]*?(?:webhook(?: url)?|token|password|secret|chat id|app id|channel id|username|'''
    r'''default sender|default recipient|nickname|smtp host)(?P=q)\s*:\s*)(?P<v>['"])(?:\\.|(?!(?P=v)).)*(?P=v)''',
    re.IGNORECASE)
# 太短的值(比如昵称只有两个字)到处替换会误伤, 只按字段名打码
SECRET_VALUE_MIN = 6
# 读屏的日志偶尔会把右下角的特征码一起读进来
GAME_UID = re.compile(r'((?:特征码|\bUID)\D{0,4})\d{6,}', re.IGNORECASE)
MASK = '***'


def kind_by_key(key):
    return next(kind for kind in KINDS if kind.key == key)


class Redactor:
    """文字里的通知密钥、特征码和电脑用户名打码。"""

    def __init__(self, notification_path=None, users=None):
        secrets = []
        try:
            with open(notification_path, encoding='utf-8') as f:
                secrets = [v for v in json.load(f).values() if isinstance(v, str) and len(v) >= SECRET_VALUE_MIN]
        except (OSError, TypeError, ValueError, AttributeError):
            pass
        # 日志里可能是 repr / JSON 转义过的写法
        forms = {form for v in secrets for form in (v, repr(v)[1:-1], json.dumps(v)[1:-1])}
        self._secrets = re.compile('|'.join(re.escape(v) for v in sorted(forms, key=len, reverse=True))) \
            if forms else None
        if users is None:
            users = {os.path.basename(os.path.expanduser('~')), os.environ.get('USERNAME') or ''}
        users = sorted((u for u in users if u), key=len, reverse=True)
        self._users = re.compile(r'([\\/]Users[\\/]+)(?:' + '|'.join(re.escape(u) for u in users) + r')(?![^\\/"\'\s])',
                                 re.IGNORECASE) if users else None

    def __call__(self, text):
        text = SECRET_FIELD.sub(lambda m: f"{m['key']}{m['v']}{MASK}{m['v']}", text)
        text = GAME_UID.sub(lambda m: m[1] + MASK, text)
        if self._secrets is not None:
            text = self._secrets.sub(MASK, text)
        if self._users is not None:
            text = self._users.sub(lambda m: m[1] + MASK, text)
        return text


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _files(folder):
    try:
        return [e.path for e in os.scandir(folder) if e.is_file()]
    except OSError:
        return []


def _stamp(t):
    return datetime.datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M:%S')


def recording_path():
    """轴记录器已移除，保留兼容占位返回 None。"""
    return None


def runs_folder():
    return None


def recent_runs(folder, limit=RUN_CHOICES):
    return []


def run_label(run):
    return ''


class ExportPlan:
    """选好问题、时间以后要带的文件; 对话框拿它报大小, build_export 照它打包。"""

    def __init__(self, kind, days=1, run=None, root=None, runs_dir=None, now=None):
        self.kind = kind
        self.days = days
        self.root = os.path.abspath(root or os.getcwd())
        self.logs_dir = os.path.join(self.root, 'logs')
        self.runs_dir = runs_dir
        self.now = time.time() if now is None else now
        cutoff = self.now - days * 86400

        # 当天的日志总是带, 按日期改过名的看最后写入时间
        self.logs = sorted((p for p in _files(self.logs_dir) if _is_log_file(os.path.basename(p))
                            and (_is_active_log(os.path.basename(p)) or _mtime(p) >= cutoff)), key=_mtime)
        self.crash_logs = [p for p in (os.path.join(self.logs_dir, name) for name in CRASH_LOGS)
                           if os.path.isfile(p)] if kind.crash else []

        shots_dir = os.path.join(self.root, 'screenshots')
        shots = [p for sub in ('', 'error', *kind.shots) for p in _files(os.path.join(shots_dir, sub))
                 if p.lower().endswith(SHOT_SUFFIXES) and _mtime(p) >= cutoff]
        shots.sort(key=_mtime, reverse=True)
        self.shots, self.shots_left = shots[:SHOT_MAX], max(0, len(shots) - SHOT_MAX)

        cfg_dir = _config_dir(self.root)
        self.configs = sorted(p for p in _files(cfg_dir)
                              if p.endswith('.json') and os.path.basename(p) not in SKIP_CONFIGS)
        last_runs = _last_runs_path(self.root)
        self.endgame = [last_runs] if kind.endgame and os.path.isfile(last_runs) else []

        self.run = None
        self.frames_bytes = 0
        self.team_code = []

    def total_bytes(self, with_frames=True):
        """包大约多大。"""
        text = sum(min(_size(p), LOG_MAX_BYTES) for p in self.logs + self.crash_logs)
        text += sum(_size(p) for p in self.configs + self.endgame + self.team_code)
        total = sum(_size(p) for p in self.shots) * SHOT_RATIO
        return total + text * TEXT_RATIO


# ---------- 环境和报错 ----------

def _try(read, default='?'):
    try:
        value = read()
    except Exception:
        return default
    return default if value in (None, '') else value


def environment_lines():
    """版本、系统、管理员、连的哪个窗口、截图和按键方式; 拿不到的写 ?。"""
    from Mon import og
    from Mon.util.process import is_admin

    def device():
        info = og.device_manager.get_preferred_device()
        state = '已连接' if info.get('connected') else '没连上'
        return f"{state} · {info.get('resolution') or '分辨率 ?'} · {info.get('exe') or info.get('address') or '?'}"

    admin = '是' if is_admin() else '不是(游戏是管理员身份时按键会没反应)'
    return [
        f"AppRuntime {_app_version() or '?'} · {platform.platform()}",
        f'管理员身份: {admin}',
        f'安装位置: {os.getcwd()}',
        f'游戏窗口: {_try(device)}',
        f"截图方式: {_try(lambda: og.device_manager.get_preferred_capture())} · "
        f"正在用 {_try(lambda: type(og.device_manager.capture_method).__name__)}",
        f"按键方式: {_try(lambda: og.device_manager.config.get('interaction'))}",
        f"正在跑: {_try(lambda: type(og.executor.current_task).__name__ if og.executor.current_task else '没有任务')}",
    ]


def _read_lines(path, max_bytes=LOG_MAX_BYTES):
    """一行行读, 太大的只读末尾; 若启用了 log_crypto 加密日志则自动解密。"""
    try:
        try:
            from src.log_crypto import decrypt_line as decrypt_log_line
        except Exception:
            decrypt_log_line = None
        with open(path, 'rb') as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - max_bytes))
            if size > max_bytes:
                f.readline()  # 从半行开始的那行不要
            for line in f:
                text = line.decode('utf-8', errors='replace')
                if decrypt_log_line is not None:
                    try:
                        text = decrypt_log_line(text)
                    except Exception:
                        pass
                yield text
    except OSError as e:
        logger.warning(f'log export: read {path} failed: {e}')


class ErrorDigest:
    """边写日志边收 ERROR/CRITICAL: 只差数字的算同一条, 记次数和最后一次的时刻。"""

    def __init__(self):
        self.found = {}
        self._current = None

    def feed(self, line):
        if not LOG_STAMP.match(line):
            text = line.strip()
            if self._current is not None and text:
                self._current['last_line'] = text  # 堆栈的最后一行是异常本身
            return
        self._current = None
        level = line[24:].split(' ', 1)[0]
        if level not in ('ERROR', 'CRITICAL'):
            return
        text = line[24 + len(level):].strip()
        key = re.sub(r'\d+', '#', text)
        self._current = self.found.setdefault(key, {'count': 0})
        self._current.update(count=self._current['count'] + 1, time=line[:19], text=text, last_line='')

    def lines(self):
        latest = sorted(self.found.values(), key=lambda e: e['time'], reverse=True)[:ERROR_MAX]
        result = []
        for error in latest:
            times = f" (共 {error['count']} 次)" if error['count'] > 1 else ''
            result.append(f"{error['time']}{times} {error['text'][:ERROR_TEXT_MAX]}")
            if error['last_line']:
                result.append(f"    {error['last_line'][:ERROR_TEXT_MAX]}")
        return result


# ---------- 打包 ----------

def _masked_image(data, blur_area, quality):
    """图片字节 -> 特征码打了码的 jpg 字节; 解不开返回 None。"""
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    ok, jpg = cv2.imencode('.jpg', apply_blur_areas(image, blur_area, BLUR_ALGORITHM),
                           [cv2.IMWRITE_JPEG_QUALITY, quality])
    return jpg.tobytes() if ok else None


def export_name(plan):
    stamp = datetime.datetime.fromtimestamp(plan.now).strftime('%Y%m%d_%H%M%S')
    return f"AppRuntime日志_{re.sub(r'[^0-9A-Za-z一-鿿]+', '', plan.kind.title)}_{stamp}.zip"


def build_export(plan, dest_dir, note='', with_frames=True, blur_area=None, redact=None):
    """照 plan 打包到 dest_dir, 返回 zip 路径。"""
    redact = redact or Redactor(os.path.join(_config_dir(plan.root), 'Notification.json'))
    blur_area = blur_area or _default_blur_area()
    errors = ErrorDigest()
    listing, skipped = [], []

    def pause():
        pass

    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, export_name(plan))
    part = path + '.part'
    try:
        with zipfile.ZipFile(part, 'w', zipfile.ZIP_DEFLATED) as zf:
            def add_text(src, arcname, digest=None):
                info = zipfile.ZipInfo(arcname, time.localtime(max(_mtime(src), 315619200))[:6])
                info.compress_type = zipfile.ZIP_DEFLATED
                with zf.open(info, 'w', force_zip64=True) as out:
                    for line in _read_lines(src):
                        line = redact(line)
                        if digest is not None:
                            digest.feed(line)
                        out.write(line.encode('utf-8'))

            for src in plan.logs:
                name = os.path.basename(src)
                add_text(src, f'日志/{name}', errors)
            for src in plan.crash_logs:
                add_text(src, f'日志/{os.path.basename(src)}')
            names = [os.path.basename(p) for p in plan.logs + plan.crash_logs]
            listing.append('日志/  ' + (', '.join(names) if names else '没找到日志文件'))

            shots_dir = os.path.join(plan.root, 'screenshots')
            count = 0
            for src in plan.shots:
                try:
                    with open(src, 'rb') as f:
                        data = _masked_image(f.read(), blur_area, SHOT_JPEG_QUALITY)
                except OSError:
                    data = None
                if data is None:
                    continue
                rel = os.path.splitext(os.path.relpath(src, shots_dir))[0].replace('\\', '/')
                info = zipfile.ZipInfo(f'截图/{rel}.jpg', time.localtime(max(_mtime(src), 315619200))[:6])
                zf.writestr(info, data)
                count += 1
            if count:
                left = f', 更早的 {plan.shots_left} 张没带' if plan.shots_left else ''
                listing.append(f'截图/  {count} 张{left}')
            else:
                skipped.append(f'截图: 最近 {plan.days} 天没有')

            for src in plan.configs + plan.endgame:
                add_text(src, f'设置/{os.path.basename(src)}')
            listing.append(f'设置/  {len(plan.configs) + len(plan.endgame)} 个(不含通知设置)')

            info = {'note': note or '', 'kind': plan.kind.key, 'days': plan.days, 'packed': _stamp(plan.now),
                    'version': _app_version(), 'os': platform.platform()}
            zf.writestr(FEEDBACK_INFO, json.dumps(info, ensure_ascii=False, indent=1))
            zf.writestr(SUMMARY_NAME, redact(_summary(plan, note, None, errors.lines(), listing, skipped)))
        os.replace(part, path)
    except BaseException:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    logger.info(f'log export: {plan.kind.key} -> {os.path.basename(path)} {_size(path)} bytes')
    return path


def _summary(plan, note, run, errors, listing, skipped):
    lines = [
        f'AppRuntime 日志 · {plan.kind.title} · 导出于 {_stamp(plan.now)}',
        '',
        '【怎么回事】',
        (note or '').strip() or '(没填)',
        '',
        '【环境】',
        *environment_lines(),
        '',
        f'【最近的报错】(最近 {plan.days} 天)',
        *(errors or ['没有']),
    ]
    lines += ['', '【包里有】', *listing]
    if skipped:
        lines += ['', '【没带的】', *skipped]
    return '\n'.join(lines) + '\n'
