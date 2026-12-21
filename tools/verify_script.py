#!/usr/bin/env python3
"""@XDoGLine_Su.anm2 の静的検証スクリプト。

以下を自動検証する:
  1. スクリプトのエンコーディング (UTF-8 BOM なし・CRLF) とセクション構成
  2. luaJIT.dll による @XDoG / @FDoG 各セクションの Lua 構文チェック
  3. obj API スタブを前置した Lua 実行チェック (lua_pcall)
     - 各 obj.pixelshader 呼び出しの定数配列が 4 の倍数で、
       HLSL cbuffer の float 宣言数と一致すること
     - 存在するシェーダー名のみを呼んでいること
  4. すべての --[[pixelshader@名前: ...]] を fxc.exe /T ps_5_0 /E 名前 /WX で
     コンパイルし、警告 0・エラー 0 であること
"""

import ctypes
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "@XDoGLine_Su.anm2"
LUA_DLL = Path(r"C:\AviUtl2\luaJIT.dll")
FXC_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\fxc.exe"),
    Path(r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.22621.0\x64\fxc.exe"),
]
FXC_BUILD_DIR = ROOT / "build" / "fxc"

EXPECTED_SECTIONS = ["XDoG", "FDoG"]
EXPECTED_SHADERS = {
    "XDoG": ["ps_xdog_blur_h_Su", "ps_xdog_final_Su"],
    "FDoG": [
        "ps_fdog_st_Su",
        "ps_fdog_st_blur_h_Su",
        "ps_fdog_st_blur_v_Su",
        "ps_fdog_dog_Su",
        "ps_fdog_lic_Su",
    ],
}
EXPECTED_CALLS = {
    "XDoG": ["ps_xdog_blur_h_Su", "ps_xdog_final_Su"],
    "FDoG": [
        "ps_fdog_st_Su",
        "ps_fdog_st_blur_h_Su",
        "ps_fdog_st_blur_v_Su",
        "ps_fdog_dog_Su",
        "ps_fdog_lic_Su",
    ],
}
EXPECTED_CACHES = {
    "XDoG": ["cache:XDoG_Su_src", "cache:XDoG_Su_blur"],
    "FDoG": [
        "cache:FDoG_Su_src",
        "cache:FDoG_Su_st0",
        "cache:FDoG_Su_st1",
        "cache:FDoG_Su_etf",
        "cache:FDoG_Su_dog",
    ],
}
EXPECTED_FAST_OPTIONS = {
    "XDoG": {"fast_linear": "false", "cutoff_sigma": 3.0},
    "FDoG": {"fast_linear": "false", "half_st": "false", "cutoff_sigma": 3.0},
}

FLOAT_TYPES = {"float": 1, "float2": 2, "float3": 3, "float4": 4}
SHADER_RE = re.compile(r"--\[\[pixelshader@([A-Za-z_][A-Za-z0-9_]*):(.*?)\]\]", re.S)
CBUFFER_RE = re.compile(
    r"cbuffer\s+\w+\s*:\s*register\s*\(\s*b0\s*\)\s*\{(.*?)\}\s*;", re.S
)


class VerifyError(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise VerifyError(msg)
    print(f"  OK: {msg}")


def load_script():
    raw = SCRIPT_PATH.read_bytes()
    check(not raw.startswith(b"\xef\xbb\xbf"), "anm2 は UTF-8 BOM なし")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise VerifyError(f"anm2 が UTF-8 として読めない: {exc}")
    check("\r\n" in text, "anm2 に CRLF 改行がある")
    check(re.search(r"(?<!\r)\n", text) is None, "anm2 に LF 単独の改行がない")
    return text


def split_sections(text):
    sections = {}
    order = []
    current = None
    buf = []
    for line in text.split("\r\n"):
        if line.startswith("@") and len(line) > 1:
            name = line[1:].strip()
            if current is not None:
                sections[current] = "\n".join(buf)
            current = name
            order.append(name)
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf)
    return order, sections


def extract_shaders(section_text):
    return [(m.group(1), m.group(2)) for m in SHADER_RE.finditer(section_text)]


def count_cbuffer_floats(name, hlsl):
    stripped = re.sub(r"/\*.*?\*/", "", hlsl, flags=re.S)
    stripped = re.sub(r"//[^\r\n]*", "", stripped)
    m = CBUFFER_RE.search(stripped)
    if not m:
        raise VerifyError(f"{name}: cbuffer ... register(b0) が見つからない")
    total = 0
    decls = [d.strip() for d in m.group(1).split(";") if d.strip()]
    if not decls:
        raise VerifyError(f"{name}: cbuffer が空")
    for decl in decls:
        dm = re.match(r"^(float[234]?)\s+([A-Za-z_]\w*)$", decl)
        if not dm:
            raise VerifyError(f"{name}: cbuffer に未対応の宣言がある: {decl!r}")
        total += FLOAT_TYPES[dm.group(1)]
    if total % 4 != 0:
        raise VerifyError(f"{name}: cbuffer の float 数 {total} が 4 の倍数でない")
    return total


