"""Pet skin (形象) discovery, install and switching.

A skin is a folder under ``pets/<name>/`` containing a transparent
``pet.png`` base image and/or ``gif/<state>.gif`` animations (idle, wave,
happy, sleep, think).  Skins can be installed from a zip role pack whose
entries contain a single top-level pack folder (``<pack>/pet.png``,
``<pack>/gif/idle.gif`` ...) or whose files sit directly at the zip root.

Install rules (fail closed, mirrors file_ops safety habits):
- archive size and member size caps;
- only png/jpg/gif/md/txt/json members are accepted;
- members that resolve outside the destination are rejected (zip-slip);
- an existing skin with the same name is never overwritten; the installer
  picks ``<name>-2``, ``<name>-3`` ... instead.
"""
import os
import zipfile

from . import config as cfg

# 状态 GIF：缺哪个状态都能跑（resolved_animation 回落 idle），但 idle 必须有。
REQUIRED_GIF = "idle"
KNOWN_GIFS = ("idle", "wave", "happy", "sleep", "think")

MAX_ZIP_BYTES = 64 * 1024 * 1024      # 角色包压缩包上限 64 MB
MAX_MEMBER_BYTES = 32 * 1024 * 1024   # 单个成员解压后上限 32 MB
ALLOWED_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".md", ".txt", ".json")

# 每个形象给设置面板用的展示名（找不到就显示目录名）。
DISPLAY_NAMES = {
    "xuegao": "雪糕（默认）",
    "shuaige": "帅哥",
    "boss": "Boss",
    "trump-video": "特朗普",
}


def pets_root():
    """Read-only resource root for built-in skins (works frozen too)."""
    return cfg.resource("pets")


def user_pets_root():
    """Writable, persistent root for user-installed role packs.

    ``cfg.APP_DATA_DIR`` sits next to key.dat / memory.db in LOCALAPPDATA.
    build.ps1 archives and recreates the dist tree on every repackage, so a
    pack written under the exe root (or the frozen ``_MEIPASS`` temp folder)
    is lost every time.  This root is touched by neither build nor PyInstaller.
    """
    return os.path.join(cfg.APP_DATA_DIR, "pets")


def _root_list():
    """Lookup order: user-installed packs first, then read-only built-ins."""
    return [user_pets_root(), pets_root()]


def _find_pet_dir(name):
    """First existing folder for ``name`` across both roots, or None."""
    for root in _root_list():
        candidate = os.path.join(root, name)
        if os.path.isdir(candidate):
            return candidate
    return None


def resolve_pet_asset(name, *parts):
    """Resolve a skin asset across both roots, user-installed first.

    Returns the first existing candidate.  When none exists, the built-in
    path is returned so callers keep their previous "missing asset" fallback
    behaviour (and tests that patch cfg.resource stay valid).
    """
    for root in _root_list():
        candidate = os.path.join(root, name, *parts)
        if os.path.exists(candidate):
            return candidate
    return os.path.join(pets_root(), name, *parts)


def _looks_like_skin(folder):
    """A folder qualifies when pet.svg / pet.png exists or a gif dir exists.

    The built-in default ``xuegao`` ships ``pet.svg`` only (see PetArtwork's
    resolution order) — without this check it silently disappears from the
    skin combo and the user can never switch back to the default.
    """
    if not os.path.isdir(folder):
        return False
    for base in ("pet.png", "pet.svg"):
        if os.path.isfile(os.path.join(folder, base)):
            return True
    gif_dir = os.path.join(folder, "gif")
    if not os.path.isdir(gif_dir):
        return False
    return os.path.isfile(os.path.join(gif_dir, REQUIRED_GIF + ".gif"))


def list_skins():
    """Return skin names from both roots (user installed + built-in).

    User names come first and duplicates are collapsed, so an imported pack
    never appears twice.  Source-tree layout keeps ``pets/models`` (sherpa-onnx
    data) in the same folder; anything without pet.png/gif/idle.gif is not a
    skin and is skipped.
    """
    names = []
    seen = set()
    for root in _root_list():
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for entry in entries:
            if entry in seen:
                continue
            if _looks_like_skin(os.path.join(root, entry)):
                seen.add(entry)
                names.append(entry)
    return names


