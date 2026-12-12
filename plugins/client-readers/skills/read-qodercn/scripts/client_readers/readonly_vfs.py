"""SQLite 文件入口。沿用系统 VFS 的锁与 WAL 读取，仅允许打开已存在的只读文件。

mode=ro 只约束主库。SQLite 还会以 CREATE 打开 WAL，并可能复用同进程写者的
可写 SHM 映射。用 SQLite 公开的 vfs/io_methods ABI 约束这两个入口；不替换默认 VFS。
"""
import ctypes as c
from contextvars import ContextVar
from functools import lru_cache
import os
import sqlite3
import threading


# sqlite3.h: sqlite3_vfs (v1–3) 与 sqlite3_io_methods (v1–3)。未覆盖的方法沿用原指针。
PTR = c.c_void_p
INT = c.c_int
READONLY, CANTOPEN, IOERR_SHMMAP = 8, 14, 10 | (21 << 8)
READONLY_CANTINIT = READONLY | (5 << 8)
SHM_EXCLUSIVE = 8
OPEN_READONLY, OPEN_READWRITE, OPEN_CREATE, OPEN_DELETEONCLOSE, OPEN_EXCLUSIVE = 1, 2, 4, 8, 16
OPEN_MAIN_DB, OPEN_WAL = 0x100, 0x80000
wal_open_denied = ContextVar("client_reader_wal_open_denied", default=False)


class VFS(c.Structure):
    _fields_ = [('iVersion', INT), ('szOsFile', INT), ('mxPathname', INT), ('pNext', PTR),
                ('zName', c.c_char_p), ('pAppData', PTR)] + [(name, PTR) for name in (
                    'xOpen xDelete xAccess xFullPathname xDlOpen xDlError xDlSym xDlClose xRandomness '
                    'xSleep xCurrentTime xGetLastError xCurrentTimeInt64 xSetSystemCall xGetSystemCall '
                    'xNextSystemCall').split()]


class Methods(c.Structure):
    _fields_ = [('iVersion', INT)] + [(name, PTR) for name in (
        'xClose xRead xWrite xTruncate xSync xFileSize xLock xUnlock xCheckReservedLock '
        'xFileControl xSectorSize xDeviceCharacteristics xShmMap xShmLock xShmBarrier '
        'xShmUnmap xFetch xUnfetch').split()]


Open = c.CFUNCTYPE(INT, PTR, PTR, PTR, INT, c.POINTER(INT))
Close = c.CFUNCTYPE(INT, PTR)
Delete = c.CFUNCTYPE(INT, PTR, PTR, INT)
ShmMap = c.CFUNCTYPE(INT, PTR, INT, INT, INT, c.POINTER(PTR))
ShmLock = c.CFUNCTYPE(INT, PTR, INT, INT, INT)
ShmBarrier = c.CFUNCTYPE(None, PTR)
ShmUnmap = c.CFUNCTYPE(INT, PTR, INT)


def read_only_methods(original, detached_wal):
    """复制固定大小的方法表；数据库页面仍由系统 SQLite 直接读取。"""
    source = c.cast(original, c.POINTER(Methods)).contents
    if source.iVersion not in (1, 2, 3):
        raise sqlite3.OperationalError('不支持当前 SQLite 文件接口版本')
    if source.iVersion == 1 or not source.xShmMap:
        if detached_wal:
            raise sqlite3.OperationalError('当前 SQLite 文件接口无法只读恢复 WAL 索引')
        return None
    methods = Methods()
    size = c.sizeof(Methods) if source.iVersion >= 3 else Methods.xFetch.offset
    c.memmove(c.byref(methods), original, size)
    if detached_wal:
        # SQLite 收到 READONLY_CANTINIT 后会在连接私有内存中恢复最后一次已提交事务。
        # 没有共享索引可加锁。主库仍走原生锁，调用方在交付结果前核对主库和日志代次。
        @ShmMap
        def missing_index(file, page, size, extend, result):
            result[0] = None
            return READONLY_CANTINIT

        lock = ShmLock(lambda file, offset, count, flags: READONLY if flags & SHM_EXCLUSIVE else 0)
        barrier = ShmBarrier(lambda file: None)
        unmap = ShmUnmap(lambda file, delete: 0)
        for field, callback in (('xShmMap', missing_index), ('xShmLock', lock),
                                ('xShmBarrier', barrier), ('xShmUnmap', unmap)):
            setattr(methods, field, c.cast(callback, PTR).value)
        return methods, missing_index, lock, barrier, unmap

    native_map = ShmMap(source.xShmMap)
    native_unmap = ShmUnmap(source.xShmUnmap)

    @ShmMap
    def shm_map(file, page, size, extend, result):
        rc = native_map(file, page, size, 0, result)
        if page > 0 and rc in (0, READONLY) and not result[0]:
            return IOERR_SHMMAP
        return READONLY if rc == 0 else rc

    @ShmUnmap
    def shm_unmap(file, delete):
        return native_unmap(file, 0)

    methods.xShmMap = c.cast(shm_map, PTR).value
    methods.xShmUnmap = c.cast(shm_unmap, PTR).value
    return methods, shm_map, shm_unmap


