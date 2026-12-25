"""KuroBBS (库街区) optional resonator roster importer (CN official server only)."""

import base64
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
CALC_REFRESH_URL = 'https://api.kurobbs.com/aki/calculator/refreshData'
CALC_OWNED_ROLE_URL = 'https://api.kurobbs.com/aki/calculator/ownedRole/roleInfo'
CALC_LIST_ROLE_URL = 'https://api.kurobbs.com/aki/calculator/listRole'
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
_CONFIG_DEFAULT = {'token': '', 'app_token': '', 'role_id': '', 'auto_checkin': True}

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
    chains_included: bool = True
    fallback_used: bool = False


_IOS_UA = (
    'Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) '
    'AppleWebKit/605.1.15 (KHTML, like Gecko)  KuroGameBox/3.5.0'
)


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
            'did': dev,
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
    elif source == 'ios':
        headers = {
            'token': token_str,
            'source': 'ios',
            'did': dev,
            'devCode': dev,
            'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8',
            'User-Agent': _IOS_UA,
        }
    else:
        headers = {
            'token': token_str,
            'source': 'h5',
            'did': dev,
            'devCode': dev,
            'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'https://www.kurobbs.com/',
            'Origin': 'https://www.kurobbs.com',
        }
    if bat is not None:
        headers['b-at'] = str(bat).strip()
    return headers


def _is_auth_or_source_error(payload):
    if not isinstance(payload, dict):
        return False
    code = payload.get('code')
    msg = str(payload.get('msg') or payload.get('message') or '')
    return code in (220, '220', 401, '401', 403, '403', 1090, '1090', 10901, '10901') or any(
        hint in msg for hint in ('登录已过期', '重新登录', '禁止访问', '数据令牌已失效')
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
    user_id='',
    server_id=DEFAULT_SERVER_ID,
    source='h5',
    dev_code=None,
    session=None,
    timeout=DEFAULT_TIMEOUT,
):
    """Exchange a KuroBBS token for the roleBox b-at accessToken."""
    uid = str(role_id or '').strip()
    if not uid:
        return ''
    srv = str(server_id or DEFAULT_SERVER_ID).strip() or DEFAULT_SERVER_ID
    client = session or requests
    body = {'serverId': srv, 'roleId': uid}
    if str(user_id or '').strip():
        body['userId'] = str(user_id).strip()
    try:
        payload = _post_json(
            client,
            REQUEST_TOKEN_URL,
            _headers(token, source=source, dev_code=dev_code, bat=''),
            body,
            timeout,
        )
        data = payload.get('data') if isinstance(payload, dict) else None
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                data = None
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

