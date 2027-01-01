"""别人分享的路线: 从工坊仓库读索引、下载, 还有投稿页的地址。只联网和解析, 不碰界面, 联网的放后台线程用。

和队伍工坊是同一个仓库、同一套下载入口(src/char/Workshop.py)。仓库里 routes/ 一条一个文件, 和导出的格式一样, 多了一句说明;
routes.json 是索引。投稿是在网页上交的, 仓库主人审核通过了才收(那边的 scripts/routes.py); 下回来的照导入文件的规矩再查一遍。
"""
import json
import re
from urllib.parse import urlencode

from src.char.Workshop import WORKSHOP_REPO, fetch_workshop_file

from . import maps
from .trails import MOST_AUTHOR, MOST_BYTES, MOST_POINTS, SETS, clean_version, name, one_line, parse

INDEX, MOST_INDEX_BYTES = 'routes.json', 4 << 20
MOST_NOTE = 60
FILE_NAME = re.compile(r'[A-Za-z0-9_-]{1,60}\.json')


def fetch_routes():
    """工坊里现在有的, 见 parse_index。连不上、内容不对抛 ValueError(说给玩家听的)。"""
    content = fetch_workshop_file(INDEX, MOST_INDEX_BYTES)
    if content is None:  # 仓库里还没有索引
        return []
    try:
        return parse_index(json.loads(content.decode('utf-8')))
    except (ValueError, RecursionError) as error:
        raise ValueError('工坊的路线列表坏了, 过一会儿再试') from error


def parse_index(data):
    """[{file, set 哪一套, count 几个点, maps 见 trails.spread, author, version 可以是空的, note, time 什么时候收的}], 新的在前。

    这一版还没有的套装和地图、写得不对的都跳过; 整个不对抛 ValueError。
    """
    if not isinstance(data, dict) or not isinstance(data.get('routes'), list):
        raise ValueError('不是路线列表')
    rows = [row for row in map(_row, data['routes']) if row]
    return sorted(rows, key=lambda row: -row['time'])


def _row(row):
    try:
        found = {'file': row['file'], 'set': _SET_IDS[row['set']], 'count': row['count'],
                 'maps': [[map_id, count] for map_id, count in row['maps']],
                 'author': one_line(row.get('author'), MOST_AUTHOR), 'version': clean_version(row.get('version')),
                 'note': one_line(row.get('note'), MOST_NOTE), 'time': row['time']}
        numbers = [found['time'], found['count'], *(value for pair in found['maps'] for value in pair)]
        right = (FILE_NAME.fullmatch(found['file']) and all(type(value) is int for value in numbers)
                 and 0 < found['count'] <= MOST_POINTS and all(map_id in maps.NAMES for map_id, _ in found['maps']))
    except (KeyError, TypeError, ValueError):
        right = False
    return found if right else None


_SET_IDS = {title: set_id for set_id, title in SETS.items()}


def download(row):
    """row: parse_index 的一条。返回和 trails.read_file 一样的, 直接能导入。下不来、内容不对抛 ValueError(说给玩家听的)。"""
    content = fetch_workshop_file(f"routes/{row['file']}", MOST_BYTES)
    if content is None:
        raise ValueError('这条路线刚被删掉了, 重新打开工坊再看')
    data = parse(content)
    if data['set'] != row['set']:  # 作者刚换过, 列表还是旧的
        raise ValueError('这条路线刚改过, 重新打开工坊再下')
    return data


def upload_page(set_id):
    """投稿页的地址: 打开后把导出的文件拖进去就能交, 要登录 GitHub。"""
    return f'https://github.com/{WORKSHOP_REPO}/issues/new?' + urlencode(
        {'template': 'route.yml', 'title': f'刷声骸路线: {name(set_id)}'})