class ReadOnlyVFS:
    def __init__(self, allow_wal, detached_wal):
        import _sqlite3
        if os.name == 'nt':
            # 只使用当前解释器已加载的 SQLite，避免另行查找或加载同名 DLL。
            get_module = c.windll.kernel32.GetModuleHandleW
            get_module.argtypes, get_module.restype = [c.c_wchar_p], PTR
            handle = get_module('sqlite3.dll')
            if not handle:
                raise sqlite3.OperationalError('当前解释器未加载可用的 sqlite3.dll')
            lib = c.CDLL('sqlite3.dll', handle=handle)
        else:
            lib = c.CDLL(_sqlite3.__file__)
        lib.sqlite3_vfs_find.argtypes = [c.c_char_p]
        lib.sqlite3_vfs_find.restype = c.POINTER(VFS)
        lib.sqlite3_vfs_register.argtypes = [c.POINTER(VFS), INT]
        base = lib.sqlite3_vfs_find(None)
        if (not base or base.contents.zName not in (b'unix', b'win32') or
                base.contents.iVersion not in (1, 2, 3) or sqlite3.sqlite_version_info < (3, 22, 0)):
            raise sqlite3.OperationalError('不支持当前 SQLite VFS，无法保证来源只读')
        self.name = 'client_readers_ro_' + format(id(self), 'x')
        self.vfs = VFS()
        version = base.contents.iVersion
        size = (VFS.xCurrentTimeInt64.offset, VFS.xSetSystemCall.offset, c.sizeof(VFS))[version - 1]
        c.memmove(c.byref(self.vfs), base, size)
        self.vfs.zName = self.name.encode('ascii')
        self.vfs.pNext = None
        self.methods = {}
        self.method_lock = threading.Lock()
        native_open = Open(base.contents.xOpen)

        @Open
        def open_file(vfs, name, file, flags, output):
            if flags & OPEN_WAL and not allow_wal:
                wal_open_denied.set(True)
                return CANTOPEN
            if not name or flags & OPEN_DELETEONCLOSE:
                return CANTOPEN
            flags = (flags & ~(OPEN_READWRITE | OPEN_CREATE | OPEN_EXCLUSIVE)) | OPEN_READONLY
            rc = native_open(base, name, file, flags, output)
            if rc == 0 and flags & OPEN_MAIN_DB:
                pointer = c.cast(file, c.POINTER(PTR))
                original = pointer[0]
                try:
                    with self.method_lock:
                        if original not in self.methods:
                            self.methods[original] = read_only_methods(original, detached_wal)
                        wrapper = self.methods[original]
                    if wrapper is not None:
                        pointer[0] = c.addressof(wrapper[0])
                except Exception:
                    # ctypes 回调不能将 Python 异常传给 SQLite。按 xOpen 契约
                    # 关闭已打开的句柄并清空 pMethods，再向调用方报告失败。
                    Close(c.cast(original, c.POINTER(Methods)).contents.xClose)(file)
                    pointer[0] = None
                    return CANTOPEN
            return rc

        self.open = open_file
        self.delete = Delete(lambda vfs, name, sync: READONLY)
        self.vfs.xOpen = c.cast(self.open, PTR).value
        self.vfs.xDelete = c.cast(self.delete, PTR).value
        if lib.sqlite3_vfs_register(c.byref(self.vfs), 0) != 0:
            raise sqlite3.OperationalError('无法注册只读 SQLite VFS')
        self.library = lib


_lock = threading.Lock()


# SQLite 在整个进程内保留已注册的 VFS 指针，三种模式的回调需要同样的生命周期。
@lru_cache(maxsize=None)
def _registered(allow_wal, detached_wal):
    return ReadOnlyVFS(allow_wal, detached_wal)


def name(*, allow_wal, detached_wal=False):
    with _lock:
        try:
            return _registered(allow_wal, detached_wal).name
        except (AttributeError, OSError) as exc:
            raise sqlite3.OperationalError('当前 SQLite 无法提供只读文件接口') from exc
