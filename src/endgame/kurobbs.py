"""KuroBBS (库街区) optional resonator roster importer (CN official server only)."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

import requests

from Mon import Logger

from src.char.BaseChar import Elements
from src.endgame.accounts import (
    DEFAULT_ACCOUNT,
    kurobbs_checkin_state_path,
    kurobbs_config_path,
    list_endgame_accounts,
)
from src.endgame.characters import ROVER, ROVER_FORMS, all_characters, match_member
from src.endgame.paths import config_dir
from src.endgame.roster import MAX_CHAIN, RosterBook

logger = Logger.get_logger(__name__)

ROLE_LIST_URL = 'https://api.kurobbs.com/user/role/findRoleList'
REQUEST_TOKEN_URL = 'https://api.kurobbs.com/aki/roleBox/requestToken'
REFRESH_URL = 'https://api.kurobbs.com/aki/roleBox/akiBox/refreshData'
ROLE_DATA_URL = 'https://api.kurobbs.com/aki/roleBox/akiBox/roleData'
USER_MINE_URL = 'https://api.kurobbs.com/user/mineV2'
DEFAULT_ROLE_URL = 'https://api.kurobbs.com/gamer/role/default'
GAME_SIGN_URL = 'https://api.kurobbs.com/encourage/signIn/v2'
COMMUNITY_SIGN_URL = 'https://api.kurobbs.com/user/signIn'
SDK_LOGIN_H5_URL = 'https://api.kurobbs.com/user/sdkLoginForH5'
SDK_LOGIN_APP_URL = 'https://api.kurobbs.com/user/sdkLogin'
KURO_WEB_URL = 'https://www.kurobbs.com/'
GAME_ID_WW = '3'
DEFAULT_SERVER_ID = '76402e5b20be2c39f095a152090afddc'
DEFAULT_TIMEOUT = 15
_BEIJING_TZ = timezone(timedelta(hours=8))
_DEFAULT_DEVCODE = '2fba3859fe9bfe9099f2696b8648c2c6'
_CONFIG_DEFAULT = {'token': '', 'role_id': '', 'auto_checkin': True}

_ROVER_ATTR_HINTS = {
    '衍射': Elements.SPECTRO,
    '光': Elements.SPECTRO,
    '气动': Elements.WIND,
    '氣動': Elements.WIND,
    '风': Elements.WIND,
    '風': Elements.WIND,
    '湮灭': Elements.HAVOC,
    '湮滅': Elements.HAVOC,
    '暗': Elements.HAVOC,
    '导电': Elements.ELECTRIC,
    '導電': Elements.ELECTRIC,
    '雷': Elements.ELECTRIC,
}

_ATTR_ID_TO_ELEMENT = {
    1: Elements.ICE,
    2: Elements.FIRE,
    3: Elements.ELECTRIC,
    4: Elements.WIND,
    5: Elements.SPECTRO,
    6: Elements.HAVOC,
}


@dataclass(frozen=True)
class KuroImportResult:
    roles: dict = field(default_factory=dict)  # class_name -> chain (0..6)
    rover_forms: dict = field(default_factory=dict)  # Elements -> chain (0..6)
    unmatched: tuple = ()
    role_id: str = ''
    role_name: str = ''


def _headers(token, source='h5', dev_code=None, bat=None):
    token_str = str(token or '').strip()
    if not token_str:
        raise ValueError('请先填写库街区 token')
    dev = str(dev_code or '').strip() or _DEFAULT_DEVCODE or str(uuid.uuid4())
    if source == 'android':
        headers = {
            'osversion': 'Android',
            'devcode': dev,
            'devCode': dev,
            'countrycode': 'CN',
            'ip': '10.0.2.233',
            'model': '2211133C',
            'source': 'android',
            'lang': 'zh-Hans',
            'version': '1.0.9',
            'versioncode': '1090',
            'token': token_str,
            'content-type': 'application/x-www-form-urlencoded; charset=utf-8',
            'accept-encoding': 'gzip',
            'user-agent': 'okhttp/3.10.0',
        }
    else:
        headers = {
            'token': token_str,
            'source': 'h5',
            'devCode': dev,
            'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://www.kurobbs.com/',
            'Origin': 'https://www.kurobbs.com',
        }
    if bat:
        headers['b-at'] = str(bat).strip()
    return headers


def _is_auth_or_source_error(payload):
    if not isinstance(payload, dict):
        return False
    code = payload.get('code')
    msg = str(payload.get('msg') or payload.get('message') or '')
    return code in (220, '220', 401, '401', 403, '403') or any(
        hint in msg for hint in ('登录已过期', '重新登录', '禁止访问')
    )


def _post_kuro(
    client,
    url,
    token,
    data,
    *,
    source='h5',
    dev_code=None,
    bat=None,
    timeout=DEFAULT_TIMEOUT,
    allow_fallback=True,
):
    used_source = source or 'h5'
    payload = _post_json(
        client,
        url,
        _headers(token, source=used_source, dev_code=dev_code, bat=bat),
        data,
        timeout,
    )
    if allow_fallback and used_source == 'h5' and _is_auth_or_source_error(payload):
        used_source = 'android'
        payload = _post_json(
            client,
            url,
            _headers(token, source=used_source, dev_code=dev_code, bat=bat),
            data,
            timeout,
        )
    return payload, used_source


def _check_api_payload(payload, action):
    if not isinstance(payload, dict):
        raise ValueError(f'{action} 返回格式异常')
    code = payload.get('code')
    if code not in (200, '200', 0, '0', None) or payload.get('success') is False:
        msg = str(payload.get('msg') or payload.get('message') or f'code={code}')
        raise ValueError(f'{action} 失败: {msg}')
    return payload.get('data')


def fetch_default_roles(token, dev_code=None, session=None, timeout=DEFAULT_TIMEOUT):
    """Fetch default game roles via /gamer/role/default using h5 headers (fallback android)."""
    client = session or requests
    payload, used_source = _post_kuro(
        client,
        DEFAULT_ROLE_URL,
        token,
        {'gameId': GAME_ID_WW},
        source='h5',
        dev_code=dev_code,
        timeout=timeout,
    )
    data = _check_api_payload(payload, '获取默认游戏角色')
    items = []
    if isinstance(data, dict):
        items = data.get('defaultRoleList') or data.get('roleList') or []
        if not items and data.get('roleId'):
            items = [data]
    elif isinstance(data, list):
        items = data
    roles = [item for item in items if isinstance(item, dict) and item.get('roleId')]
    return roles, used_source


def request_role_box_token(
    token,
    role_id,
    user_id,
    server_id=DEFAULT_SERVER_ID,
    source='h5',
    dev_code=None,
    session=None,
    timeout=DEFAULT_TIMEOUT,
):
    """Exchange a KuroBBS token for the roleBox b-at accessToken."""
    uid = str(role_id or '').strip()
    user_str = str(user_id or '').strip()
    if not uid or not user_str:
        return ''
    srv = str(server_id or DEFAULT_SERVER_ID).strip() or DEFAULT_SERVER_ID
    client = session or requests
    try:
        payload = _post_json(
            client,
            REQUEST_TOKEN_URL,
            _headers(token, source=source, dev_code=dev_code),
            {'serverId': srv, 'roleId': uid, 'userId': user_str},
            timeout,
        )
        data = payload.get('data') if isinstance(payload, dict) else None
        if isinstance(data, dict):
            return str(data.get('accessToken') or '').strip()
    except Exception as e:  # noqa: BLE001
        logger.debug(f'kurobbs: requestToken skipped ({e})')
    return ''


def fetch_bound_roles(token, dev_code=None, session=None, timeout=DEFAULT_TIMEOUT):
    """Query Wuthering Waves roles bound to this KuroBBS token."""
    client = session or requests
    try:
        payload, _ = _post_kuro(
            client,
            ROLE_LIST_URL,
            token,
            {'gameId': GAME_ID_WW},
            source='h5',
            dev_code=dev_code,
            timeout=timeout,
        )
    except ValueError:
        raise

    data = _check_api_payload(payload, '获取绑定角色')
    items = data if isinstance(data, list) else (data.get('list') if isinstance(data, dict) else None)
    roles = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        role_id = str(item.get('roleId') or '').strip()
        if not role_id:
            continue
        roles.append({
            'roleId': role_id,
            'roleName': str(item.get('roleName') or '').strip(),
            'serverId': str(item.get('serverId') or DEFAULT_SERVER_ID).strip(),
            'serverName': str(item.get('serverName') or '').strip(),
            'userId': str(item.get('userId') or '').strip(),
        })
    return roles


def fetch_role_box(
    token,
    role_id,
    server_id=DEFAULT_SERVER_ID,
    user_id='',
    dev_code=None,
    source='h5',
    session=None,
    timeout=DEFAULT_TIMEOUT,
):
    """Refresh (best-effort) and fetch the resonator box payload for a UID."""
    uid = str(role_id or '').strip()
    if not uid:
        raise ValueError('缺少游戏 UID (roleId)')
    srv = str(server_id or DEFAULT_SERVER_ID).strip() or DEFAULT_SERVER_ID
    user_str = str(user_id or '').strip()
    used_source = source or 'h5'
    client = session or requests

    if not user_str:
        try:
            roles, used_source = fetch_default_roles(token, dev_code=dev_code, session=client, timeout=timeout)
            matched = next((r for r in roles if str(r.get('roleId') or '') == uid), None)
            if matched is None:
                matched = next((r for r in roles if str(r.get('gameId') or '') == GAME_ID_WW), None)
            if matched:
                user_str = str(matched.get('userId') or '').strip()
                srv = str(matched.get('serverId') or srv).strip() or srv
        except Exception as e:  # noqa: BLE001
            logger.debug(f'kurobbs: defaultRole lookup skipped ({e})')

    bat = request_role_box_token(
        token, uid, user_str, server_id=srv, source=used_source, dev_code=dev_code, session=client, timeout=timeout,
    )
    body = {'gameId': GAME_ID_WW, 'roleId': uid, 'serverId': srv}
    if user_str:
        body['userId'] = user_str
    headers = _headers(token, source=used_source, dev_code=dev_code, bat=bat)

    try:
        client.post(REFRESH_URL, headers=headers, data=body, timeout=timeout)
    except requests.RequestException as e:
        logger.debug(f'kurobbs: refreshData skipped ({e})')

    payload = _post_json(client, ROLE_DATA_URL, headers, body, timeout)
    if used_source == 'h5' and _is_auth_or_source_error(payload):
        used_source = 'android'
        bat = request_role_box_token(
            token, uid, user_str, server_id=srv, source=used_source, dev_code=dev_code, session=client, timeout=timeout,
        )
        headers = _headers(token, source=used_source, dev_code=dev_code, bat=bat)
        payload = _post_json(client, ROLE_DATA_URL, headers, body, timeout)

    data = _check_api_payload(payload, '读取角色数据')
    return data if isinstance(data, dict) else {}


def _extract_chain(item):
    for key in ('chainUnlockNum', 'chainNum', 'chain', 'resonanceChain'):
        val = item.get(key)
        if val is not None and not isinstance(val, bool):
            try:
                return max(0, min(MAX_CHAIN, int(val)))
            except (TypeError, ValueError):
                pass
    return 0


def _rover_form_from_item(item, raw_name):
    for hint, element in _ROVER_ATTR_HINTS.items():
        if hint in raw_name:
            return element
    attr_id = item.get('attributeId')
    if attr_id is not None:
        try:
            elem = _ATTR_ID_TO_ELEMENT.get(int(attr_id))
            if elem in ROVER_FORMS:
                return elem
        except (TypeError, ValueError):
            pass
    return None


def parse_kurobbs_roles(payload, role_id='', role_name=''):
    """Parse KuroBBS roleData payload into ``KuroImportResult``."""
    data = payload.get('data') if isinstance(payload, dict) and 'data' in payload else payload
    raw_list = None
    if isinstance(data, dict):
        raw_list = data.get('roleList') or data.get('roles')
    elif isinstance(data, list):
        raw_list = data

    known = all_characters()
    roles = {}
    rover_forms = {}
    unmatched = []
    for item in raw_list or ():
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get('roleName') or item.get('name') or '').strip()
        if not raw_name:
            continue
        chain = _extract_chain(item)
        matched = match_member(raw_name, known)
        if matched is None and '漂泊者' in raw_name:
            matched = ROVER
        if matched is None:
            unmatched.append(raw_name)
            continue
        if matched == ROVER:
            form = _rover_form_from_item(item, raw_name)
            targets = (form,) if form in ROVER_FORMS else ROVER_FORMS
            for target_form in targets:
                prev = rover_forms.get(target_form)
                rover_forms[target_form] = chain if prev is None else max(prev, chain)
        else:
            prev = roles.get(matched)
            roles[matched] = chain if prev is None else max(prev, chain)

    return KuroImportResult(
        roles=roles,
        rover_forms=rover_forms,
        unmatched=tuple(unmatched),
        role_id=str(role_id or ''),
        role_name=str(role_name or ''),
    )


def apply_imported_roster(existing_book, result, replace_owned=True):
    """Merge ``KuroImportResult`` into a ``RosterBook`` copy."""
    base = existing_book if isinstance(existing_book, RosterBook) else RosterBook()
    chains = dict(base.chains)
    rover_chains = dict(base.rover_chains)
    members = set() if replace_owned else set(base.members)
    rover_forms = set(ROVER_FORMS) if not base.rover_forms else set(base.rover_forms)

    for class_name, chain in result.roles.items():
        chains[class_name] = max(0, min(MAX_CHAIN, int(chain)))
        members.add(class_name)
    for form, chain in result.rover_forms.items():
        rover_chains[form] = max(0, min(MAX_CHAIN, int(chain)))
        rover_forms.add(form)

    return RosterBook(
        chains=chains,
        rover_chains=rover_chains,
        members=members,
        rover_forms=rover_forms,
    )


def import_kurobbs_roster(
    token,
    role_id='',
    server_id='',
    user_id='',
    dev_code=None,
    replace_owned=True,
    existing_book=None,
    session=None,
):
    """Fetch roles from KuroBBS and return ``(new_book, KuroImportResult)``."""
    uid = str(role_id or '').strip()
    srv = str(server_id or '').strip()
    user_str = str(user_id or '').strip()
    role_name = ''
    used_source = 'h5'

    if not uid or not user_str:
        try:
            default_roles, used_source = fetch_default_roles(token, dev_code=dev_code, session=session)
        except Exception:  # noqa: BLE001
            default_roles = []
        matched = None
        if uid:
            matched = next((r for r in default_roles if str(r.get('roleId') or '') == uid), None)
        if matched is None:
            matched = next((r for r in default_roles if str(r.get('gameId') or '') == GAME_ID_WW), None)
        if matched is None and default_roles:
            matched = default_roles[0]
        if matched:
            uid = uid or str(matched.get('roleId') or '').strip()
            srv = srv or str(matched.get('serverId') or '').strip()
            user_str = user_str or str(matched.get('userId') or '').strip()
            role_name = role_name or str(matched.get('roleName') or '').strip()

    if not uid:
        bound = fetch_bound_roles(token, dev_code=dev_code, session=session)
        if not bound:
            raise ValueError('该库街区账号下未找到绑定的鸣潮角色（仅支持国服官服）')
        uid = bound[0]['roleId']
        srv = srv or bound[0]['serverId']
        user_str = user_str or bound[0].get('userId', '')
        role_name = bound[0]['roleName']

    data = fetch_role_box(
        token,
        uid,
        server_id=srv or DEFAULT_SERVER_ID,
        user_id=user_str,
        dev_code=dev_code,
        source=used_source,
        session=session,
    )
    result = parse_kurobbs_roles(data, role_id=uid, role_name=role_name)
    if not result.roles and not result.rover_forms:
        raise ValueError('库街区返回的角色列表为空，请先在库街区 App 打开一次鸣潮战绩卡片刷新数据')
    new_book = apply_imported_roster(existing_book, result, replace_owned=replace_owned)
    return new_book, result


# ---------------- 配置持久化与每日自动签到 ----------------

@dataclass(frozen=True)
class KuroCheckinResult:
    game_ok: bool
    game_msg: str
    community_ok: bool
    community_msg: str
    already_done: bool = False
    summary: str = ''


def _read_profile_kuro(account):
    key = str(account or '').strip()
    if not key:
        return '', '', '', ''
    try:
        from src.task.account.AccountProfileStore import AccountProfileStore
        entry = AccountProfileStore(config_dir()).get(key)
        tok = str(entry.get('kuro_token') or '').strip()
        uid = str(entry.get('kuro_role_id') or entry.get('feature_code') or '').strip()
        user_id = str(entry.get('kuro_user_id') or '').strip()
        dev_code = str(entry.get('dev_code') or '').strip()
        return tok, uid, user_id, dev_code
    except Exception as e:  # noqa: BLE001
        logger.debug(f'kurobbs: read profile failed for {key}: {e}')
        return '', '', '', ''


def _list_profile_kuro_accounts():
    try:
        from src.task.account.AccountProfileStore import AccountProfileStore
        profiles = AccountProfileStore(config_dir()).load().get('profiles', {})
        return [
            str(k).strip()
            for k, v in profiles.items()
            if str(k or '').strip() and isinstance(v, dict) and str(v.get('kuro_token') or '').strip()
        ]
    except Exception as e:  # noqa: BLE001
        logger.debug(f'kurobbs: list profile accounts failed: {e}')
        return []


def load_kurobbs_config(account=None, path=None):
    target = Path(path) if path else kurobbs_config_path(account)
    cfg = dict(_CONFIG_DEFAULT)
    try:
        stored = json.loads(target.read_text(encoding='utf-8'))
    except FileNotFoundError:
        stored = None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.warning(f'kurobbs: read config failed {target}: {e}')
        stored = None
    if isinstance(stored, dict):
        cfg['token'] = str(stored.get('token') or '').strip()
        cfg['role_id'] = str(stored.get('role_id') or '').strip()
        cfg['auto_checkin'] = bool(stored.get('auto_checkin', True))

    if path is None and str(account or '').strip():
        prof_token, prof_uid, prof_user_id, prof_dev_code = _read_profile_kuro(account)
        if prof_token:
            cfg['token'] = prof_token
        if not cfg['role_id'] and prof_uid:
            cfg['role_id'] = prof_uid
        if prof_user_id:
            cfg['user_id'] = prof_user_id
        if prof_dev_code:
            cfg['dev_code'] = prof_dev_code
    return cfg


def save_kurobbs_config(data, account=None, path=None):
    target = Path(path) if path else kurobbs_config_path(account)
    payload = {
        'token': str((data or {}).get('token') or '').strip(),
        'role_id': str((data or {}).get('role_id') or '').strip(),
        'auto_checkin': bool((data or {}).get('auto_checkin', True)),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.tmp')
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(target)

    acc_key = str(account or '').strip()
    if path is None and acc_key:
        try:
            from src.task.account.AccountProfileStore import AccountProfileStore
            kwargs = {'kuro_token': payload['token']}
            if payload['role_id']:
                kwargs['kuro_role_id'] = payload['role_id']
            user_id = str((data or {}).get('user_id') or '').strip()
            dev_code = str((data or {}).get('dev_code') or '').strip()
            if user_id:
                kwargs['kuro_user_id'] = user_id
            if dev_code:
                kwargs['dev_code'] = dev_code
            AccountProfileStore(config_dir()).update_identity(acc_key, **kwargs)
        except Exception as e:  # noqa: BLE001
            logger.warning(f'kurobbs: sync token to profile failed ({acc_key}): {e}')
    return target


def beijing_today(now=None):
    """Return ``('YYYY-MM-DD', 'MM')`` in Asia/Shanghai (UTC+8)."""
    if now is None:
        dt = datetime.now(_BEIJING_TZ)
    elif now.tzinfo is None:
        dt = now.replace(tzinfo=_BEIJING_TZ)
    else:
        dt = now.astimezone(_BEIJING_TZ)
    return dt.strftime('%Y-%m-%d'), dt.strftime('%m')


def _is_already_signed(code, msg):
    if code in (1511, '1511'):
        return True
    text = str(msg or '')
    return any(word in text for word in ('已签到', '重复签到', '已簽到', '重複簽到'))


def _is_sign_ok(payload):
    if not isinstance(payload, dict):
        return False, '响应格式异常', False
    code = payload.get('code')
    msg = str(payload.get('msg') or payload.get('message') or '')
    if _is_already_signed(code, msg):
        return True, msg or '今日已签到', True
    if payload.get('success') is True or code in (200, '200', 0, '0'):
        return True, msg or '签到成功', False
    return False, msg or f'code={code}', False


def _post_json(client, url, headers, data, timeout):
    try:
        resp = client.post(url, headers=headers, data=data, timeout=timeout)
        resp.raise_for_status()
        payload = resp.json()
    except requests.RequestException as e:
        raise ValueError(f'请求失败: {e}') from e
    except ValueError as e:
        raise ValueError(f'响应解析失败: {e}') from e
    if not isinstance(payload, dict):
        raise ValueError('返回格式异常')
    return payload


def checkin_kurobbs(token, role_id='', user_id='', dev_code=None, session=None, timeout=DEFAULT_TIMEOUT, now=None):
    """Perform KuroBBS game + community daily check-in (referencing leeezep/kurobbs_auto_checkin)."""
    client = session or requests
    _, month_str = beijing_today(now)
    used_source = 'h5'
    resolved_user_id = str(user_id or '').strip()

    game_ok = False
    game_msg = ''
    game_already = False
    try:
        role_list = []
        try:
            role_list, used_source = fetch_default_roles(token, dev_code=dev_code, session=client, timeout=timeout)
        except Exception:  # noqa: BLE001
            role_list = []

        if not role_list:
            mine_payload, used_source = _post_kuro(
                client, USER_MINE_URL, token, {'type': 1}, source=used_source, dev_code=dev_code, timeout=timeout,
            )
            mine_data = _check_api_payload(mine_payload, '获取库街区用户信息') or {}
            resolved_user_id = resolved_user_id or str((mine_data.get('mine') or {}).get('userId') or '')

            role_payload, used_source = _post_kuro(
                client,
                DEFAULT_ROLE_URL,
                token,
                {'queryUserId': resolved_user_id or 0},
                source=used_source,
                dev_code=dev_code,
                timeout=timeout,
            )
            role_data = _check_api_payload(role_payload, '获取默认游戏角色') or {}
            role_list = role_data.get('defaultRoleList') or []

        if not role_list:
            raise ValueError('未找到默认游戏角色')

        wanted_uid = str(role_id or '').strip()
        chosen = None
        if wanted_uid:
            chosen = next((r for r in role_list if str(r.get('roleId') or '') == wanted_uid), None)
        if chosen is None:
            chosen = next((r for r in role_list if str(r.get('gameId') or '') == GAME_ID_WW), None)
        if chosen is None:
            chosen = role_list[0]

        sign_data = {
            'gameId': chosen.get('gameId', 3),
            'serverId': chosen.get('serverId', DEFAULT_SERVER_ID),
            'roleId': chosen.get('roleId', 0),
            'userId': chosen.get('userId', resolved_user_id or 0),
            'reqMonth': month_str,
        }
        sign_payload, used_source = _post_kuro(
            client, GAME_SIGN_URL, token, sign_data, source=used_source, dev_code=dev_code, timeout=timeout,
        )
        game_ok, game_msg, game_already = _is_sign_ok(sign_payload)
    except Exception as e:  # noqa: BLE001
        game_ok = False
        game_msg = str(e)

    comm_ok = False
    comm_msg = ''
    comm_already = False
    try:
        comm_payload, _ = _post_kuro(
            client, COMMUNITY_SIGN_URL, token, {'gameId': 2}, source=used_source, dev_code=dev_code, timeout=timeout,
        )
        comm_ok, comm_msg, comm_already = _is_sign_ok(comm_payload)
    except Exception as e:  # noqa: BLE001
        comm_ok = False
        comm_msg = str(e)

    already_done = bool(game_ok and comm_ok and game_already and comm_already)
    parts = []
    if game_ok:
        parts.append('游戏今日已签到' if game_already else '游戏签到成功')
    else:
        parts.append(f'游戏签到失败({game_msg})')
    if comm_ok:
        parts.append('社区今日已签到' if comm_already else '社区签到成功')
    else:
        parts.append(f'社区签到失败({comm_msg})')

    return KuroCheckinResult(
        game_ok=game_ok,
        game_msg=game_msg,
        community_ok=comm_ok,
        community_msg=comm_msg,
        already_done=already_done,
        summary='，'.join(parts),
    )


def load_checkin_state(path=None):
    target = Path(path) if path else kurobbs_checkin_state_path()
    try:
        data = json.loads(target.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        logger.warning(f'kurobbs: read checkin state failed {target}: {e}')
        return {}
    return data if isinstance(data, dict) else {}


def save_checkin_state(state, path=None):
    target = Path(path) if path else kurobbs_checkin_state_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + '.tmp')
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(target)
    return target


def maybe_daily_kurobbs_checkin(
    account=None,
    force=False,
    session=None,
    now=None,
    config_path=None,
    state_path=None,
):
    """Run KuroBBS check-in once per Beijing day for the account if token & auto_checkin are set."""
    cfg = load_kurobbs_config(account=account, path=config_path)
    token = cfg.get('token', '').strip()
    if not token:
        return None
    if not force and not cfg.get('auto_checkin', True):
        return None

    today, _ = beijing_today(now)
    state_key = str(account or '').strip() or '__default__'
    state = load_checkin_state(path=state_path)
    if not force and isinstance(state.get(state_key), dict) and state[state_key].get('last_date') == today:
        return None

    result = checkin_kurobbs(
        token,
        role_id=cfg.get('role_id', ''),
        user_id=cfg.get('user_id', ''),
        dev_code=cfg.get('dev_code', ''),
        session=session,
        now=now,
    )
    if result.game_ok or result.community_ok:
        state[state_key] = {'last_date': today, 'summary': result.summary}
        save_checkin_state(state, path=state_path)
        logger.info(f'库街区每日签到 ({account or "默认"}): {result.summary}')
    else:
        logger.warning(f'库街区每日签到失败 ({account or "默认"}): {result.summary}')
    return result


def run_all_due_kurobbs_checkins(accounts=None, session=None, now=None, state_path=None):
    """Run due daily KuroBBS check-ins across configured accounts, deduplicated by token."""
    if accounts is None:
        keys = [key for key, _ in list_endgame_accounts()]
        for acc in _list_profile_kuro_accounts():
            if acc not in keys:
                keys.append(acc)
    else:
        keys = list(accounts)
    if DEFAULT_ACCOUNT not in keys:
        keys.append(DEFAULT_ACCOUNT)

    seen_tokens = set()
    results = {}
    for key in keys:
        cfg = load_kurobbs_config(account=key)
        token = cfg.get('token', '').strip()
        if not token:
            continue
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        if token_hash in seen_tokens:
            continue
        seen_tokens.add(token_hash)
        try:
            res = maybe_daily_kurobbs_checkin(account=key, session=session, now=now, state_path=state_path)
            if res is not None:
                results[key or DEFAULT_ACCOUNT] = res
        except Exception as e:  # noqa: BLE001
            logger.warning(f'库街区每日签到异常 ({key or "默认"}): {e}')
    return results


_STARTUP_LOCK = threading.Lock()
_STARTUP_STARTED = False


def start_background_checkin(delay_seconds=3.0, runner=None):
    """Run due daily KuroBBS check-ins once in a background daemon thread at app startup."""
    global _STARTUP_STARTED
    with _STARTUP_LOCK:
        if _STARTUP_STARTED:
            return None
        _STARTUP_STARTED = True

    fn = runner or run_all_due_kurobbs_checkins

    def _worker():
        if delay_seconds and delay_seconds > 0:
            time.sleep(delay_seconds)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            logger.warning(f'库街区启动自动签到异常: {e}')

    thread = threading.Thread(target=_worker, name='kurobbs-daily-checkin', daemon=True)
    thread.start()
    return thread


def install():
    start_background_checkin(delay_seconds=3.0)
    return True


@dataclass(frozen=True)
class KuroLoginResult:
    token: str
    dev_code: str = ''
    user_id: str = ''
    role_id: str = ''
    source: str = 'h5'


def _normalize_mobile(mobile):
    text = str(mobile or '').strip().replace(' ', '').replace('-', '')
    if text.startswith('+86'):
        text = text[3:]
    elif text.startswith('86') and len(text) == 13:
        text = text[2:]
    return text


def login_kurobbs_sms(mobile, code, source='h5', dev_code=None, session=None, timeout=DEFAULT_TIMEOUT):
    """Exchange phone number + unconsumed SMS OTP for a KuroBBS token (H5 default or Android)."""
    mobile_clean = _normalize_mobile(mobile)
    if not mobile_clean.isdigit() or len(mobile_clean) < 7:
        raise ValueError('请输入有效的手机号')
    code_clean = str(code or '').strip()
    if not code_clean:
        raise ValueError('请输入短信验证码')

    src = 'android' if str(source or '').strip().lower() == 'android' else 'h5'
    dev = str(dev_code or '').strip() or uuid.uuid4().hex.upper()
    url = SDK_LOGIN_APP_URL if src == 'android' else SDK_LOGIN_H5_URL
    headers = _headers('__login__', source=src, dev_code=dev)
    headers.pop('token', None)
    if src == 'android':
        headers['distinct_id'] = dev

    client = session or requests
    payload = _post_json(
        client,
        url,
        headers,
        {'mobile': mobile_clean, 'code': code_clean, 'devCode': dev},
        timeout,
    )
    data = _check_api_payload(payload, '库街区验证码登录')
    if not isinstance(data, dict):
        raise ValueError('库街区登录返回格式异常')

    token = str(data.get('token') or '').strip()
    if not token:
        raise ValueError('登录成功但未返回 token')
    user_id = str(data.get('userId') or '').strip()
    role_id = ''
    try:
        roles, _ = fetch_default_roles(token, dev_code=dev, session=client, timeout=timeout)
        ww_role = next((r for r in roles if str(r.get('gameId') or '') == GAME_ID_WW), None)
        chosen = ww_role or (roles[0] if roles else None)
        if chosen:
            role_id = str(chosen.get('roleId') or '').strip()
            user_id = user_id or str(chosen.get('userId') or '').strip()
    except Exception:  # noqa: BLE001
        pass
    return KuroLoginResult(token=token, dev_code=dev, user_id=user_id, role_id=role_id, source=src)


def _launch_kuro_browser(pw):
    last_err = None
    for channel in ('msedge', 'chrome', None):
        try:
            kwargs = {'headless': False}
            if channel:
                kwargs['channel'] = channel
            return pw.chromium.launch(**kwargs)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise ValueError('未检测到可用的 Edge/Chrome 浏览器，请改用「短信验证码获取」或手动粘贴 Token') from last_err


def capture_kurobbs_web_token(
    timeout_seconds=180,
    cancel_event=None,
    url=KURO_WEB_URL,
    playwright_factory=None,
):
    """Open www.kurobbs.com in a visible browser and capture token/devCode after user login."""
    if playwright_factory is None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise ValueError('当前环境未安装 Playwright，请改用「短信验证码获取」或手动粘贴 Token') from exc
        playwright_factory = sync_playwright

    captured = {'token': '', 'dev_code': ''}
    closed = {'flag': False}

    def _on_request(request):
        try:
            req_url = str(getattr(request, 'url', '') or '')
            if 'api.kurobbs.com' not in req_url:
                return
            hdrs = getattr(request, 'headers', None) or {}
            lowered = {str(k).lower(): str(v).strip() for k, v in hdrs.items() if v is not None}
            tok = lowered.get('token', '')
            if tok and len(tok) >= 16:
                captured['token'] = tok
                dev = lowered.get('devcode', '')
                if dev:
                    captured['dev_code'] = dev
        except Exception:  # noqa: BLE001
            pass

    def _on_close(*_):
        closed['flag'] = True

    with playwright_factory() as pw:
        browser = _launch_kuro_browser(pw)
        try:
            context = browser.new_context()
            page = context.new_page()
            page.on('request', _on_request)
            page.on('close', _on_close)
            page.goto(url, wait_until='domcontentloaded')

            deadline = time.monotonic() + max(5.0, float(timeout_seconds or 180))
            while not captured['token']:
                if cancel_event is not None and cancel_event.is_set():
                    raise ValueError('已取消网页登录获取')
                if closed['flag']:
                    raise ValueError('已取消网页登录获取')
                if time.monotonic() >= deadline:
                    raise ValueError('等待网页登录超时，请重试或改用短信验证码获取')
                try:
                    for cookie in context.cookies():
                        if str(cookie.get('name') or '').lower() == 'token':
                            val = str(cookie.get('value') or '').strip()
                            if len(val) >= 16:
                                captured['token'] = val
                                break
                except Exception:  # noqa: BLE001
                    pass
                if captured['token']:
                    break
                page.wait_for_timeout(300)
        finally:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass

    token = captured['token']
    dev_code = captured['dev_code']
    role_id = ''
    user_id = ''
    try:
        roles, _ = fetch_default_roles(token, dev_code=dev_code or None)
        ww_role = next((r for r in roles if str(r.get('gameId') or '') == GAME_ID_WW), None)
        chosen = ww_role or (roles[0] if roles else None)
        if chosen:
            role_id = str(chosen.get('roleId') or '').strip()
            user_id = str(chosen.get('userId') or '').strip()
    except Exception:  # noqa: BLE001
        pass
    return KuroLoginResult(token=token, dev_code=dev_code, user_id=user_id, role_id=role_id, source='h5')
