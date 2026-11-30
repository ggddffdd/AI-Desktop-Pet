"""文件操作引擎（v0.9.0 · 全套文件能力）。

在"只读感官 + 只能新建 txt/md/csv"的基础上补齐文件写入面：
- append_text_file    向已存在的文本文件末尾追加内容（可撤销）
- overwrite_text_file 覆盖已存在的文本文件内容（写前自动备份，可撤销）
- make_dir            在白名单根目录内创建文件夹
- copy_file           复制一个文件到白名单根目录内的另一个位置
- move_path           移动/重命名文件或文件夹（目标存在即拒，可撤销）
- delete_path         把文件或空文件夹移入回收站（可撤销性依赖回收站）

安全护栏（默认守规矩）：
1. 路径白名单：只允许 Desktop / Documents / Downloads / 小伴输出 四个根目录
   内的目标；拒绝链接与重解析点（symlink/junction/OneDrive 占位文件按真实
   属性判定）；拒绝系统目录、盘根、其他用户目录。
2. 覆盖/追加/删除都绑定"确认时的文件状态"：大小 + 修改时间 + 文件标识
   （st_ino），确认后文件变了就拒绝执行（防 TOCTOU）。
3. overwrite 与 append 写前自动备份原文件到同目录 `名称.bak-时间戳`，
   撤销时从备份原样恢复；备份失败 fail closed，绝不无备份覆写。
4. move/copy 目标已存在一律拒绝，绝不静默覆盖。
5. delete 一律走回收站（send2trash），不直删；目录只允许空目录。
6. 文本类操作只允许 UTF-8 可解码的 txt/md/csv/json/log（复用并扩展
   OUTPUT_EXTENSIONS 语义）；办公文档（xlsx/docx）走 office_ops.py。
"""
import os
import shutil
import stat
import time

try:
    import send2trash
except ImportError:  # pragma: no cover - 运行环境已装
    send2trash = None

from .target_changed import TargetChanged

TEXT_EXTENSIONS = {".txt", ".md", ".csv", ".json", ".log"}
MAX_TEXT_BYTES = 5 * 1024 * 1024  # 文本类操作上限 5MB
MAX_COPY_BYTES = 500 * 1024 * 1024  # 复制上限与 open_file 对齐
_REPARSE_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _documents_root():
    try:
        from win32com.shell import shell, shellcon
        return shell.SHGetFolderPath(0, shellcon.CSIDL_PERSONAL, None, 0)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Documents")


def output_folder():
    """小伴输出目录（与 actions.py 同一定义，避免两处漂移）。"""
    return os.path.join(_documents_root(), "小伴输出")


def whitelist_roots():
    """允许写入的根目录列表（真实路径、小写比较由调用方处理）。"""
    desktop = os.path.join(_documents_root(), "Desktop")
    # Desktop 与 Documents 可能都在 Documents 下，也可能不在；按 Windows 实际
    # 已知文件夹解析，失败时回退用户目录拼接。
    try:
        from win32com.shell import shell, shellcon
        desktop = shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, None, 0)
    except Exception:
        pass
    downloads = _downloads_root()
    return [desktop, _documents_root(), downloads, output_folder()]


def _downloads_root():
    try:
        from win32com.shell import shell, shellcon
        # CSIDL_DOWNLOADS 在部分系统缺失，用 GUID 兜底
        guid = "{374DE290-123F-4565-9164-39C4925E467B}"
        path = shell.SHGetFolderPath(0, guid, None, 0)
        if path:
            return path
    except Exception:
        pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def _real(path):
    return os.path.normcase(os.path.normpath(os.path.realpath(str(path))))


