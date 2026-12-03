import base64
import json
from pathlib import Path

from Mon import Logger, og
from Mon.core.notifications import alert_error

logger = Logger.get_logger(__name__)
GAME_PACKAGES = ('sd', 'hd', 'uhd')
GAME_ASSETS_QUALITY_ERROR = 'Failed to read game assets quality config. Starting with HD assets.'


def _read_launcher_config(path, encoded=False):
    try:
        data = path.read_bytes()
        if encoded:
            # Kuro's launcher stores its UI state as Base64 with an XOR mask.
            data = bytes(value ^ 0x63 for value in base64.b64decode(data, validate=True))
        config = json.loads(data.decode('utf-8-sig'))
        return config if isinstance(config, dict) else {}
    except (OSError, ValueError, UnicodeError) as error:
        logger.debug(f'Could not read launcher config {path}: {error}')
        return {}


def detect_game_package(game_exe_path):
    """Read the selected Wuthering Waves bundle from this installation's launcher.

    Only return a package when the launcher UI state and its download manifest
    agree. During an update/repair the two can disagree for a while; forcing a
    ``-krqlv`` value in that window makes the game verify the wrong bundle and
    is a common cause of repeated "resource verification failed" restarts.
    """
    game_folder = Path(game_exe_path).parent
    state = _read_launcher_config(
        game_folder.parent / 'kr_game_cache' / 'platform_ui_state.bin', encoded=True,
    )
    active = state.get('activeGameScope')
    recent_games = state.get('recentGames')
    recent = recent_games.get('Aki') if isinstance(recent_games, dict) else None

    # A download manifest identifies the installed bundle only when unambiguous.
    manifest = _read_launcher_config(game_folder / 'launcherDownloadConfig.json')
    bundles = manifest.get('bundles')
    manifest_package = None
    if isinstance(bundles, dict):
        packages = {name.lower() for name in bundles if name.lower() in GAME_PACKAGES}
        if len(packages) == 1:
            manifest_package = packages.pop()

    for scope in (active, recent):
        if not isinstance(scope, dict):
            continue
        if scope is active and scope.get('gameIdentity') != 'Aki':
            continue
        package = scope.get('bundleName')
        if isinstance(package, str) and package.lower() in GAME_PACKAGES:
            package = package.lower()
            if manifest_package and package != manifest_package:
                logger.warning(
                    'launcher bundle mismatch: ui={} manifest={}; omit -krqlv so the launcher decides'.format(
                        package, manifest_package))
                return None
            return package

    return manifest_package


def get_game_launch_arguments():
    """Detect the launcher selection on each launch; never force a guessed bundle."""
    device_manager = getattr(og, 'device_manager', None)
    if device_manager is not None:
        device = device_manager.get_preferred_device()
        if device and device.get('device') == 'windows':
            game_exe_path = device_manager.get_exe_path(device)
            if game_exe_path and (package := detect_game_package(game_exe_path)):
                logger.info(f'Detected game package {package} from launcher config')
                return f'-krqlv={package}'
    # 检测不到时宁可不传参数，让启动器按自身状态决定；强塞 -krqlv=hd 会在
    # 用户实际安装 SD/UHD 时触发资源校验失败并陷入修复重启循环。
    logger.warning(GAME_ASSETS_QUALITY_ERROR)
    app = getattr(og, 'app', None)
    message = app.tr(GAME_ASSETS_QUALITY_ERROR) if app is not None else GAME_ASSETS_QUALITY_ERROR
    alert_error(message, tray=True)
    return ''
