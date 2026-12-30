"""Export and import user data (task configs, optional cloud login state).

A downloaded green package never contains personal data on purpose. Moving to a
new package otherwise means copying user data over by hand. This module makes
that a single zip export/import, with a safety backup before overwriting.

Scope (local app data only):

    configs/**               task settings, MultiAccountConfig.json, key calibration
    cache/playwright/**      CDP browser profile (login cookies) -- OPT-IN ONLY

Privacy: login state is NOT exported by default. Callers must explicitly pass
``include_login=True`` (after informing the user) to include it. Nothing is
uploaded: this module only reads/writes local files.

Security: only the allowlisted directories may be exported or written on import.
Absolute paths, ``..`` traversal and any path outside the allowlist are rejected.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

CONFIG_DIRS = ('configs',)
LOGIN_DIRS = ('cache/playwright', 'data/cloud_profiles', 'cloud_profiles')
TRANSIENT_LOGIN_DIR_NAMES = frozenset({
    'Cache', 'Code Cache', 'GPUCache', 'GrShaderCache', 'DawnCache',
    'DawnGraphiteCache', 'DawnWebGPUCache', 'ShaderCache', 'Crashpad',
})
MANIFEST_NAME = 'userdata-manifest.json'


def _is_transient_login_path(rel_under_dir: Path) -> bool:
    return any(part in TRANSIENT_LOGIN_DIR_NAMES for part in rel_under_dir.parts[:-1])


def _resolve_dir_target(working: Path, rel: str, dir_map: dict[str, Path] | None = None) -> Path:
    if dir_map and rel in dir_map:
        return Path(dir_map[rel])
    return working / rel


def _resolve_member_target(working: Path, rel: Path, dir_map: dict[str, Path] | None = None) -> tuple[Path, Path]:
    """Return ``(root_dir, full_target_path)`` for a validated archive member."""
    if dir_map:
        posix = rel.as_posix()
        for key in sorted(dir_map.keys(), key=len, reverse=True):
            prefix = key.rstrip('/') + '/'
            if posix.startswith(prefix):
                root = Path(dir_map[key])
                sub = Path(posix[len(prefix):])
                return root, root / sub
    return working, working / rel


def _safe_replace(src: Path, dst: Path) -> None:
    """Atomically replace ``dst`` with ``src``; fall back across drives (WinError 17 / EXDEV)."""
    try:
        os.replace(src, dst)
    except OSError as exc:
        winerr = getattr(exc, 'winerror', None)
        if exc.errno == 18 or winerr == 17:
            dst.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=dst.parent, suffix='.xdev-tmp')
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                shutil.copy2(src, tmp_path)
                os.replace(tmp_path, dst)
                src.unlink(missing_ok=True)
            except BaseException:
                tmp_path.unlink(missing_ok=True)
                raise
        else:
            raise


@contextmanager
def _staged_write(target: Path, suffix: str):
    """Replace only after the exclusive sibling has been flushed and closed."""
    dst = tempfile.NamedTemporaryFile(dir=target.parent, suffix=suffix, delete=False)
    try:
        with dst:
            yield dst
        _safe_replace(Path(dst.name), target)
    except BaseException:
        Path(dst.name).unlink(missing_ok=True)
        raise


def _check_local_path(working: Path, rel: Path):
    # Neither a junction nor a symlink under configs may redirect into the
    # browser profile (or outside the application) without consent.
    path = working
    for part in rel.parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'linked user data path: {rel}')


def _allowed(rel: str, dirs, *, allow_exact: bool = False) -> bool:
    """True only for paths inside one of the allowlisted directories."""
    path = Path(rel)
    if path.anchor or any(part.endswith((' ', '.')) or ':' in part for part in path.parts):
        return False
    parts = path.parts
    for d in dirs:
        base = Path(d).parts
        min_len = len(base) if allow_exact else len(base) + 1
        if len(parts) >= min_len and parts[:len(base)] == base:
            return True
    return False


def _validate_dirs(dirs, login_allowed):
    if not isinstance(dirs, list) or not dirs:
        raise ValueError('export manifest has no directory list')
    allowed = CONFIG_DIRS + (LOGIN_DIRS if login_allowed else ())
    for rel in dirs:
        if not isinstance(rel, str) or not _allowed(rel, allowed, allow_exact=True):
            raise ValueError(f'export manifest contains a disallowed path: {rel!r}')


def _is_login_dir(rel: str) -> bool:
    parts = Path(rel).parts
    for login in LOGIN_DIRS:
        base = Path(login).parts
        if len(parts) >= len(base) and parts[:len(base)] == base:
            return True
    return False


def export_config(working: Path, archive_path: Path, *, include_login=False,
                  progress=None, dir_map: dict[str, Path] | None = None) -> dict:
    """Export user data under ``working`` (or mapped ``dir_map``) into a zip. Returns stats."""
    working = Path(working)
    archive_path = Path(archive_path)
    if not dir_map and not working.is_dir():
        raise ValueError(f'working directory does not exist: {working}')
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    candidate_dirs = list(CONFIG_DIRS) + (list(LOGIN_DIRS) if include_login else [])
    dirs = [rel for rel in candidate_dirs if _resolve_dir_target(working, rel, dir_map).is_dir()]
    files = 0
    total = 0
    skipped = []
    for rel in dirs:
        target_dir = _resolve_dir_target(working, rel, dir_map)
        if dir_map and rel in dir_map:
            if target_dir.is_symlink() or target_dir.is_junction():
                raise ValueError(f'linked user data path: {rel}')
        else:
            _check_local_path(working, Path(rel))
        if archive_path.resolve().is_relative_to(target_dir.resolve()):
            raise ValueError('choose an export destination outside the data directories')
    with _staged_write(archive_path, '.zip.tmp') as dst:
        with zipfile.ZipFile(dst, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            for rel in dirs:
                target_dir = _resolve_dir_target(working, rel, dir_map)
                is_login = _is_login_dir(rel)
                for path in sorted(target_dir.rglob('*')):
                    if not path.is_file() or path.is_symlink():
                        continue
                    sub_rel = path.relative_to(target_dir)
                    if is_login and _is_transient_login_path(sub_rel):
                        continue
                    _check_local_path(target_dir, sub_rel)
                    arc_name = (Path(rel) / sub_rel).as_posix()
                    try:
                        size = path.stat().st_size
                        zf.write(path, arc_name)
                        files += 1
                        total += size
                    except OSError as exc:
                        skipped.append(f'{arc_name} (export: {exc.strerror or exc})')
            zf.writestr(MANIFEST_NAME, json.dumps({
                'version': 2,
                'created_at': datetime.datetime.now().isoformat(timespec='seconds'),
                'dirs': dirs, 'files': files, 'bytes': total,
                'includes_login': bool(include_login),
            }, ensure_ascii=False, indent=2))
    if progress:
        progress(f'exported {files} files')
    return {'files': files, 'bytes': total, 'dirs': dirs,
            'includes_login': bool(include_login), 'archive': str(archive_path),
            'skipped': skipped}


def inspect_archive(archive_path: Path) -> dict:
    """Read the manifest for a pre-import preview. No extraction, no changes."""
    archive_path = Path(archive_path)
    if not archive_path.is_file():
        raise ValueError(f'export file does not exist: {archive_path}')
    with zipfile.ZipFile(archive_path, 'r') as zf:
        try:
            data = json.loads(zf.read(MANIFEST_NAME).decode('utf-8'))
        except (KeyError, ValueError):
            raise ValueError('not a valid config export (missing manifest)')
    if not isinstance(data, dict):
        raise ValueError('export manifest is damaged')
    # Validate against the full allowlist here; import_config re-checks with the
    # manifest's includes_login flag so an old archive cannot smuggle login data.
    _validate_dirs(data.get('dirs'), True)
    return data


def import_config(working: Path, archive_path: Path, *, include_login: bool = False,
                  progress=None, dir_map: dict[str, Path] | None = None,
                  backup_parent: Path | None = None) -> dict:
    """Restore user data from a zip, backing up current data first.

    :param include_login: Caller independently confirms that login state may be
        imported. The archive's own ``includes_login`` marker alone is not
        enough; an archive carrying login data is refused unless this is True.
    """
    working = Path(working)
    archive_path = Path(archive_path)
    if not dir_map and not working.is_dir():
        raise ValueError(f'working directory does not exist: {working}')
    info = inspect_archive(archive_path)
    dirs = info['dirs']
    archive_has_login = bool(info.get('includes_login'))
    if archive_has_login and not include_login:
        raise ValueError('export archive contains login state; '
                         'enable login import to continue')
    # Login dirs are restored only when the caller confirmed login import.
    effective_dirs = [d for d in dirs if include_login or not _is_login_dir(d)]
    _validate_dirs(effective_dirs, include_login)

    for rel in effective_dirs:
        target_dir = _resolve_dir_target(working, rel, dir_map)
        if dir_map and rel in dir_map:
            if target_dir.is_symlink() or target_dir.is_junction():
                raise ValueError(f'linked user data path: {rel}')
        else:
            _check_local_path(working, Path(rel))

    # Phase 1: validate every archive member against the allowlist before any
    # existing file is touched. A bad member later in the archive must not
    # leave earlier configs partially overwritten.
    with zipfile.ZipFile(archive_path, 'r') as zf:
        members = []
        for member in zf.infolist():
            if member.is_dir() or member.filename == MANIFEST_NAME:
                continue
            rel = Path(member.filename)
            if not _allowed(rel.as_posix(), effective_dirs, allow_exact=False):
                raise ValueError(f'archive member outside allowlist: {member.filename!r}')
            root, target = _resolve_member_target(working, rel, dir_map)
            _check_local_path(root, target.relative_to(root))
            members.append(member)
        if zf.testzip() is not None:
            raise zipfile.BadZipFile('damaged export member')

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    base_backup_dir = Path(backup_parent) if backup_parent else working.parent
    try:
        base_backup_dir.mkdir(parents=True, exist_ok=True)
        backup_root = Path(tempfile.mkdtemp(dir=base_backup_dir, prefix=f'_userdata_backup_{stamp}_'))
    except PermissionError:
        backup_root = Path(tempfile.mkdtemp(prefix=f'_userdata_backup_{stamp}_'))

    # Phase 2: back up existing files one by one. A running browser locks
    # Cookies/Sessions/BrowserMetrics (WinError 32); those files are skipped
    # and recorded. Only originals successfully backed up may be overwritten
    # in phase 3.
    skipped = []
    backed_up = set()  # resolved original paths we could back up
    try:
        for rel in effective_dirs:
            target = _resolve_dir_target(working, rel, dir_map)
            if not target.exists():
                continue
            is_login = _is_login_dir(rel)
            keeper = backup_root / rel
            keeper.parent.mkdir(parents=True, exist_ok=True)
            if target.is_dir():
                for path in target.rglob('*'):
                    if not path.is_file():
                        continue
                    sub_rel = path.relative_to(target)
                    if is_login and _is_transient_login_path(sub_rel):
                        continue
                    _check_local_path(target, sub_rel)
                    dst = keeper / sub_rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.copy2(path, dst)
                        backed_up.add(path.resolve())
                    except OSError as exc:
                        skipped.append(f'{(Path(rel) / sub_rel).as_posix()} '
                                       f'(backup: {exc.strerror or exc})')
            else:
                try:
                    shutil.copy2(target, keeper)
                    backed_up.add(target.resolve())
                except OSError as exc:
                    skipped.append(f'{rel} (backup: {exc.strerror or exc})')
            if progress:
                progress(f'backed up {rel}')
    except BaseException:
        shutil.rmtree(backup_root, ignore_errors=True)
        raise

    # Phase 3: restore. Existing files without a successful backup are left
    # untouched: no backup means no overwrite. Each file is written to a
    # same-directory temporary file first and moved into place with os.replace
    # only after the write completes, so a mid-write I/O error cannot truncate
    # the original config.
    files = 0
    with zipfile.ZipFile(archive_path, 'r') as zf:
        for member in members:
            rel = Path(member.filename)
            _root, target = _resolve_member_target(working, rel, dir_map)
            if target.exists() and target.resolve() not in backed_up:
                skipped.append(f'{member.filename} (no backup, left unchanged)')
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, _staged_write(target, '.appruntime-tmp') as dst:
                    shutil.copyfileobj(src, dst)
                files += 1
            except OSError as exc:
                skipped.append(f'{member.filename} (restore: {exc.strerror or exc})')
    if progress:
        progress(f'imported {files} files')
    return {'files': files, 'backup': str(backup_root), 'dirs': effective_dirs,
            'skipped': skipped}


def default_export_path(working: Path) -> Path:
    """Default export filename on the desktop, with a timestamp."""
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    desktop = Path.home() / 'Desktop'
    if not desktop.is_dir():
        desktop = Path.home()
    return desktop / f'appruntime-config-{stamp}.zip'