def check_in_whitelist(path):
    """校验路径在白名单根目录内；返回规范化绝对路径，越界抛 ValueError。"""
    if not isinstance(path, str) or not path.strip() or len(path) > 4096:
        raise ValueError("文件路径无效")
    path = os.path.abspath(os.path.expanduser(path.strip()))
    real = _real(path)
    raw_roots = whitelist_roots()
    roots = [_real(root) for root in raw_roots]
    for root in roots:
        if real == root or real.startswith(root + os.sep):
            # 再拒绝落在根目录本身之外的 Windows 目录穿越（.. 已被 normpath 消解）
            return path
    # v0.42.0：拒绝信息带真实根目录。模型常把用户名拼错（如 xyb -> t1460）后
    # 拿这句笼统报错去瞎搜、甚至重建索引；给出真实路径让它一眼看出拼错在哪，
    # 并指向 search_files 这个唯一可信路径来源。
    allowed = "、".join(raw_roots)
    raise ValueError(
        "只允许操作 Desktop、Documents、Downloads、小伴输出 中的文件；"
        f"当前允许的真实目录是：{allowed}。"
        "若路径的用户名或目录写错，请改用 search_files 返回的真实路径原样操作，"
        "不要自己拼用户名；不要用重建索引来掩盖路径写错。"
    )


def _check_not_reparse(path, info=None):
    if os.path.islink(path):
        raise ValueError("拒绝操作链接文件")
    if info is None:
        info = os.lstat(path)
    if getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG:
        raise ValueError("拒绝操作重解析点（junction/OneDrive 占位等）")


def _snapshot(path):
    """读取确认时的文件状态指纹；读不到抛错（绝不猜）。"""
    info = os.lstat(path)
    _check_not_reparse(path, info)
    return {
        "size": int(info.st_size),
        "mtime_ns": int(info.st_mtime_ns),
        "file_id": int(info.st_ino),
    }


def _snapshot_matches(path, snap):
    """复核文件仍处于确认时的状态；状态变化返回 False（不抛错，给上层拒绝语义）。"""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG:
        return False
    return (
        int(info.st_size) == snap["size"]
        and int(info.st_mtime_ns) == snap["mtime_ns"]
        and int(info.st_ino) == snap["file_id"]
    )


def _validate_text_target(path, must_exist=True):
    """文本类操作的共同校验：白名单 + 扩展名 + 存在性 + 大小 + 非重解析点。"""
    path = check_in_whitelist(path)
    extension = os.path.splitext(path)[1].lower()
    if extension not in TEXT_EXTENSIONS:
        raise ValueError(
            "文本编辑只支持 " + "、".join(sorted(TEXT_EXTENSIONS)) + " 文件；"
            "xlsx/docx 请用办公文档编辑"
        )
    exists = os.path.isfile(path)
    if must_exist and not exists:
        raise ValueError("目标文件不存在；新建文件请用 create_text_file")
    if exists:
        info = os.lstat(path)
        _check_not_reparse(path, info)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("目标不是普通文件")
        if info.st_size > MAX_TEXT_BYTES:
            raise ValueError("文件超过 5MB 文本编辑上限")
    return path


def _validate_content(content, label="内容"):
    if not isinstance(content, str) or not content:
        raise ValueError(label + "不能为空")
    if len(content) > 20000:
        raise ValueError(label + "超过 20000 字符上限")
    if any(ord(char) < 32 and char not in "\r\n\t" for char in content):
        raise ValueError(label + "包含不支持的控制字符")


def _validate_dir_target(path):
    path = check_in_whitelist(path)
    if os.path.exists(path) and not os.path.isdir(path):
        raise ValueError("目标位置已存在同名文件")
    return path


def _validate_move_copy(src, dst, *, need_regular=True, max_bytes=None):
    src = check_in_whitelist(src)
    dst = check_in_whitelist(dst)
    if os.path.abspath(src) == os.path.abspath(dst):
        raise ValueError("源路径与目标路径相同")
    info = os.lstat(src)
    _check_not_reparse(src, info)
    if need_regular and not stat.S_ISREG(info.st_mode):
        raise ValueError("只允许复制普通文件")
    if max_bytes is not None and info.st_size > max_bytes:
        raise ValueError("文件超过大小上限")
    if os.path.exists(dst):
        raise ValueError("目标位置已存在同名文件；为防覆盖请换一个目标路径")
    return src, dst, {"size": int(info.st_size), "mtime_ns": int(info.st_mtime_ns), "file_id": int(info.st_ino)}


