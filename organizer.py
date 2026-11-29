"""Preview, move without overwriting, and reverse batches of local Windows files."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import sqlite3
import stat
import threading
from uuid import uuid4


RULES = {
    "文档": frozenset((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".csv",
                      ".odt", ".ods", ".odp", ".rtf", ".epub")),
    "图片": frozenset((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".avif", ".svg")),
    "音视频": frozenset((".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".mp4", ".mov", ".mkv",
                       ".webm", ".avi", ".wmv", ".m4v", ".mpg", ".mpeg")),
    "压缩包": frozenset((".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz", ".zst", ".tgz")),
    "安装包": frozenset((".exe", ".msi", ".msix", ".appx", ".msixbundle", ".appxbundle", ".iso", ".apk")),
}
_CATEGORY = {suffix: category for category, suffixes in RULES.items() for suffix in suffixes}
_TEMP = (".crdownload", ".part", ".partial", ".download", ".tmp", ".filepart")
_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_ATTRIBUTE_HIDDEN = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2)
_LOCAL_OPERATION = threading.Lock()
_UNCERTAIN = ("moving", "undoing")

Progress = Callable[[int, int], None]
Cancellation = Callable[[], bool]
Fingerprint = tuple[int, int, int, int, int]


class OrganizerError(Exception):
    """A user-visible action could not be started safely."""


@dataclass(frozen=True)
class PreviewItem:
    name: str
    category: str | None
    destination: str | None
    size: int
    status: str
    reason: str
    identity: Fingerprint | None = None


@dataclass(frozen=True)
class Plan:
    root: Path
    items: tuple[PreviewItem, ...]
    root_identity: tuple[int, int]

    @property
    def movable_count(self) -> int:
        return sum(item.status == "ready" for item in self.items)

    @property
    def conflict_count(self) -> int:
        return sum(item.status == "conflict" for item in self.items)

    @property
    def skipped_count(self) -> int:
        return sum(item.status == "skipped" for item in self.items)


@dataclass(frozen=True)
class ResultItem:
    name: str
    destination: str | None
    status: str
    reason: str


@dataclass(frozen=True)
class RunReport:
    run_id: str | None
    items: tuple[ResultItem, ...]
    cancelled: bool = False

    @property
    def moved(self) -> int:
        return sum(item.status == "moved" for item in self.items)

    @property
    def restored(self) -> int:
        return sum(item.status == "restored" for item in self.items)

    @property
    def skipped(self) -> int:
        return sum(item.status in ("skipped", "conflict") for item in self.items)

    @property
    def failed(self) -> int:
        return sum(item.status == "failed" for item in self.items)

    @property
    def conflicts(self) -> int:
        return sum(item.status == "conflict" for item in self.items)


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    root: Path
    created_at: str
    moved: int
    restored: int
    undoable: int
    pending: int


def _entry(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


def _simple_name(value: str) -> bool:
    path = PureWindowsPath(value)
    return (bool(value) and value not in (".", "..") and path.name == value and not path.is_reserved()
            and ":" not in value and value.rstrip(" .") == value)


def _key(info: os.stat_result) -> tuple[int, int]:
    if not info.st_ino:
        raise OrganizerError("当前文件系统无法核对文件身份，请选择本机磁盘中的目录。")
    return info.st_dev, info.st_ino


def _identity(info: os.stat_result) -> Fingerprint:
    device, inode = _key(info)
    return device, inode, info.st_size, info.st_mtime_ns, getattr(info, "st_birthtime_ns", 0)


def _directory(path: Path) -> os.stat_result:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or _is_link(info):
        raise OrganizerError("目录是链接、重解析点或普通文件，已跳过。")
    return info


def _selected_root(path: str | Path) -> Path:
    selected = Path(os.path.abspath(os.fspath(path)))
    if os.name == "nt" and selected.drive.startswith("\\\\"):
        raise OrganizerError("该版本支持本机磁盘目录。")
    try:
        for parent in reversed((selected, *selected.parents)):
            _directory(parent)
        return selected.resolve(strict=True)
    except OSError as error:
        raise OrganizerError("无法打开所选目录。请检查目录是否存在及访问权限。") from error


def _same_root(path: Path, identity: tuple[int, int]) -> Path:
    root = _selected_root(path)
    if root != path or _key(_directory(root)) != identity:
        raise OrganizerError("原目录位置已变化，请重新选择。")
    return root


def _child_paths(root: Path, name: str, category: str) -> tuple[Path, Path, Path]:
    if not _simple_name(name) or category not in RULES:
        raise OrganizerError("文件名称或分类无效，已跳过。")
    folder = root / category
    original = root / name
    destination = folder / name
    if original.parent != root or folder.parent != root or destination.parent != folder:
        raise OrganizerError("预览路径超出所选目录，已跳过。")
    return original, folder, destination


def _file_matches(path: Path, expected: Fingerprint) -> bool:
    info = _entry(path)
    return info is not None and stat.S_ISREG(info.st_mode) and not _is_link(info) and _identity(info) == expected


@contextmanager
def _open_handle(path: Path, access: int, sharing: int, *, directory: bool = False) -> Iterator[int]:
    import ctypes
    from ctypes import wintypes

    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    open_path = lib.CreateFileW
    open_path.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                          wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    open_path.restype = wintypes.HANDLE
    close = lib.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    flags = 0x00200000  # FILE_FLAG_OPEN_REPARSE_POINT
    if directory:
        flags |= 0x02000000  # FILE_FLAG_BACKUP_SEMANTICS
    value = str(path)
    native_path = value if value.startswith("\\\\?\\") else "\\\\?\\" + value
    handle = open_path(native_path, access, sharing, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield handle
    finally:
        close(handle)


def _move_file(source: Path, destination: Path, expected: Fingerprint) -> None:
    """Rename the verified file handle, with Windows ReplaceIfExists disabled."""
    if os.name != "nt":
        raise OrganizerError("文件移动与撤销需要在 Windows 中运行。")
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class RenameInfo(ctypes.Structure):
        _fields_ = [("flags", wintypes.DWORD), ("root", wintypes.HANDLE),
                    ("length", wintypes.DWORD), ("name", wintypes.WCHAR)]

    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    rename = lib.SetFileInformationByHandle
    rename.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    rename.restype = wintypes.BOOL
    process = lib.GetCurrentProcess
    process.restype = wintypes.HANDLE
    duplicate = lib.DuplicateHandle
    duplicate.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.HANDLE),
                          wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    duplicate.restype = wintypes.BOOL

    # DELETE and FILE_READ_ATTRIBUTES, sharing reads only. Hold the source through verification and rename.
    with _open_handle(source, 0x10080, 1) as handle:
        copied = wintypes.HANDLE()
        current = process()
        if not duplicate(current, handle, current, ctypes.byref(copied), 0, False, 2):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            descriptor = msvcrt.open_osfhandle(copied.value, os.O_RDONLY)
        except OSError:
            lib.CloseHandle(copied)
            raise
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or _is_link(info) or _identity(info) != expected:
                raise OrganizerError("文件在预览后已变化，保留原文件。")
            native_path = "\\\\?\\" + str(destination)
            encoded = native_path.encode("utf-16-le")
            offset = RenameInfo.name.offset
            length = max(ctypes.sizeof(RenameInfo), offset + len(encoded) + 2)
            raw = ctypes.create_string_buffer(length)
            values = RenameInfo.from_buffer(raw)
            values.length = len(encoded)
            ctypes.memmove(ctypes.addressof(raw) + offset, encoded, len(encoded))
            if not rename(handle, 3, raw, length):  # FileRenameInfo, flags are zero
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            os.close(descriptor)


@contextmanager
def _keep_directory_paths(root: Path, folder: Path | None = None) -> Iterator[None]:
    """Hold the actual parent directories against Windows link and rename swaps."""
    if os.name != "nt":
        yield
        return
    from contextlib import ExitStack

    # Windows no-delete sharing prevents ordinary parent removal or renames.
    paths = (*reversed(root.parents), root)
    if folder is not None:
        paths = (*paths, folder)
    with ExitStack() as stack:
        for path in paths:
            stack.enter_context(_open_handle(path, 0, 3, directory=True))
            _directory(path)
        yield


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    if os.name != "nt":
        raise OrganizerError("此版本只支持 Windows 整理与历史记录。")
    import msvcrt
    if not _LOCAL_OPERATION.acquire(blocking=False):
        raise OrganizerError("整理器正在运行另一项操作，请稍后再试。")
    try:
        with path.open("a+b") as file:
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise OrganizerError("另一个窗口正在整理或撤销，请稍后再试。") from error
            try:
                yield
            finally:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        _LOCAL_OPERATION.release()


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _display_error(error: OSError | OrganizerError) -> str:
    if isinstance(error, OrganizerError):
        return str(error)
    if isinstance(error, FileExistsError) or getattr(error, "winerror", None) in (80, 183):
        return "同名文件或目录已存在，保留双方。"
    if isinstance(error, PermissionError) or getattr(error, "winerror", None) in (5, 32, 33):
        return "文件被占用或当前用户没有移动权限。"
    if isinstance(error, FileNotFoundError):
        return "文件或目录已不存在，请重新检查。"
    return f"系统无法完成移动（错误 {getattr(error, 'winerror', None) or error.errno or '未知'}）。"


SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    root_key TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    ordinal INTEGER NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    state TEXT NOT NULL,
    info TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, ordinal)
);
"""


