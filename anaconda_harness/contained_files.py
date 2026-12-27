"""Open regular files without following links in their supplied physical paths."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat


def _refused() -> OSError:
    return OSError(errno.ELOOP, "O caminho exige diretórios sem links e um arquivo regular permitido.")


@contextmanager
def _posix_descriptor(path: Path, create: bool, update: bool, exclusive: bool):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(path.anchor, flags)
    descriptor = None
    try:
        for part in path.parts[1:-1]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        mode = os.O_RDWR | os.O_APPEND | os.O_CREAT if create else os.O_RDWR if update else os.O_RDONLY
        if exclusive:
            mode |= os.O_EXCL
        descriptor = os.open(path.name, mode | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
        yield descriptor
    finally:
        if descriptor is not None:
            os.close(descriptor)
        os.close(directory)


@contextmanager
def _windows_descriptor(path: Path, create: bool, update: bool, exclusive: bool):
    import ctypes
    from ctypes import wintypes
    import msvcrt
    from .bounded_io import when_free

    class AttributeTag(ctypes.Structure):
        _fields_ = [("attributes", wintypes.DWORD), ("tag", wintypes.DWORD)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                         wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    open_file.restype = wintypes.HANDLE
    attributes = kernel.GetFileInformationByHandleEx
    attributes.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    attributes.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    def opened(name: Path, directory: bool):
        access = 0x80000000 | (0x40000000 if (create or update) and not directory else 0)  # GENERIC_READ/WRITE
        disposition = 3  # OPEN_EXISTING
        if create and not directory:
            disposition = 1 if exclusive else 4  # CREATE_NEW / OPEN_ALWAYS
        # Without FILE_SHARE_DELETE, held directory handles prevent path-component replacement.
        handle = open_file(str(name), access, 3, None, disposition, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        info = AttributeTag()
        try:
            if not attributes(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if info.attributes & 0x400 or bool(info.attributes & 0x10) != directory:
                raise _refused()
            return handle
        except BaseException:
            close(handle)
            raise

    directories = []
    descriptor = None
    try:
        current = Path(path.anchor)
        directories.append(opened(current, True))
        for part in path.parts[1:-1]:
            current /= part
            if create:
                try:
                    current.mkdir(mode=0o700)
                except FileExistsError:
                    pass
            directories.append(opened(current, True))
        handle = when_free(lambda: opened(path, False)) if update else opened(path, False)
        try:
            mode = os.O_RDWR | os.O_APPEND if create else os.O_RDWR if update else os.O_RDONLY
            descriptor = msvcrt.open_osfhandle(handle, mode | os.O_BINARY)
        except BaseException:
            close(handle)
            raise
        yield descriptor
    finally:
        if descriptor is not None:
            os.close(descriptor)
        for handle in reversed(directories):
            close(handle)


@contextmanager
def regular_file(path: Path, *, create: bool = False, single_link: bool = False, update: bool = False,
                 exclusive: bool = False):
    """Create in append mode, optionally requiring a new file. Update never creates or truncates."""
    if exclusive and not create:
        raise TypeError("exclusive requires create")
    if create and update:
        raise TypeError("create and update are mutually exclusive")
    path = Path(os.path.abspath(path))
    opener = _windows_descriptor if os.name == "nt" else _posix_descriptor
    with opener(path, create, update, exclusive) as descriptor:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
            raise _refused()
        with os.fdopen(descriptor, "r+b" if create or update else "rb", buffering=0 if update else -1, closefd=False) as stream:
            yield stream
