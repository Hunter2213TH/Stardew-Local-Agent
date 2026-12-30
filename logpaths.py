"""Resolve the actual Windows Documents known folder, including redirection."""
from __future__ import annotations
import ctypes
import os
from pathlib import Path
import uuid

DOCUMENTS_ID="FDD39AD0-238F-46AF-ADB4-6C85480369C7"

def _known_documents():
    from ctypes import wintypes as w
    ole=ctypes.WinDLL("ole32")
    shell=ctypes.WinDLL("shell32")
    init=ole.CoInitializeEx
    init.argtypes=[ctypes.c_void_p,w.DWORD]
    init.restype=ctypes.c_long
    uninit=ole.CoUninitialize
    uninit.argtypes=[]
    uninit.restype=None
    free=ole.CoTaskMemFree
    free.argtypes=[ctypes.c_void_p]
    free.restype=None
    find=shell.SHGetKnownFolderPath
    find.argtypes=[ctypes.c_void_p,w.DWORD,w.HANDLE,ctypes.POINTER(ctypes.c_void_p)]
    find.restype=ctypes.c_long
    guid=(ctypes.c_ubyte*16).from_buffer_copy(uuid.UUID(DOCUMENTS_ID).bytes_le)
    value=ctypes.c_void_p()
    hr=init(None,2)
    try:
        if hr not in (0,1,-2147417850):raise OSError("COM initialization failed")
        # DONT_VERIFY permits resolving a redirected folder not yet created.
        code=find(ctypes.byref(guid),0x4000,None,ctypes.byref(value))
        if code!=0 or not value.value:raise OSError("Windows Documents known folder not available")
        return Path(ctypes.wstring_at(value))
    finally:
        if value.value:free(value)
        if hr in (0,1):uninit()

def documents():
    if os.name=="nt":
        try:
            p=_known_documents()
            if p.is_absolute():return p
        except (AttributeError,OSError,ValueError):
            # Compatible registry fallback for redirected Documents.
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                    v,_=winreg.QueryValueEx(k,"Personal")
                p=Path(os.path.expandvars(v))
                if p.is_absolute():return p
            except (OSError,ValueError,TypeError,ImportError):pass
        # An unknown Windows folder is surfaced, rather than silently writing
        # research records among the AI's local memories.
        raise OSError("Cannot resolve Windows Documents folder")
    return Path.home()/"Documents"

def root():return documents()/"StardewLocalAgent"
def research_root():return root()/"ResearchLogs"
def diagnostics_root():return root()/"Diagnostics"

def main():
    import sys
    path=research_root()
    path.mkdir(parents=True,exist_ok=True)
    print(path)
    if "--open" in sys.argv:
        if os.name!="nt":raise SystemExit("OPEN_LOGS.bat is for Windows")
        os.startfile(str(path))
if __name__=="__main__":main()