def display_name(name):
    return DISPLAY_NAMES.get(name, name)


def available(name):
    """True when ``name`` is a skin the pet can actually switch to.

    ``PetWindow.apply_skin`` asks the skins module (not ``pet_sprite``) — the
    latter's ``available()`` needs Qt and a live artwork cache.  A name listed
    by ``list_skins()`` has pet.png or gif/idle.gif, which is exactly what a
    switch needs.  Mirroring that predicate keeps the two layers consistent.
    """
    return bool(name) and name in list_skins()


def _user_skin_dir(name):
    """Resolve ``name`` strictly inside the writable user root, or None.

    A crafted name with separators / traversal must never reach a built-in
    pack, a sibling folder or the root itself: ``commonpath`` is the hard
    boundary after the cheap textual checks.
    """
    if not isinstance(name, str) or not name:
        return None
    if name in (".", "..") or "/" in name or "\\" in name or os.path.isabs(name):
        return None
    base = os.path.abspath(user_pets_root())
    target = os.path.abspath(os.path.join(base, name))
    try:
        if os.path.commonpath([base, target]) != base:
            return None
    except ValueError:
        return None
    return target


def uninstall_skin(name):
    """Move a user-installed role pack to the recycle bin; returns its name.

    Fail closed, never silently delete:
    - built-in packs live in the read-only resource root — always refused;
    - the pack currently selected in config is refused (switch away first);
    - names with separators / traversal are refused;
    - deletion goes through send2trash so a mistake is recoverable, and a
      broken trash component aborts instead of falling back to a hard delete.
    """
    target = _user_skin_dir(name)
    if target is None:
        raise ValueError("非法形象名")
    if not os.path.isdir(target):
        if _find_pet_dir(name):
            raise ValueError("内置形象不能删除")
        raise ValueError("找不到这个角色包")
    if not _looks_like_skin(target):
        raise ValueError("这个目录不是可删除的角色包")

    pet_cfg = dict(cfg.load().get("pet", {}))
    if pet_cfg.get("current") == name:
        raise ValueError("不能删除当前正在使用的形象，请先切换到别的形象")

    import send2trash  # 延迟导入：打包已显式收录；失败即抛，绝不退回 os.remove

    send2trash.send2trash(target)
    return name


def skin_info(name):
    """Best-effort description: which states exist, base image size."""
    folder = _find_pet_dir(name)
    if not folder or not _looks_like_skin(folder):
        return None
    states = []
    gif_dir = os.path.join(folder, "gif")
    if os.path.isdir(gif_dir):
        for state in KNOWN_GIFS:
            if os.path.isfile(os.path.join(gif_dir, state + ".gif")):
                states.append(state)
    has_base = os.path.isfile(os.path.join(folder, "pet.png"))
    return {"name": name, "states": states, "base": has_base}


def validate_skin_folder(folder):
    """Validate an unpacked skin folder; return error string or None.

    ``gif/idle.gif`` is mandatory: without it every state falls back to a
    static image and the pet never animates.  pet.png alone is not enough
    (the renderer would show a frozen picture); it only serves as a static
    fallback on top of the GIF set.
    """
    if not os.path.isdir(folder):
        return "素材目录不存在"
    idle = os.path.join(folder, "gif", "idle.gif")
    if not os.path.isfile(idle):
        return "缺少动图素材：需要 gif/idle.gif（桌宠待机动画）"
    return None


def _unique_name(base):
    """Never overwrite across either root: boss -> boss-2, boss-3 ...

    A built-in name (boss/shuaige/...) counts as taken even though the new
    pack will land in the user root, so an import can never shadow a built-in.
    """
    def exists_anywhere(name):
        return any(os.path.exists(os.path.join(root, name)) for root in _root_list())

    if not exists_anywhere(base):
        return base
    i = 2
    while exists_anywhere("%s-%d" % (base, i)):
        i += 1
    return "%s-%d" % (base, i)