class Organizer:
    def __init__(self, state_dir: str | Path | None = None):
        if state_dir is None:
            local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            state_dir = local / "DownloadOrganizer"
        self.state_dir = Path(state_dir).expanduser().resolve()

    def _guard_workspace(self, root: Path) -> None:
        if self.state_dir.is_relative_to(root) or root.is_relative_to(self.state_dir):
            raise OrganizerError("请选择与应用记录目录分开的文件夹。")

    @contextmanager
    def _journal(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with _file_lock(self.state_dir / "organizer.lock"):
            db = sqlite3.connect(self.state_dir / "history.sqlite3", isolation_level=None)
            try:
                db.row_factory = sqlite3.Row
                db.executescript("PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;" + SCHEMA)
                yield db
            finally:
                db.close()

    def preview(self, root: str | Path) -> Plan:
        """Read immediate folder entries and build a plan. This method creates no files."""
        selected = _selected_root(root)
        self._guard_workspace(selected)
        identity = _key(_directory(selected))
        try:
            names = sorted(selected.iterdir(), key=lambda path: (path.name.casefold(), path.name))
        except OSError as error:
            raise OrganizerError("无法扫描该目录。请检查目录权限。") from error
        return Plan(selected, tuple(self._preview_one(selected, path) for path in names), identity)

    def _preview_one(self, root: Path, path: Path) -> PreviewItem:
        name = path.name
        try:
            file = path.lstat()
        except OSError as error:
            return PreviewItem(name, None, None, 0, "skipped", _display_error(error))
        if _is_link(file):
            return PreviewItem(name, None, None, 0, "skipped", "链接或重解析点")
        if not stat.S_ISREG(file.st_mode):
            return PreviewItem(name, None, None, 0, "skipped", "子目录或其他类型")
        if (not _simple_name(name) or name.startswith(("~$", ".")) or name.casefold().endswith(_TEMP)
                or getattr(file, "st_file_attributes", 0) & _ATTRIBUTE_HIDDEN):
            return PreviewItem(name, None, None, file.st_size, "skipped", "临时、隐藏或特殊名称")
        category = _CATEGORY.get(path.suffix.casefold())
        if not category:
            return PreviewItem(name, None, None, file.st_size, "skipped", "没有匹配的分类规则")
        destination = str(Path(category) / name)
        try:
            _, folder, target = _child_paths(root, name, category)
            folder_info = _entry(folder)
            if folder_info is not None:
                _directory(folder)
                if _entry(target) is not None:
                    return PreviewItem(name, category, destination, file.st_size, "conflict", "目标有同名文件或目录")
            return PreviewItem(name, category, destination, file.st_size, "ready", "确认后移动", _identity(file))
        except (OSError, OrganizerError) as error:
            return PreviewItem(name, category, destination, file.st_size, "conflict", _display_error(error))

    @staticmethod
    def _set(db, run_id, ordinal, state, info="") -> None:
        db.execute("UPDATE entries SET state=?, info=? WHERE run_id=? AND ordinal=?", (state, info, run_id, ordinal))

    def _recover(self, db) -> list[RunReport]:
        """Resolve journal intents by checking both locations, with no file moves."""
        rows = db.execute("""
            SELECT entries.*, runs.root, runs.root_key FROM entries JOIN runs USING (run_id)
            WHERE entries.state IN ('moving', 'undoing') ORDER BY runs.created_at, entries.ordinal
        """).fetchall()
        recovered: dict[str, list[ResultItem]] = {}
        for entry in rows:
            run_id = entry["run_id"]
            name = entry["name"]
            category = entry["category"]
            destination = str(Path(category) / name)
            direction = entry["state"]
            try:
                root = _same_root(Path(entry["root"]), tuple(json.loads(entry["root_key"])))
                self._guard_workspace(root)
                original, folder, target = _child_paths(root, name, category)
                if _entry(folder) is not None:
                    _directory(folder)
                fingerprint = tuple(json.loads(entry["fingerprint"]))
                at_original = _file_matches(original, fingerprint)
                at_target = _file_matches(target, fingerprint)
            except (OSError, OrganizerError):
                at_original = at_target = False

            if at_original == at_target:
                note = "文件位置待核对。保留现有文件，重新打开原目录后可再次检查。"
                self._set(db, run_id, entry["ordinal"], direction, note)
                state = "conflict"
            elif direction == "undoing":
                state = "restored" if at_original else "moved"
                note = "已确认恢复原位。" if at_original else "撤销未完成，可再次撤销。"
                self._set(db, run_id, entry["ordinal"], state, note)
            else:
                state = "moved" if at_target else "failed"
                note = "已确认文件位于分类目录。" if at_target else "移动未完成，文件仍在原位置。"
                self._set(db, run_id, entry["ordinal"], state, note)

            recovered.setdefault(run_id, []).append(ResultItem(name, destination, state, note))
        return [RunReport(run, tuple(items)) for run, items in recovered.items()]

    def recover(self) -> list[RunReport]:
        with self._journal() as db:
            return self._recover(db)

    @staticmethod
    def _create_category(root: Path, folder: Path) -> None:
        if folder.parent != root:
            raise OrganizerError("分类目录不在所选目录中。")
        try:
            folder.mkdir()
        except FileExistsError:
            _directory(folder)


    def apply(self, plan: Plan, *, progress: Progress | None = None,
              cancelled: Cancellation | None = None) -> RunReport:
        """Move the exact previewed files without replacing existing paths."""
        root = _same_root(plan.root, plan.root_identity)
        self._guard_workspace(root)
        if not plan.movable_count:
            return RunReport(None, tuple(ResultItem(it.name, it.destination, it.status, it.reason) for it in plan.items))
        run_id = uuid4().hex
        ready = [item for item in plan.items if item.status == "ready"]
        output = [ResultItem(it.name, it.destination, it.status, it.reason) for it in plan.items if it.status != "ready"]
        stopped = False
        with self._journal() as db:
            self._recover(db)
            db.execute("INSERT INTO runs VALUES (?, ?, ?, ?)", (run_id, str(root), json.dumps(plan.root_identity), _stamp()))
            for ordinal, item in enumerate(ready, start=1):
                if cancelled and cancelled():
                    stopped = True
                    output.extend(ResultItem(entry.name, entry.destination, "skipped", "取消后保留在原处")
                                  for entry in ready[ordinal - 1:])
                    break
                result = self._apply_one(db, run_id, ordinal, root, plan.root_identity, item)
                output.append(result)
                if progress:
                    progress(ordinal, len(ready))
        return RunReport(run_id, tuple(output), stopped)

    def _apply_one(self, db, run_id, ordinal, root, root_identity, item) -> ResultItem:
        if item.category not in RULES or item.identity is None:
            return ResultItem(item.name, item.destination, "skipped", "预览无有效文件身份")
        journaled = False
        try:
            _same_root(root, root_identity)
            original, folder, target = _child_paths(root, item.name, item.category)
            if not _file_matches(original, item.identity):
                return ResultItem(item.name, item.destination, "skipped", "文件在预览后已变化，保留原文件")
            with _keep_directory_paths(root):
                _same_root(root, root_identity)
                self._create_category(root, folder)
            with _keep_directory_paths(root, folder):
                _same_root(root, root_identity)
                if not _file_matches(original, item.identity):
                    return ResultItem(item.name, item.destination, "skipped", "文件在预览后已变化，保留原文件")
                if _entry(target) is not None:
                    return ResultItem(item.name, item.destination, "conflict", "目标有同名文件或目录，保留双方")
                db.execute("INSERT INTO entries VALUES (?, ?, ?, ?, ?, 'moving', '')",
                           (run_id, ordinal, item.name, item.category, json.dumps(item.identity)))
                journaled = True
                _move_file(original, target, item.identity)
                self._set(db, run_id, ordinal, "moved")
            return ResultItem(item.name, item.destination, "moved", "已移动")
        except (OSError, OrganizerError) as error:
            reason = _display_error(error)
            if journaled:
                self._set(db, run_id, ordinal, "failed", reason)
            status = "conflict" if isinstance(error, FileExistsError) else "failed"
            return ResultItem(item.name, item.destination, status, reason)

    def history(self, root: str | Path | None = None) -> list[RunSummary]:
        """Show completed and recoverable batches in reverse chronological order."""
        selected = str(_selected_root(root)) if root is not None else None
        with self._journal() as db:
            self._recover(db)
            rows = db.execute("""
                SELECT runs.*,
                       COUNT(CASE WHEN state IN ('moved', 'restored', 'undoing') THEN 1 END) moved,
                       COUNT(CASE WHEN state = 'restored' THEN 1 END) restored,
                       COUNT(CASE WHEN state = 'moved' THEN 1 END) undoable,
                       COUNT(CASE WHEN state IN ('moving', 'undoing') THEN 1 END) pending
                FROM runs LEFT JOIN entries USING (run_id)
                WHERE (? IS NULL OR root = ? COLLATE NOCASE)
                GROUP BY runs.run_id
                HAVING moved > 0 OR pending > 0
                ORDER BY runs.created_at DESC, runs.rowid DESC
            """, (selected, selected)).fetchall()
            return [RunSummary(row["run_id"], Path(row["root"]), row["created_at"], row["moved"],
                               row["restored"], row["undoable"], row["pending"]) for row in rows]

    def undo(self, run_id: str, *, progress: Progress | None = None,
             cancelled: Cancellation | None = None) -> RunReport:
        """Reverse only successful, still-matching moves in a single organized batch."""
        output = []
        stopped = False
        with self._journal() as db:
            self._recover(db)
            run = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if not run:
                raise OrganizerError("找不到该批次的整理记录。")
            root_identity = tuple(json.loads(run["root_key"]))
            root = _same_root(Path(run["root"]), root_identity)
            self._guard_workspace(root)
            entries = db.execute("""
                SELECT * FROM entries WHERE run_id=? AND state IN ('moved','moving','undoing')
                ORDER BY ordinal DESC
            """, (run_id,)).fetchall()
            for index, entry in enumerate(entries, start=1):
                if cancelled and cancelled():
                    stopped = True
                    output.extend(ResultItem(it["name"], str(Path(it["category"]) / it["name"]),
                                             "skipped", "取消后保留当前文件位置") for it in entries[index - 1:])
                    break
                output.append(self._undo_one(db, run_id, root, root_identity, entry))
                if progress:
                    progress(index, len(entries))
        return RunReport(run_id, tuple(output), stopped)

    def _undo_one(self, db, run_id, root, root_identity, entry) -> ResultItem:
        name, category = entry["name"], entry["category"]
        destination = str(Path(category) / name)
        if entry["state"] in _UNCERTAIN:
            return ResultItem(name, destination, "conflict", entry["info"])
        journaled = False
        try:
            _same_root(root, root_identity)
            original, folder, target = _child_paths(root, name, category)
            with _keep_directory_paths(root, folder):
                _same_root(root, root_identity)
                _directory(folder)
                if not _file_matches(target, tuple(json.loads(entry["fingerprint"]))):
                    return ResultItem(name, destination, "conflict", "整理后的文件已变化或不存在，保留当前文件")
                if _entry(original) is not None:
                    return ResultItem(name, destination, "conflict", "原位置已有文件或目录，保留双方")
                self._set(db, run_id, entry["ordinal"], "undoing")
                journaled = True
                _move_file(target, original, tuple(json.loads(entry["fingerprint"])))
                self._set(db, run_id, entry["ordinal"], "restored", "已恢复原位")
            return ResultItem(name, destination, "restored", "已恢复原位")
        except (OSError, OrganizerError) as error:
            reason = _display_error(error)
            if journaled:
                self._set(db, run_id, entry["ordinal"], "moved", reason)
            return ResultItem(name, destination, "conflict" if isinstance(error, FileExistsError) else "failed", reason)