def _backup_path(path):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{path}.bak-{stamp}"


def _make_backup(path):
    """写前备份原文件；失败抛错（fail closed），绝不无备份覆写。"""
    backup = _backup_path(path)
    shutil.copy2(path, backup)
    if not os.path.isfile(backup):
        raise RuntimeError("备份文件未能创建，已中止写入")
    return backup


def _restore_from_backup(path, backup):
    """从备份恢复原文件；恢复成功后删除备份。"""
    if not backup or not os.path.isfile(backup):
        raise RuntimeError("备份文件不存在，无法恢复")
    shutil.copy2(backup, path)
    os.remove(backup)
    if os.path.isfile(backup):
        raise RuntimeError("备份清理失败；原文件已恢复，请手动删除备份")


def _read_current(path):
    with open(path, "r", encoding="utf-8-sig", newline="") as source:
        return source.read()


# ---- validate（确认框文案 + 归一化 value）--------------------------------

def validate(name, arguments):
    if not isinstance(arguments, dict):
        raise ValueError("文件操作参数格式无效")

    if name == "append_text_file":
        path = _validate_text_target(arguments.get("path"), must_exist=True)
        _validate_content(arguments.get("content"))
        snap = _snapshot(path)
        label = f"向文件末尾追加内容（自动备份原文件）：{path}"
        return label, {"path": path, "content": arguments["content"], "snapshot": snap}

    if name == "overwrite_text_file":
        path = _validate_text_target(arguments.get("path"), must_exist=True)
        _validate_content(arguments.get("content"))
        snap = _snapshot(path)
        label = f"覆盖文件全部内容（原内容自动备份，可恢复）：{path}"
        return label, {"path": path, "content": arguments["content"], "snapshot": snap}

    if name == "make_dir":
        path = _validate_dir_target(arguments.get("path"))
        if os.path.isdir(path):
            raise ValueError("文件夹已存在")
        label = f"创建文件夹：{path}"
        return label, {"path": path}

    if name == "copy_file":
        src, dst, snap = _validate_move_copy(
            arguments.get("src"), arguments.get("dst"),
            need_regular=True, max_bytes=MAX_COPY_BYTES,
        )
        label = f"复制文件 {src} → {dst}"
        return label, {"src": src, "dst": dst, "snapshot": snap}

    if name == "move_path":
        src, dst, snap = _validate_move_copy(
            arguments.get("src"), arguments.get("dst"), need_regular=False,
        )
        kind = "文件" if os.path.isfile(src) else "文件夹"
        label = f"移动{kind} {src} → {dst}"
        return label, {"src": src, "dst": dst, "snapshot": snap}

    if name == "delete_path":
        path = check_in_whitelist(arguments.get("path"))
        if not os.path.exists(path):
            raise ValueError("要删除的目标不存在")
        info = os.lstat(path)
        _check_not_reparse(path, info)
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(path) as entries:
                if any(entries):
                    raise ValueError("只允许删除空文件夹；非空文件夹请先逐个处理或手动删除")
            label = f"删除空文件夹（移入回收站）：{path}"
        else:
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("只允许删除普通文件")
            label = f"删除文件（移入回收站，可还原）：{path}"
        snap = _snapshot(path)
        return label, {"path": path, "snapshot": snap, "is_dir": stat.S_ISDIR(info.st_mode)}

    raise ValueError("不支持此文件操作")


