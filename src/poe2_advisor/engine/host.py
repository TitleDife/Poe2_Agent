"""Engine worker: runs bridge.lua inside PoB2's own lua51.dll (LuaJIT) via ctypes.

Usage: python -m poe2_advisor.engine.host <runtime_dir>

Protocol channel: the real stdout carries only bridge JSON lines. Before Lua is
loaded, file descriptor 1 is pointed at stderr, so every PoB2 console print
(Lua print / ConPrintf / C printf) lands on stderr. bridge.lua writes replies
through host_write(), implemented here on a private duplicate of the original
stdout, and reads requests from stdin with io.stdin:read("*l").

A Python callback that pushes values back to Lua (a host_readline) crashed
LuaJIT with an access violation once PoB2 was loaded, so reading stays in Lua.
"""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

BRIDGE = Path(__file__).with_name("bridge.lua")
LUA_GLOBALSINDEX = -10002
lua_CFunction = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


def _load_lua(runtime_dir: Path) -> ctypes.CDLL:
    lua = ctypes.CDLL(str(runtime_dir / "lua51.dll"))
    lua.luaL_newstate.restype = ctypes.c_void_p
    lua.luaL_openlibs.argtypes = [ctypes.c_void_p]
    lua.luaL_loadfile.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    lua.lua_pcall.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int]
    lua.lua_tolstring.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_size_t)]
    lua.lua_tolstring.restype = ctypes.c_void_p
    lua.lua_pushcclosure.argtypes = [ctypes.c_void_p, lua_CFunction, ctypes.c_int]
    lua.lua_setfield.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p]
    return lua


def _to_bytes(lua: ctypes.CDLL, L: int, index: int) -> bytes | None:
    size = ctypes.c_size_t()
    ptr = lua.lua_tolstring(L, index, ctypes.byref(size))
    return None if not ptr else ctypes.string_at(ptr, size.value)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m poe2_advisor.engine.host <runtime_dir>", file=sys.stderr)
        return 2
    runtime_dir = Path(argv[1]).resolve()
    # Keep the protocol channel private, then send fd 1 (and Python's stdout) to stderr.
    # Must happen before lua51.dll loads so its C runtime inherits the redirect.
    out_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    os.chdir(runtime_dir)
    os.add_dll_directory(str(runtime_dir))
    lua = _load_lua(runtime_dir)

    def host_write(L: int) -> int:
        data = _to_bytes(lua, L, 1) or b""
        os.write(out_fd, data + b"\n")
        return 0

    callback = lua_CFunction(host_write)  # keep a reference while Lua runs
    L = lua.luaL_newstate()
    lua.luaL_openlibs(L)
    lua.lua_pushcclosure(L, callback, 0)
    lua.lua_setfield(L, LUA_GLOBALSINDEX, b"host_write")

    rc = lua.luaL_loadfile(L, str(BRIDGE).encode("mbcs" if os.name == "nt" else "utf-8"))
    if rc == 0:
        rc = lua.lua_pcall(L, 0, 0, 0)
    if rc != 0:
        message = (_to_bytes(lua, L, -1) or b"?").decode("utf-8", errors="replace")
        print(f"LUA ERROR: {message}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