def _decode_jwt_claims(token):
    """Best-effort decode of JWT payload claims (e.g., userId, source) without verification."""
    parts = str(token or '').strip().split('.')
    if len(parts) != 3:
        return {}
    payload_b64 = parts[1]
    padding = '=' * (-len(payload_b64) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        parsed = json.loads(raw.decode('utf-8'))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def fetch_calculator_roles(
    token,
    role_id,
    user_id='',
    server_id=DEFAULT_SERVER_ID,
    dev_code=None,
    session=None,
    timeout=DEFAULT_TIMEOUT,
):
    """Fetch owned resonators via H5 calculator endpoints (no chain counts available)."""
    uid = str(role_id or '').strip()
    if not uid:
        raise ValueError('缺少游戏 UID (roleId)')
    srv = str(server_id or DEFAULT_SERVER_ID).strip() or DEFAULT_SERVER_ID
    claims = _decode_jwt_claims(token)
    user_str = str(user_id or '').strip() or str(claims.get('userId') or '').strip()
    if not user_str:
        raise ValueError('缺少库街区 userId，无法通过网页版角色接口读取')

    client = session or requests
    headers = _headers(token, source='h5', dev_code=dev_code)
    try:
        client.post(CALC_REFRESH_URL, headers=headers, data={'serverId': srv, 'roleId': uid}, timeout=timeout)
    except requests.RequestException as e:
        logger.debug(f'kurobbs: calculator refresh skipped ({e})')

    owned_payload = _post_json(
        client,
        CALC_OWNED_ROLE_URL,
        headers,
        {'serverId': srv, 'roleId': uid, 'userId': user_str},
        timeout,
    )
    owned_data = _check_api_payload(owned_payload, '读取已拥有角色')
    role_info_list = (owned_data.get('roleInfoList') if isinstance(owned_data, dict) else None) or []

    list_payload = _post_json(
        client,
        CALC_LIST_ROLE_URL,
        headers,
        {'serverId': srv, 'roleId': uid, 'userId': user_str},
        timeout,
    )
    list_data = _check_api_payload(list_payload, '读取角色目录')
    id_to_meta = {}
    for entry in (list_data if isinstance(list_data, list) else ()):
        if not isinstance(entry, dict):
            continue
        rid = str(entry.get('roleId') or '').strip()
        if rid:
            id_to_meta[rid] = entry

    mapped = []
    for owned in role_info_list:
        if not isinstance(owned, dict):
            continue
        rid = str(owned.get('roleId') or '').strip()
        meta = id_to_meta.get(rid)
        if not meta:
            continue
        mapped.append({
            'roleName': meta.get('roleName') or '',
            'attributeId': meta.get('attributeId'),
            'level': owned.get('level'),
            'chainUnlockNum': None,
        })
    return {'roleList': mapped, '_chains_included': False}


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
    claims = _decode_jwt_claims(token)
    user_str = str(user_id or '').strip() or str(claims.get('userId') or '').strip()
    token_source = str(claims.get('source') or '').strip().lower()
    used_source = source or token_source or 'h5'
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

    body = {'gameId': GAME_ID_WW, 'serverId': srv, 'roleId': uid}
    if token_source == 'h5':
        candidates = ['h5']
    else:
        candidates = []
        for cand in ('ios', used_source, 'android'):
            if cand and cand not in candidates:
                candidates.append(cand)

    payload = None
    for idx, cand_source in enumerate(candidates):
        bat = request_role_box_token(
            token,
            uid,
            user_id=user_str,
            server_id=srv,
            source=cand_source,
            dev_code=dev_code,
            session=client,
            timeout=timeout,
        )
        role_headers = _headers(token, source=cand_source, dev_code=dev_code, bat=bat or '')
        if bat:
            role_headers.pop('token', None)
        if idx == 0:
            try:
                client.post(REFRESH_URL, headers=role_headers, data=body, timeout=timeout)
            except requests.RequestException as e:
                logger.debug(f'kurobbs: refreshData skipped ({e})')
        payload = _post_json(client, ROLE_DATA_URL, role_headers, body, timeout)
        if isinstance(payload, dict) and payload.get('code') in (200, '200', 0, '0') and payload.get('success') is not False:
            break

    if _is_auth_or_source_error(payload) and user_str:
        try:
            return fetch_calculator_roles(
                token,
                uid,
                user_id=user_str,
                server_id=srv,
                dev_code=dev_code,
                session=client,
                timeout=timeout,
            )
        except Exception as calc_err:  # noqa: BLE001
            logger.debug(f'kurobbs: calculator fallback failed ({calc_err})')

    data = _check_api_payload(payload, '读取角色数据')
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {}
    return data if isinstance(data, dict) else {}


def _extract_chain(item):
    for key in ('chainUnlockNum', 'chainNum', 'chain', 'resonanceChain'):
        if key in item:
            val = item.get(key)
            if val is None:
                return None
            if not isinstance(val, bool):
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
    chains_included = bool(payload.get('_chains_included', True)) if isinstance(payload, dict) else True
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
        chain = _extract_chain(item) if chains_included else None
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
                if chain is None:
                    rover_forms.setdefault(target_form, None)
                else:
                    prev = rover_forms.get(target_form)
                    rover_forms[target_form] = chain if prev is None else max(prev, chain)
        else:
            if chain is None:
                roles.setdefault(matched, None)
            else:
                prev = roles.get(matched)
                roles[matched] = chain if prev is None else max(prev, chain)

    return KuroImportResult(
        roles=roles,
        rover_forms=rover_forms,
        unmatched=tuple(unmatched),
        role_id=str(role_id or ''),
        role_name=str(role_name or ''),
        chains_included=chains_included,
    )


def apply_imported_roster(existing_book, result, replace_owned=True):
    """Merge ``KuroImportResult`` into a ``RosterBook`` copy."""
    base = existing_book if isinstance(existing_book, RosterBook) else RosterBook()
    chains = dict(base.chains)
    rover_chains = dict(base.rover_chains)
    members = set() if replace_owned else set(base.members)
    rover_forms = set(ROVER_FORMS) if not base.rover_forms else set(base.rover_forms)

    for class_name, chain in result.roles.items():
        if chain is not None:
            chains[class_name] = max(0, min(MAX_CHAIN, int(chain)))
        members.add(class_name)
    for form, chain in result.rover_forms.items():
        if chain is not None:
            rover_chains[form] = max(0, min(MAX_CHAIN, int(chain)))
        rover_forms.add(form)

    return RosterBook(
        chains=chains,
        rover_chains=rover_chains,
        members=members,
        rover_forms=rover_forms,
    )


def _import_single_token(
    token,
    role_id='',
    server_id='',
    user_id='',
    dev_code=None,
    replace_owned=True,
    existing_book=None,
    session=None,
):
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


def import_kurobbs_roster(
    token='',
    role_id='',
    server_id='',
    user_id='',
    dev_code=None,
    replace_owned=True,
    existing_book=None,
    session=None,
    app_token='',
):
    """Fetch roles from KuroBBS; prefer app_token (with chains) and fall back to web token on expiry."""
    web_tok = str(token or '').strip()
    app_tok = str(app_token or '').strip()
    if app_tok:
        try:
            return _import_single_token(
                app_tok,
                role_id=role_id,
                server_id=server_id,
                user_id=user_id,
                dev_code=dev_code,
                replace_owned=replace_owned,
                existing_book=existing_book,
                session=session,
            )
        except Exception as app_err:  # noqa: BLE001
            if not web_tok or web_tok == app_tok:
                raise
            logger.warning(f'kurobbs: app token import failed, falling back to web token: {app_err}')
            new_book, res = _import_single_token(
                web_tok,
                role_id=role_id,
                server_id=server_id,
                user_id=user_id,
                dev_code=dev_code,
                replace_owned=replace_owned,
                existing_book=existing_book,
                session=session,
            )
            return new_book, KuroImportResult(
                roles=res.roles,
                rover_forms=res.rover_forms,
                unmatched=res.unmatched,
                role_id=res.role_id,
                role_name=res.role_name,
                chains_included=res.chains_included,
                fallback_used=True,
            )

    return _import_single_token(
        web_tok,
        role_id=role_id,
        server_id=server_id,
        user_id=user_id,
        dev_code=dev_code,
        replace_owned=replace_owned,
        existing_book=existing_book,
        session=session,
    )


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
        return '', '', '', '', ''
    try:
        from src.task.account.AccountProfileStore import AccountProfileStore
        entry = AccountProfileStore(config_dir()).get(key)
        tok = str(entry.get('kuro_token') or '').strip()
        app_tok = str(entry.get('kuro_app_token') or '').strip()
        uid = str(entry.get('kuro_role_id') or entry.get('feature_code') or '').strip()
        user_id = str(entry.get('kuro_user_id') or '').strip()
        dev_code = str(entry.get('dev_code') or '').strip()
        return tok, app_tok, uid, user_id, dev_code
    except Exception as e:  # noqa: BLE001
        logger.debug(f'kurobbs: read profile failed for {key}: {e}')
        return '', '', '', '', ''


def _list_profile_kuro_accounts():
    try:
        from src.task.account.AccountProfileStore import AccountProfileStore
        profiles = AccountProfileStore(config_dir()).load().get('profiles', {})
        return [
            str(k).strip()
            for k, v in profiles.items()
            if str(k or '').strip()
            and isinstance(v, dict)
            and (str(v.get('kuro_token') or '').strip() or str(v.get('kuro_app_token') or '').strip())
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
        cfg['app_token'] = str(stored.get('app_token') or '').strip()
        cfg['role_id'] = str(stored.get('role_id') or '').strip()
        cfg['auto_checkin'] = bool(stored.get('auto_checkin', True))

    if path is None and str(account or '').strip():
        prof_token, prof_app_token, prof_uid, prof_user_id, prof_dev_code = _read_profile_kuro(account)
        if prof_token:
            cfg['token'] = prof_token
        if prof_app_token:
            cfg['app_token'] = prof_app_token
        if not cfg['role_id'] and prof_uid:
            cfg['role_id'] = prof_uid
        if prof_user_id:
            cfg['user_id'] = prof_user_id
        if prof_dev_code:
            cfg['dev_code'] = prof_dev_code
    return cfg


def save_kurobbs_config(data, account=None, path=None):
    target = Path(path) if path else kurobbs_config_path(account)
    raw = data or {}
    existing = {}
    if target.is_file():
        try:
            existing = json.loads(target.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            existing = {}
    app_tok_val = str(raw['app_token'] if 'app_token' in raw else existing.get('app_token') or '').strip()
    payload = {
        'token': str(raw.get('token') or '').strip(),
        'app_token': app_tok_val,
        'role_id': str(raw.get('role_id') or '').strip(),
        'auto_checkin': bool(raw.get('auto_checkin', True)),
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
            if 'app_token' in raw:
                kwargs['kuro_app_token'] = payload['app_token']
            if payload['role_id']:
                kwargs['kuro_role_id'] = payload['role_id']
            user_id = str(raw.get('user_id') or '').strip()
            dev_code = str(raw.get('dev_code') or '').strip()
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


def _mask_log_account(account):
    raw = str(account or '').strip()
    if not raw:
        return ''
    try:
        from src.daily_report import mask_account
        return mask_account(raw) or raw
    except Exception:
        if len(raw) <= 4:
            return raw[0] + '*' * (len(raw) - 1)
        return raw[:3] + '*' * max(2, len(raw) - 5) + raw[-2:]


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
    candidates = []
    for raw_tok in (cfg.get('token', ''), cfg.get('app_token', '')):
        tok = str(raw_tok or '').strip()
        if tok and tok not in candidates:
            candidates.append(tok)
    if not candidates:
        return None
    if not force and not cfg.get('auto_checkin', True):
        return None

    today, _ = beijing_today(now)
    state_key = str(account or '').strip() or '__default__'
    label = _mask_log_account(account) or '默认'
    state = load_checkin_state(path=state_path)
    if not force and isinstance(state.get(state_key), dict) and state[state_key].get('last_date') == today:
        logger.debug(f'库街区每日签到跳过 ({label}): 今日已完成')
        return None

    result = None
    for tok in candidates:
        result = checkin_kurobbs(
            tok,
            role_id=cfg.get('role_id', ''),
            user_id=cfg.get('user_id', ''),
            dev_code=cfg.get('dev_code', ''),
            session=session,
            now=now,
        )
        if result.game_ok or result.community_ok:
            break
    if result is not None and (result.game_ok or result.community_ok):
        state[state_key] = {'last_date': today, 'summary': result.summary}
        save_checkin_state(state, path=state_path)
        logger.info(f'库街区每日签到 ({label}): {result.summary}')
    elif result is not None:
        logger.warning(f'库街区每日签到失败 ({label}): {result.summary}')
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
        active_tok = (cfg.get('token', '') or cfg.get('app_token', '')).strip()
        if not active_tok:
            continue
        token_hash = hashlib.sha256(active_tok.encode('utf-8')).hexdigest()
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


def _find_kuro_browser_executable():
    try:
        from Mon.device.browser_cdp import find_executable
    except Exception:
        find_executable = None
    if find_executable is not None:
        for channel in ('msedge', 'chrome', 'chromium'):
            exe = find_executable(channel)
            if exe:
                return exe
    return None


def _read_devtools_port(user_data_dir, proc, deadline):
    port_file = Path(user_data_dir) / 'DevToolsActivePort'
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return None
        if port_file.is_file():
            try:
                lines = port_file.read_text(encoding='utf-8', errors='ignore').splitlines()
                if lines and lines[0].strip().isdigit():
                    return int(lines[0].strip())
            except OSError:
                pass
        time.sleep(0.1)
    return None


def _first_page_ws_url(port, deadline):
    import urllib.request
    url = f'http://127.0.0.1:{port}/json/list'
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                targets = json.loads(resp.read().decode('utf-8'))
            for target in targets:
                if isinstance(target, dict) and target.get('type') == 'page' and target.get('webSocketDebuggerUrl'):
                    return target['webSocketDebuggerUrl']
        except Exception:
            pass
        time.sleep(0.15)
    return None


def capture_kurobbs_web_token(
    timeout_seconds=180,
    cancel_event=None,
    url=KURO_WEB_URL,
    cdp_session_factory=None,
):
    """Open www.kurobbs.com in a visible Edge/Chrome window over CDP and capture token/devCode."""
    import shutil
    import subprocess
    import tempfile

    captured = {'token': '', 'dev_code': ''}

    def _inspect_headers(req_url, hdrs):
        if 'api.kurobbs.com' not in str(req_url or ''):
            return
        lowered = {str(k).lower(): str(v).strip() for k, v in (hdrs or {}).items() if v is not None}
        tok = lowered.get('token', '')
        if tok and len(tok) >= 16:
            captured['token'] = tok
            dev = lowered.get('devcode', '')
            if dev:
                captured['dev_code'] = dev

    deadline = time.monotonic() + max(5.0, float(timeout_seconds or 180))

    if cdp_session_factory is not None:
        with cdp_session_factory(url) as session:
            session.send('Network.enable')
            while not captured['token']:
                if cancel_event is not None and cancel_event.is_set():
                    raise ValueError('已取消网页登录获取')
                if time.monotonic() >= deadline:
                    raise ValueError('等待网页登录超时，请重试或改用短信验证码获取')
                msg = session.recv(timeout=0.3)
                if isinstance(msg, dict):
                    method = msg.get('method')
                    params = msg.get('params') or {}
                    if method == 'Network.requestWillBeSent':
                        req = params.get('request') or {}
                        _inspect_headers(req.get('url'), req.get('headers'))
                    elif isinstance(msg.get('result'), dict) and 'cookies' in msg['result']:
                        for cookie in msg['result'].get('cookies') or []:
                            if str(cookie.get('name') or '').lower() == 'token':
                                val = str(cookie.get('value') or '').strip()
                                if len(val) >= 16:
                                    captured['token'] = val
                                    break
    else:
        try:
            from websockets.sync.client import connect as ws_connect
        except ImportError as exc:
            raise ValueError('当前环境缺少 websockets 依赖，请改用「短信验证码获取」或手动粘贴 Token') from exc

        exe = _find_kuro_browser_executable()
        if not exe:
            raise ValueError('未检测到可用的 Edge/Chrome 浏览器，请改用「短信验证码获取」或手动粘贴 Token')

        user_data_dir = tempfile.mkdtemp(prefix='kurobbs-cdp-')
        proc = None
        try:
            args = [
                exe,
                '--remote-debugging-port=0',
                f'--user-data-dir={user_data_dir}',
                '--no-first-run',
                '--no-default-browser-check',
                '--edge-skip-compat-layer-relaunch',
                url,
            ]
            proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            port = _read_devtools_port(user_data_dir, proc, min(deadline, time.monotonic() + 15.0))
            if port is None:
                if proc.poll() is not None:
                    raise ValueError('已取消网页登录获取')
                raise ValueError('浏览器调试端口启动超时，请重试或改用短信验证码获取')
            page_ws_url = _first_page_ws_url(port, min(deadline, time.monotonic() + 10.0))
            if not page_ws_url:
                raise ValueError('无法连接到库街区登录页面，请重试或改用短信验证码获取')

            with ws_connect(page_ws_url) as ws:
                next_id = 1
                ws.send(json.dumps({'id': next_id, 'method': 'Network.enable'}))
                next_id += 1
                last_cookie_poll = 0.0
                cookie_req_id = None
                while not captured['token']:
                    if cancel_event is not None and cancel_event.is_set():
                        raise ValueError('已取消网页登录获取')
                    if proc.poll() is not None:
                        raise ValueError('已取消网页登录获取')
                    if time.monotonic() >= deadline:
                        raise ValueError('等待网页登录超时，请重试或改用短信验证码获取')
                    now_mono = time.monotonic()
                    if now_mono - last_cookie_poll >= 1.0:
                        last_cookie_poll = now_mono
                        cookie_req_id = next_id
                        ws.send(json.dumps({'id': cookie_req_id, 'method': 'Network.getAllCookies'}))
                        next_id += 1
                    try:
                        raw = ws.recv(timeout=0.3)
                    except TimeoutError:
                        continue
                    except Exception:
                        if proc.poll() is not None:
                            raise ValueError('已取消网页登录获取')
                        break
                    try:
                        msg = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get('method') == 'Network.requestWillBeSent':
                        req = (msg.get('params') or {}).get('request') or {}
                        _inspect_headers(req.get('url'), req.get('headers'))
                    elif cookie_req_id is not None and msg.get('id') == cookie_req_id:
                        cookies = (msg.get('result') or {}).get('cookies') or []
                        for cookie in cookies:
                            if str(cookie.get('name') or '').lower() == 'token':
                                val = str(cookie.get('value') or '').strip()
                                if len(val) >= 16:
                                    captured['token'] = val
                                    break
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            shutil.rmtree(user_data_dir, ignore_errors=True)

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