def _strip_pack_root(names):
    """Return (skin_name, adjusted_names) unwrapping nested pack folders.

    A pack shaped ``pet-pack/pack/boss/gif/idle.gif`` collapses to
    ``gif/idle.gif`` with skin name ``boss``: strip while every member lives
    under one single top folder and no file sits at the current level.  The
    last stripped folder name becomes the skin name.  Files already at the
    root mean a flat pack (skin name comes from the zip filename).
    """
    members = []
    for name in names:
        norm = name.replace("\\", "/")
        if norm.endswith("/"):
            continue
        if "__MACOSX" in norm.split("/"):
            continue
        members.append(norm)

    skin_name = None
    while True:
        has_direct_file = False
        tops = set()
        for m in members:
            if "/" in m:
                tops.add(m.split("/", 1)[0])
            else:
                has_direct_file = True
        if has_direct_file or len(tops) != 1:
            break
        top = tops.pop()
        members = [m[len(top) + 1:] for m in members if m != top]
        skin_name = top
    return skin_name, members


def install_skin_zip(zip_path):
    """Install a role-pack zip into pets/<name>/; returns the skin name.

    The skin name comes from the pack's inner folder name; a flat zip uses
    the archive filename.  Raises ValueError with a readable message on any
    validation failure, before touching disk as much as possible.
    """
    if not os.path.isfile(zip_path):
        raise ValueError("找不到角色包文件")
    if os.path.getsize(zip_path) > MAX_ZIP_BYTES:
        raise ValueError("角色包超过 64 MB 上限")

    try:
        archive = zipfile.ZipFile(zip_path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError("不是有效的 zip 文件：%s" % exc) from exc

    with archive:
        infos = [i for i in archive.infolist() if not i.is_dir()]
        if not infos:
            raise ValueError("角色包是空的")
        raw_names = [i.filename for i in infos]
        for name in raw_names:
            norm = name.replace("\\", "/")
            if norm.startswith("/") or ".." in norm.split("/"):
                raise ValueError("角色包含有非法路径：%s" % name)
            if os.path.splitext(norm)[1].lower() not in ALLOWED_SUFFIXES:
                raise ValueError("角色包含有不支持的文件类型：%s" % name)
            if norm.split("/")[-1].startswith("."):
                raise ValueError("角色包含有隐藏文件：%s" % name)
            info = next(i for i in infos if i.filename == name)
            if info.file_size > MAX_MEMBER_BYTES:
                raise ValueError("角色包内单文件超过 32 MB 上限：%s" % name)

        skin_name, members = _strip_pack_root(raw_names)
        kept = [
            (name, member)
            for name, member in zip(raw_names, members)
            if member
        ]
        if not kept:
            raise ValueError("角色包内没有可用素材")

        # Skin name: the innermost pack folder, or the zip filename for
        # flat packs.
        if skin_name:
            base = skin_name
        else:
            base = os.path.splitext(os.path.basename(zip_path))[0]
        base = "".join(c for c in base if c not in '\\/:*?"<>|').strip() or "skin"

        dest_name = _unique_name(base)
        # Installs always land in the writable, persistent user root so they
        # survive repackaging; never into the read-only built-in resource root.
        dest = os.path.join(user_pets_root(), dest_name)
        os.makedirs(dest, exist_ok=True)
        try:
            for raw, member in kept:
                norm = member.replace("\\", "/")
                target = os.path.abspath(os.path.join(dest, *norm.split("/")))
                if os.path.commonpath([dest, target]) != os.path.abspath(dest):
                    raise ValueError("角色包路径越界：%s" % raw)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with archive.open(raw) as src, open(target, "wb") as out:
                    remaining = MAX_MEMBER_BYTES
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ValueError("角色包内单文件超过 32 MB 上限：%s" % raw)
                        out.write(chunk)
            err = validate_skin_folder(dest)
            if err:
                raise ValueError(err)
        except Exception:
            # fail closed: remove the half-written skin on any failure
            import shutil

            shutil.rmtree(dest, ignore_errors=True)
            raise
    return dest_name


def switch_skin(name):
    """Persist ``pet.current``; returns True when config was updated."""
    if name not in list_skins():
        return False
    pet_cfg = dict(cfg.load().get("pet", {}))
    if pet_cfg.get("current") == name:
        return True
    pet_cfg["current"] = name
    data = cfg.load()
    data["pet"] = pet_cfg
    cfg.save(data)
    return True