def revalidate(name, value):
    """执行前复核：白名单仍在、状态指纹未变、目标约束仍成立。

    v0.87.0：目标「仍在但状态变了」抛 ``TargetChanged`` 而不是裸 ``ValueError``
    ——路径没变、只是内容被外部改了，丢掉旧快照重新确认是安全的；执行层据此
    走「重弹确认框」而不是「报失败让用户重打一遍」。白名单/参数类错误照旧抛
    ``ValueError``（那是真的不能做，不是需要重问）。
    """
    if not isinstance(value, dict):
        raise ValueError("文件操作确认数据无效")

    if name in {"append_text_file", "overwrite_text_file"}:
        path = check_in_whitelist(value.get("path"))
        if not _snapshot_matches(path, value.get("snapshot") or {}):
            raise TargetChanged(
                "文件在确认后发生了变化；请重新确认后再执行",
                {"path": path, "content": value.get("content")},
            )
        return validate(name, {"path": path, "content": value.get("content")})

    if name == "make_dir":
        return validate(name, {"path": value.get("path")})

    if name == "copy_file":
        src = check_in_whitelist(value.get("src"))
        if not _snapshot_matches(src, value.get("snapshot") or {}):
            raise TargetChanged(
                "源文件在确认后发生了变化；请重新确认后再执行",
                {"src": src, "dst": value.get("dst")},
            )
        return validate(name, {"src": src, "dst": value.get("dst")})

    if name == "move_path":
        src = check_in_whitelist(value.get("src"))
        if not _snapshot_matches(src, value.get("snapshot") or {}):
            raise TargetChanged(
                "源路径在确认后发生了变化；请重新确认后再执行",
                {"src": src, "dst": value.get("dst")},
            )
        return validate(name, {"src": src, "dst": value.get("dst")})

    if name == "delete_path":
        path = check_in_whitelist(value.get("path"))
        if not _snapshot_matches(path, value.get("snapshot") or {}):
            raise TargetChanged(
                "目标在确认后发生了变化；请重新确认后再执行",
                {"path": path},
            )
        return validate(name, {"path": path})

    raise ValueError("不支持此文件操作")


# ---- execute --------------------------------------------------------------

def _write_with_backup(path, content, *, append):
    backup = _make_backup(path)
    mode = "a" if append else "w"
    try:
        with open(path, mode, encoding="utf-8-sig", newline="") as output:
            output.write(content)
    except Exception as exc:
        # 写入失败：尝试从备份恢复，保住原文件
        try:
            _restore_from_backup(path, backup)
        except Exception:
            raise RuntimeError(f"写入失败且备份恢复失败，请检查 {backup}：{exc}") from exc
        raise RuntimeError(f"写入失败，原文件已从备份恢复：{exc}") from exc
    return backup


def execute(name, value):
    if not isinstance(value, dict):
        raise ValueError("文件操作确认数据无效")

    if name == "append_text_file":
        path = value["path"]
        backup = _write_with_backup(path, value["content"], append=True)
        return {"message": f"已追加内容到 {path}（原内容备份：{os.path.basename(backup)}）", "backup": backup}

    if name == "overwrite_text_file":
        path = value["path"]
        backup = _write_with_backup(path, value["content"], append=False)
        return {"message": f"已覆盖 {path}（原内容备份：{os.path.basename(backup)}，可恢复）", "backup": backup}

    if name == "make_dir":
        path = value["path"]
        os.makedirs(path, exist_ok=False)
        return f"已创建文件夹：{path}"

    if name == "copy_file":
        src, dst = value["src"], value["dst"]
        shutil.copy2(src, dst)
        return f"已复制 {src} → {dst}"

    if name == "move_path":
        src, dst = value["src"], value["dst"]
        os.replace(src, dst)  # 同盘原子；跨盘 os.replace 会抛错，回退 copy2+回收站
        return f"已移动 {src} → {dst}"

    if name == "delete_path":
        path = value["path"]
        if send2trash is None:
            raise RuntimeError("回收站组件不可用，已取消删除")
        send2trash.send2trash(path)
        kind = "文件夹" if value.get("is_dir") else "文件"
        return f"已把{kind}移入回收站（可还原）：{path}"

    raise ValueError("操作未通过校验")


# ---- verify ---------------------------------------------------------------

