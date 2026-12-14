#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
find_lockers.py —— 找出持有指定文件句柄的进程（Windows Restart Manager API）
用途：诊断 "attempt to write a readonly database" 这类诡异只读问题。
用法：python find_lockers.py D:\\Yolo\\server\\community.db
"""
import ctypes
import os
import struct
import sys
from ctypes import wintypes

RmStartSession = ctypes.windll.Rstrtmgr.RmStartSession
RmRegisterResources = ctypes.windll.Rstrtmgr.RmRegisterResources
RmGetList = ctypes.windll.Rstrtmgr.RmGetList
RmEndSession = ctypes.windll.Rstrtmgr.RmEndSession

CCH_RM_MAX_APP_NAME = 255
CCH_RM_MAX_SVC_NAME = 63
ERROR_SUCCESS = 0


class RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", wintypes.DWORD),
                ("ProcessStartTime", wintypes.FILETIME)]


class RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [("ProcessStartTime", wintypes.FILETIME),
                ("ProcessId", wintypes.DWORD),
                ("strAppName", ctypes.c_wchar * (CCH_RM_MAX_APP_NAME + 1)),
                ("strServiceShortName", ctypes.c_wchar * (CCH_RM_MAX_SVC_NAME + 1)),
                ("ApplicationType", wintypes.DWORD),
                ("AppStatus", wintypes.UINT),
                ("TSSessionId", wintypes.DWORD),
                ("bRestartable", wintypes.BOOL)]


def find_lockers(path):
    path = os.path.abspath(path)
    if not os.path.exists(path):
        print("文件不存在:", path)
        return []
    session = ctypes.c_uint()
    key = ctypes.create_unicode_buffer(33)
    import uuid
    key.value = str(uuid.uuid4())[:32]
    res = RmStartSession(ctypes.byref(session), 0, key)
    if res != ERROR_SUCCESS:
        print("RmStartSession 失败:", res)
        return []
    try:
        files = (ctypes.c_wchar_p * 1)(path)
        RmRegisterResources(session, 1, files, 0, None, 0, None)
        needed = ctypes.c_uint(0)
        count = ctypes.c_uint(0)
        r = RmGetList(session, ctypes.byref(needed), None, ctypes.byref(count))
        if r != ERROR_SUCCESS or needed.value == 0:
            print("RmGetList(探测) 返回", r, "需要", needed.value)
            return []
        arr = (RM_PROCESS_INFO * needed.value)()
        count = ctypes.c_uint(needed.value)
        r = RmGetList(session, ctypes.byref(needed), arr, ctypes.byref(count))
        if r != ERROR_SUCCESS:
            print("RmGetList(取列表) 返回", r)
            return []
        out = []
        for i in range(count.value):
            info = arr[i]
            pid = info.ProcessId
            cmd = ""
            try:
                import subprocess
                cmd = subprocess.run(
                    ["wmic", "process", "where", "ProcessId=%d" % pid,
                     "get", "CommandLine", "/value"],
                    capture_output=True, text=True, timeout=8).stdout.strip()
            except Exception:
                pass
            out.append((pid, info.strAppName, info.strServiceShortName, cmd))
        return out
    finally:
        RmEndSession(session)


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else r"D:\Yolo\server\community.db"
    print("查询文件:", target)
    res = find_lockers(target)
    if not res:
        print("没有进程持有该文件的句柄。")
    else:
        print("持有句柄的进程 (%d):" % len(res))
        for pid, app, svc, cmd in res:
            print("  PID=%-6s App=%-28s Svc=%s" % (pid, app[:28], svc))
            if cmd:
                print("        cmd: %s" % cmd.replace("\r", "").replace("\n", " ")[:300])