def find_fxc():
    for path in FXC_CANDIDATES:
        if path.is_file():
            return path
    raise VerifyError(
        "fxc.exe が見つからない: " + ", ".join(str(p) for p in FXC_CANDIDATES)
    )


def compile_shader(fxc, name, hlsl):
    FXC_BUILD_DIR.mkdir(parents=True, exist_ok=True)
    src = FXC_BUILD_DIR / f"{name}.hlsl"
    out = FXC_BUILD_DIR / f"{name}.cso"
    src.write_text(hlsl, encoding="utf-8")
    if out.exists():
        out.unlink()
    cmd = [
        str(fxc),
        "/nologo",
        "/T",
        "ps_5_0",
        "/E",
        name,
        "/WX",
        "/Fo",
        str(out),
        str(src),
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        raise VerifyError(
            f"{name}: fxc が失敗 (exit {proc.returncode}):\n{combined}"
        )
    if re.search(r"(?i)\b(warning|error)\b", combined):
        raise VerifyError(
            f"{name}: fxc の出力に警告またはエラーがある:\n{combined}"
        )
    check(
        out.is_file() and out.stat().st_size > 0,
        f"{name}: fxc /T ps_5_0 /E {name} /WX コンパイル成功 (警告 0・エラー 0)",
    )


class LuaRuntime:
    def __init__(self, dll_path):
        self.lib = ctypes.CDLL(str(dll_path))
        self.lib.luaL_newstate.argtypes = []
        self.lib.luaL_newstate.restype = ctypes.c_void_p
        self.lib.luaL_openlibs.argtypes = [ctypes.c_void_p]
        self.lib.luaL_openlibs.restype = None
        self.lib.luaL_loadstring.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        self.lib.luaL_loadstring.restype = ctypes.c_int
        self.lib.lua_pcall.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        self.lib.lua_pcall.restype = ctypes.c_int
        self.lib.lua_tolstring.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        self.lib.lua_tolstring.restype = ctypes.c_void_p
        self.lib.lua_settop.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.lib.lua_settop.restype = None
        self.lib.lua_close.argtypes = [ctypes.c_void_p]
        self.lib.lua_close.restype = None
        self.L = self.lib.luaL_newstate()
        if not self.L:
            raise VerifyError("luaL_newstate に失敗")
        self.lib.luaL_openlibs(self.L)

    def close(self):
        if self.L:
            self.lib.lua_close(self.L)
            self.L = None

    def _top_string(self):
        size = ctypes.c_size_t(0)
        ptr = self.lib.lua_tolstring(self.L, -1, ctypes.byref(size))
        if not ptr:
            return "(string でない値)"
        return ctypes.string_at(ptr, size.value).decode("utf-8", "replace")

    def load_only(self, code):
        self.lib.lua_settop(self.L, 0)
        rc = self.lib.luaL_loadstring(self.L, code.encode("utf-8"))
        if rc != 0:
            msg = self._top_string()
            self.lib.lua_settop(self.L, 0)
            return msg
        self.lib.lua_settop(self.L, 0)
        return None

    def exec_chunk(self, code, nresults=0):
        self.lib.lua_settop(self.L, 0)
        rc = self.lib.luaL_loadstring(self.L, code.encode("utf-8"))
        if rc != 0:
            msg = self._top_string()
            self.lib.lua_settop(self.L, 0)
            return f"luaL_loadstring 失敗: {msg}", None
        rc = self.lib.lua_pcall(self.L, 0, nresults, 0)
        if rc != 0:
            msg = self._top_string()
            self.lib.lua_settop(self.L, 0)
            return f"lua_pcall 失敗: {msg}", None
        result = self._top_string() if nresults > 0 else None
        self.lib.lua_settop(self.L, 0)
        return None, result


def parse_param_defaults(section_text):
    params = {}
    for line in section_text.splitlines():
        s = line.strip()
        m = re.match(
            r"^--(track|check|color|select)@([A-Za-z_][A-Za-z0-9_]*):(.*)$", s
        )
        if not m:
            continue
        kind, name, rest = m.groups()
        if kind == "track":
            parts = [p.strip() for p in rest.split(",")]
            if len(parts) < 5 or not re.match(
                r"^-?\d+(?:\.\d+)?$", parts[3]
            ):
                raise VerifyError(f"track パラメータの形式が不正: {line}")
            params[name] = parts[3]
        elif kind == "check":
            parts = [p.strip() for p in rest.split(",", 1)]
            if len(parts) < 2 or parts[1].lower() not in ("true", "false"):
                raise VerifyError(f"check パラメータの形式が不正: {line}")
            params[name] = parts[1].lower()
        elif kind == "color":
            parts = [p.strip() for p in rest.rsplit(",", 1)]
            if len(parts) < 2 or not re.match(r"^0[xX][0-9A-Fa-f]+$", parts[1]):
                raise VerifyError(f"color パラメータの形式が不正: {line}")
            params[name] = parts[1]
        elif kind == "select":
            first = rest.split(",", 1)[0].strip()
            if "=" not in first:
                raise VerifyError(f"select パラメータの形式が不正: {line}")
            default = first.rsplit("=", 1)[1].strip()
            if not re.match(r"^-?\d+(?:\.\d+)?$", default):
                raise VerifyError(f"select の既定値が数値でない: {line}")
            params[name] = default
    return params


def build_stub(shader_floats):
    shader_table = ", ".join(
        f'["{name}"] = {count}' for name, count in shader_floats.items()
    )
    return f"""-- 検証用 obj API スタブ
obj = {{}}
obj.w = 1920
obj.h = 1080
obj.screen_w = 1920
obj.screen_h = 1080
obj.time = 0.0
obj.totaltime = 1.0
obj.frame = 0
obj.totalframe = 30
obj.framerate = 30.0
obj.alpha = 1.0
obj.layer = 1
obj.index = 0
obj.num = 1
obj.id = 1
obj.effect_id = 1
obj.ox, obj.oy, obj.oz = 0.0, 0.0, 0.0
obj.cx, obj.cy, obj.cz = 0.0, 0.0, 0.0
obj.rx, obj.ry, obj.rz = 0.0, 0.0, 0.0
obj.sx, obj.sy, obj.sz = 1.0, 1.0, 1.0
obj.zoom = 1.0
obj.aspect = 0.0
__shader_floats = {{ {shader_table} }}
__ps_log = {{}}
function obj.pixelshader(name, target, resources, constants, blend, sampler)
    local expected = __shader_floats[name]
    if expected == nil then
        error("存在しないシェーダー名を呼び出した: " .. tostring(name), 0)
    end
    if type(constants) ~= "table" then
        error(tostring(name) .. ": constants がテーブルでない", 0)
    end
    local n = #constants
    for i = 1, n do
        if type(constants[i]) ~= "number" then
            error(tostring(name) .. ": constants[" .. i .. "] が数値でない", 0)
        end
    end
    if n % 4 ~= 0 then
        error(tostring(name) .. ": constants の要素数 " .. n .. " が 4 の倍数でない", 0)
    end
    if n ~= expected then
        error(tostring(name) .. ": constants の要素数 " .. n .. " が cbuffer の float 数 " .. expected .. " と一致しない", 0)
    end
    if type(resources) == "table" then
        for i = 1, #resources do
            if type(resources[i]) ~= "string" then
                error(tostring(name) .. ": resources[" .. i .. "] が文字列でない", 0)
            end
        end
    elseif resources ~= nil and type(resources) ~= "string" then
        error(tostring(name) .. ": resources の型が不正", 0)
    end
    if type(target) ~= "string" then
        error(tostring(name) .. ": target が文字列でない", 0)
    end
    __ps_log[#__ps_log + 1] = {{ name = name, target = target, n = n }}
end
function obj.computeshader(...) error("検証対象外の obj.computeshader が使われている", 0) end
function obj.draw(...) error("obj.draw は使用禁止", 0) end
function obj.drawpoly(...) error("obj.drawpoly は使用禁止", 0) end
function obj.setoption(...) end
function obj.copybuffer(...) end
function obj.clearbuffer(...) end
function obj.effect(...) end
function obj.load(...) end
function obj.setfont(...) end
function obj.getvalue(...) return 0 end
function obj.getpoint(...) return 0 end
function obj.getinfo(...) return 0 end
function obj.getpixeldata(...) return nil, 0, 0 end
function obj.putpixeldata(...) end
function obj.rand(a, b) if a and b then return a end return 0 end
function obj.rand1() return 0.25 end
function obj.module(...) return nil end
function obj.multiobject(n, f) if f then f() end end
"""


def build_call_check(expected_calls):
    names = ", ".join(f'"{n}"' for n in expected_calls)
    return f"""
local expected_calls = {{ {names} }}
if #__ps_log ~= #expected_calls then
    error("pixelshader 呼び出し回数が " .. #__ps_log .. "（期待 " .. #expected_calls .. "）", 0)
end
for i = 1, #expected_calls do
    if __ps_log[i].name ~= expected_calls[i] then
        error("pixelshader 呼び出し " .. i .. " が " .. tostring(__ps_log[i].name) .. "（期待 " .. expected_calls[i] .. "）", 0)
    end
end
local out = {{}}
for i = 1, #__ps_log do
    out[#out + 1] = __ps_log[i].name .. " -> " .. __ps_log[i].target .. " (" .. __ps_log[i].n .. " floats)"
end
return table.concat(out, " / ")
"""


def main():
    print(f"[1] スクリプト読み込み: {SCRIPT_PATH}")
    text = load_script()

    print("[2] セクション分割とシェーダー抽出")
    order, sections = split_sections(text)
    check(order == EXPECTED_SECTIONS, f"セクションが {EXPECTED_SECTIONS} の順で存在")

    shader_floats = {}
    shader_bodies = {}
    section_shader_names = {}
    for sec in order:
        items = extract_shaders(sections[sec])
        names = [n for n, _ in items]
        section_shader_names[sec] = names
        check(
            sorted(names) == sorted(EXPECTED_SHADERS[sec]),
            f"@{sec}: シェーダーが {EXPECTED_SHADERS[sec]} と一致",
        )
        for name, body in items:
            check(name not in shader_floats, f"シェーダー名 {name} が重複しない")
            if not re.search(
                r"\bfloat4\s+" + re.escape(name) + r"\s*\(", body
            ):
                raise VerifyError(f"{name}: エントリ関数 float4 {name}(...) がない")
            if "Texture2D" not in body or "SamplerState smp : register(s0)" not in body:
                raise VerifyError(f"{name}: Texture2D / SamplerState smp の宣言がない")
            count = count_cbuffer_floats(name, body)
            shader_floats[name] = count
            shader_bodies[name] = body
            print(f"  OK: {name}: cbuffer float 数 = {count} (4 の倍数)")

        for cache in EXPECTED_CACHES[sec]:
            check(
                f'"{cache}"' in sections[sec],
                f"@{sec}: キャッシュ名 {cache} が使われている",
            )
        check(
            "obj.draw(" not in sections[sec] and "obj.draw (" not in sections[sec],
            f"@{sec}: obj.draw() を使っていない",
        )

    lua_dll = LUA_DLL
    if not lua_dll.is_file():
        raise VerifyError(f"luaJIT.dll が見つからない: {lua_dll}")
    print(f"[3] Lua 構文・実行チェック: {lua_dll}")
    lua = LuaRuntime(lua_dll)
    try:
        for sec in order:
            section_text = sections[sec]

            err = lua.load_only(section_text)
            check(err is None, f"@{sec}: luaL_loadstring による構文チェック成功"
                  + ("" if err is None else f" ({err})"))

            params = parse_param_defaults(section_text)
            for name, expected in EXPECTED_FAST_OPTIONS[sec].items():
                if name not in params:
                    raise VerifyError(f"@{sec}: 高速化オプション {name} がない")
                actual = params[name]
                if isinstance(expected, str):
                    ok = actual == expected
                else:
                    ok = float(actual) == expected
                check(ok, f"@{sec}: 高速化オプション {name} の既定値が {expected} (実際 {actual})")
            param_lines = "\n".join(
                f"{name} = {literal}" for name, literal in params.items()
            )
            code = (
                build_stub(shader_floats)
                + "\n-- UI パラメータ既定値\n"
                + param_lines
                + "\n"
                + section_text
                + "\n"
            )
            err, _ = lua.exec_chunk(code, 0)
            check(
                err is None,
                f"@{sec}: obj スタブ付き Lua 実行（pixelshader の名前・定数数検証込み）成功"
                + ("" if err is None else f" ({err})"),
            )

            err, log = lua.exec_chunk(build_call_check(EXPECTED_CALLS[sec]), 1)
            if err is not None:
                raise VerifyError(f"@{sec}: 呼び出し検証に失敗: {err}")
            print(f"  OK: @{sec}: pixelshader 呼び出し → {log}")
    finally:
        lua.close()

    print("[4] fxc コンパイル")
    fxc = find_fxc()
    print(f"  fxc: {fxc}")
    for sec in order:
        for name in EXPECTED_SHADERS[sec]:
            compile_shader(fxc, name, shader_bodies[name])

    print("")
    print("PASS: すべての検証に成功しました")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except VerifyError as exc:
        print("")
        print(f"FAIL: {exc}")
        sys.exit(1)