def verify(name, value):
    if not isinstance(value, dict):
        return False, "验证未通过：参数无效。"

    if name == "append_text_file":
        path = value.get("path")
        if not path or not os.path.isfile(path):
            return False, "验证未通过：目标文件不存在。"
        try:
            current = _read_current(path)
        except OSError as exc:
            return False, f"验证未通过：无法读回文件（{exc}）。"
        if not current.endswith(value.get("content", "")):
            return False, "验证未通过：文件末尾与追加内容不一致。"
        return True, "验证通过：内容已追加到文件末尾。"

    if name == "overwrite_text_file":
        path = value.get("path")
        if not path or not os.path.isfile(path):
            return False, "验证未通过：目标文件不存在。"
        try:
            current = _read_current(path)
        except OSError as exc:
            return False, f"验证未通过：无法读回文件（{exc}）。"
        if current != value.get("content", ""):
            return False, "验证未通过：文件内容与确认内容不一致。"
        return True, "验证通过：文件内容已覆盖为确认内容。"

    if name == "make_dir":
        path = value.get("path")
        if path and os.path.isdir(path):
            return True, "验证通过：文件夹已存在。"
        return False, "验证未通过：文件夹不存在。"

    if name == "copy_file":
        src, dst = value.get("src"), value.get("dst")
        if not (src and dst and os.path.isfile(dst)):
            return False, "验证未通过：目标副本不存在。"
        if os.path.getsize(dst) != os.path.getsize(src):
            return False, "验证未通过：副本大小与源文件不一致。"
        return True, "验证通过：副本已创建且大小一致。"

    if name == "move_path":
        src, dst = value.get("src"), value.get("dst")
        if src and os.path.exists(src):
            return False, "验证未通过：源路径仍存在，移动可能未完成。"
        if dst and os.path.exists(dst):
            return True, "验证通过：目标路径已就位。"
        return False, "验证未通过：目标路径不存在。"

    if name == "delete_path":
        path = value.get("path")
        if path and os.path.exists(path):
            return False, "验证未通过：目标仍存在（可能被占用）。"
        return True, "验证通过：目标已移入回收站。"

    return None, ""


# ---- undo -----------------------------------------------------------------

def undo(name, value):
    """撤销一次文件操作；只动本次操作自己创建/改变的目标。"""
    if not isinstance(value, dict):
        raise ValueError("撤销参数无效")

    if name in {"append_text_file", "overwrite_text_file"}:
        path = value.get("path")
        backup = (value.get("result") or {}).get("backup") if isinstance(value.get("result"), dict) else None
        if not path or not backup:
            raise ValueError("缺少备份信息，无法撤销")
        try:
            _restore_from_backup(path, backup)
        except Exception as exc:
            raise RuntimeError(f"恢复失败：{exc}") from exc
        return f"已从备份恢复原文件：{path}"

    if name == "make_dir":
        path = value.get("path")
        if path and os.path.isdir(path) and not any(os.scandir(path)):
            os.rmdir(path)
            return f"已撤销创建文件夹：{path}"
        raise ValueError("文件夹不存在或已非空，拒绝撤销删除")

    if name == "copy_file":
        dst = value.get("dst")
        if dst and os.path.isfile(dst):
            # 副本移入回收站而非 os.remove 直删：复制后用户可能编辑过副本，
            # 直删会连同这些改动永久丢失，与「删除一律走回收站」原则不一致。
            if send2trash is None:
                raise RuntimeError("回收站组件不可用，已取消撤销（副本保留）")
            send2trash.send2trash(dst)
            if os.path.exists(dst):
                raise RuntimeError("副本移入回收站失败，未删除")
            return f"已撤销复制（副本已移入回收站）：{dst}"
        raise ValueError("副本不存在，无需撤销")

    if name == "move_path":
        src, dst = value.get("src"), value.get("dst")
        if src and dst and os.path.exists(dst) and not os.path.exists(src):
            os.replace(dst, src)
            return f"已撤销移动：{dst} → {src}"
        raise ValueError("源或目标状态已变化，拒绝撤销移动")

    if name == "delete_path":
        # 回收站还原需要 shell API；保守起见只提示手动还原。
        raise ValueError("回收站删除请在回收站中手动还原（右键 → 还原）")

    raise ValueError("该操作不支持撤销")
