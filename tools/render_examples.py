#!/usr/bin/env python3
"""README 用の使用例画像を実 GPU (D3D11) で生成するスクリプト。

@XDoGLine_Su.anm2 から全 7 本のピクセルシェーダーを抽出し、fxc.exe /T ps_5_0 /WX
でコンパイルした .cso を D3D11 にロードして実行する。

- パス構成・定数・色分解は、luaJIT.dll で実際の Lua コードを obj スタブ付きで
  実行し、obj.copybuffer / obj.clearbuffer / obj.pixelshader の呼び出し列
  (シェーダー名・target・resources・constants) を記録してそのまま再生する。
- テクスチャは DXGI_FORMAT_R16G16B16A16_FLOAT (乗算済みアルファ)、サンプラーは
  線形補間 + CLAMP、ビューポートは明示設定する。
- 頂点シェーダーは SV_VertexID からフルスクリーン三角形を生成する。
"""

import ctypes
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = ROOT / "@XDoGLine_Su.anm2"
SAMPLE_PATH = ROOT / "build" / "sample_kyoto.jpg"
OUT_DIR = ROOT / "docs" / "images"
WORK_DIR = ROOT / "build" / "render"
LUA_DLL = Path(r"C:\AviUtl2\luaJIT.dll")
FXC_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\fxc.exe"),
    Path(r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.22621.0\x64\fxc.exe"),
]

XDOG_EXAMPLE = {
    "sigma": 1.2,
    "k_ratio": 1.6,
    "sharpness": 20.0,
    "epsilon": 0.55,
    "phi": 10.0,
    "thresh_mode": 0,
    "invert": False,
    "line_col": 0x1A1A1A,
    "bg_mode": 0,
    "bg_col": 0xF7F5F0,
    "blend": 0.0,
}
FDOG_EXAMPLE = {
    "sigma_e": 1.0,
    "k_ratio": 1.6,
    "sharpness": 20.0,
    "epsilon": 0.55,
    "phi": 10.0,
    "thresh_mode": 0,
    "invert": False,
    "sigma_c": 2.5,
    "sigma_m": 3.0,
    "step_size": 1.0,
    "line_col": 0x1A1A1A,
    "bg_mode": 0,
    "bg_col": 0xF7F5F0,
    "blend": 0.0,
}
FDOG_OVERLAY_EXAMPLE = {
    "sigma_e": 1.0,
    "k_ratio": 1.6,
    "sharpness": 18.0,
    "epsilon": 0.45,
    "phi": 12.0,
    "thresh_mode": 0,
    "invert": False,
    "sigma_c": 2.5,
    "sigma_m": 3.5,
    "step_size": 1.0,
    "line_col": 0x1A1A1A,
    "bg_mode": 2,
    "bg_col": 0xF7F5F0,
    "blend": 0.0,
}

SHADER_RE = re.compile(r"--\[\[pixelshader@([A-Za-z_][A-Za-z0-9_]*):(.*?)\]\]", re.S)
PARAM_RE = re.compile(r"^--(track|check|color|select)@([A-Za-z_][A-Za-z0-9_]*):(.*)$")

VS_HLSL = """\
// SV_VertexID から画面全体を覆う 1 三角形を生成する。
// uv は左上 (0,0) 〜 右下 (1,1)。
struct VSOut {
    float4 pos : SV_Position;
    float2 uv : TEXCOORD0;
};

VSOut vs_fullscreen(uint vid : SV_VertexID) {
    float2 uv = float2((vid == 1) ? 2.0 : 0.0, (vid == 2) ? 2.0 : 0.0);
    VSOut o;
    o.pos = float4(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0, 0.0, 1.0);
    o.uv = uv;
    return o;
}
"""


class RenderError(Exception):
    pass


def check(cond, msg):
    if not cond:
        raise RenderError(msg)
    print(f"  OK: {msg}")


def split_sections(text):
    sections = {}
    current = None
    buf = []
    for line in text.split("\r\n"):
        if line.startswith("@") and len(line) > 1:
            if current is not None:
                sections[current] = "\n".join(buf)
            current = line[1:].strip()
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        sections[current] = "\n".join(buf)
    return sections


def extract_shaders(section_text):
    return [(m.group(1), m.group(2)) for m in SHADER_RE.finditer(section_text)]


def parse_param_names(section_text):
    names = []
    for line in section_text.splitlines():
        m = PARAM_RE.match(line.strip())
        if m:
            names.append(m.group(2))
    return names


def find_fxc():
    for path in FXC_CANDIDATES:
        if path.is_file():
            return path
    raise RenderError(
        "fxc.exe が見つからない: " + ", ".join(str(p) for p in FXC_CANDIDATES)
    )


def compile_hlsl(fxc, name, entry, stage, hlsl):
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    src = WORK_DIR / f"{name}.hlsl"
    out = WORK_DIR / f"{name}.cso"
    src.write_text(hlsl, encoding="utf-8")
    if out.exists():
        out.unlink()
    cmd = [
        str(fxc),
        "/nologo",
        "/T",
        stage,
        "/E",
        entry,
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
        raise RenderError(
            f"{name}: fxc が失敗 (exit {proc.returncode}):\n{combined}"
        )
    if re.search(r"(?i)\b(warning|error)\b", combined):
        raise RenderError(
            f"{name}: fxc の出力に警告またはエラーがある:\n{combined}"
        )
    check(
        out.is_file() and out.stat().st_size > 0,
        f"{name}: fxc /T {stage} /E {entry} /WX コンパイル成功 ({out.stat().st_size} bytes)",
    )
    return out.read_bytes()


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
            raise RenderError("luaL_newstate に失敗")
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


def lua_literal(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    raise RenderError(f"Lua リテラルに変換できない値: {value!r}")


TRACE_STUB = """\
-- 呼び出し列を記録する obj API スタブ
obj = {}
obj.w = %d
obj.h = %d
obj.screen_w = %d
obj.screen_h = %d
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
__ops = {}
local function fmt(v)
    if type(v) ~= "number" then
        error("数値でない値が渡された: " .. tostring(v), 0)
    end
    return string.format("%%.17g", v)
end
function obj.copybuffer(dst, src)
    __ops[#__ops + 1] = "copy|" .. tostring(dst) .. "|" .. tostring(src)
end
function obj.clearbuffer(target, w, h)
    __ops[#__ops + 1] = "clear|" .. tostring(target) .. "|" .. tostring(w) .. "|" .. tostring(h)
end
function obj.pixelshader(name, target, resources, constants, blend, sampler)
    local res = {}
    if type(resources) == "table" then
        for i = 1, #resources do res[i] = tostring(resources[i]) end
    elseif resources ~= nil then
        res[1] = tostring(resources)
    end
    if type(constants) ~= "table" then
        error(tostring(name) .. ": constants がテーブルでない", 0)
    end
    local cs = {}
    for i = 1, #constants do cs[i] = fmt(constants[i]) end
    __ops[#__ops + 1] = "ps|" .. tostring(name) .. "|" .. tostring(target) .. "|"
        .. table.concat(res, ",") .. "|" .. table.concat(cs, ",") .. "|"
        .. tostring(blend) .. "|" .. tostring(sampler)
end
function obj.draw(...) error("obj.draw は使用禁止", 0) end
function obj.drawpoly(...) error("obj.drawpoly は使用禁止", 0) end
function obj.setoption(...) end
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


def lua_trace(lua, section_text, params, width, height):
    stub = TRACE_STUB % (width, height, width, height)
    param_lines = "\n".join(
        f"{name} = {lua_literal(value)}" for name, value in params.items()
    )
    code = (
        stub
        + "\n-- 使用例のパラメータ\n"
        + param_lines
        + "\n"
        + section_text
        + "\nreturn table.concat(__ops, '\\n')\n"
    )
    err, trace = lua.exec_chunk(code, 1)
    if err is not None:
        raise RenderError(f"Lua トレース実行に失敗: {err}")
    ops = []
    for line in trace.splitlines():
        parts = line.split("|")
        kind = parts[0]
        if kind == "copy":
            ops.append(("copy", parts[1], parts[2]))
        elif kind == "clear":
            ops.append(("clear", parts[1], int(parts[2]), int(parts[3])))
        elif kind == "ps":
            name, target, res_csv, const_csv, blend, sampler = parts[1:7]
            resources = [r for r in res_csv.split(",") if r] if res_csv else []
            constants = (
                [float(x) for x in const_csv.split(",")] if const_csv else []
            )
            ops.append(("ps", name, target, resources, constants, blend, sampler))
        else:
            raise RenderError(f"不明なトレース行: {line!r}")
    return ops


# ---- D3D11 ----

DXGI_FORMAT_R16G16B16A16_FLOAT = 10
D3D11_USAGE_DEFAULT = 0
D3D11_USAGE_DYNAMIC = 2
D3D11_USAGE_STAGING = 3
D3D11_BIND_SHADER_RESOURCE = 0x8
D3D11_BIND_RENDER_TARGET = 0x20
D3D11_BIND_CONSTANT_BUFFER = 0x4
D3D11_CPU_ACCESS_WRITE = 0x10000
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_FILTER_MIN_MAG_MIP_LINEAR = 0x15
D3D11_TEXTURE_ADDRESS_CLAMP = 3
D3D11_COMPARISON_NEVER = 1
D3D11_FILL_SOLID = 3
D3D11_CULL_NONE = 1
D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST = 4
D3D11_MAP_READ = 1
D3D11_MAP_WRITE_DISCARD = 4
D3D11_DRIVER_TYPE_HARDWARE = 1
D3D11_SDK_VERSION = 7
D3D_FEATURE_LEVEL_11_0 = 0xB000

# COM vtable インデックス (d3d11.h / dxgi.h の Vtbl 定義の順序)
DEV_CREATE_BUFFER = 3
DEV_CREATE_TEXTURE2D = 5
DEV_CREATE_SRV = 7
DEV_CREATE_RTV = 9
DEV_CREATE_VS = 12
DEV_CREATE_PS = 15
DEV_CREATE_RASTERIZER = 22
DEV_CREATE_SAMPLER = 23
DEV_GET_IMMEDIATE_CONTEXT = 40

CTX_VSSETCONSTANTBUFFERS = 7
CTX_PSSETSHADERRESOURCES = 8
CTX_PSSETSHADER = 9
CTX_PSSETSAMPLERS = 10
CTX_VSSETSHADER = 11
CTX_DRAW = 13
CTX_MAP = 14
CTX_UNMAP = 15
CTX_PSSETCONSTANTBUFFERS = 16
CTX_IASETPRIMITIVETOPOLOGY = 24
CTX_OMSETRENDERTARGETS = 33
CTX_RSSETSTATE = 43
CTX_RSSETVIEWPORTS = 44
CTX_COPYRESOURCE = 47
CTX_CLEARRENDERTARGETVIEW = 50
CTX_FLUSH = 111

IID_IDXGIDevice = (0x54EC77FA, 0x1377, 0x44E6, (0x8C, 0x32, 0x88, 0xFD, 0x5F, 0x44, 0xC8, 0x4C))


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class D3D11_SUBRESOURCE_DATA(ctypes.Structure):
    _fields_ = [
        ("pSysMem", ctypes.c_void_p),
        ("SysMemPitch", ctypes.c_uint),
        ("SysMemSlicePitch", ctypes.c_uint),
    ]


class D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("SampleCount", ctypes.c_uint),
        ("SampleQuality", ctypes.c_uint),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


class D3D11_SAMPLER_DESC(ctypes.Structure):
    _fields_ = [
        ("Filter", ctypes.c_uint),
        ("AddressU", ctypes.c_uint),
        ("AddressV", ctypes.c_uint),
        ("AddressW", ctypes.c_uint),
        ("MipLODBias", ctypes.c_float),
        ("MaxAnisotropy", ctypes.c_uint),
        ("ComparisonFunc", ctypes.c_uint),
        ("BorderColor", ctypes.c_float * 4),
        ("MinLOD", ctypes.c_float),
        ("MaxLOD", ctypes.c_float),
    ]


class D3D11_RASTERIZER_DESC(ctypes.Structure):
    _fields_ = [
        ("FillMode", ctypes.c_uint),
        ("CullMode", ctypes.c_uint),
        ("FrontCounterClockwise", ctypes.c_int),
        ("DepthBias", ctypes.c_int),
        ("DepthBiasClamp", ctypes.c_float),
        ("SlopeScaledDepthBias", ctypes.c_float),
        ("DepthClipEnable", ctypes.c_int),
        ("ScissorEnable", ctypes.c_int),
        ("MultisampleEnable", ctypes.c_int),
        ("AntialiasedLineEnable", ctypes.c_int),
    ]


class D3D11_BUFFER_DESC(ctypes.Structure):
    _fields_ = [
        ("ByteWidth", ctypes.c_uint),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
        ("StructureByteStride", ctypes.c_uint),
    ]


class D3D11_VIEWPORT(ctypes.Structure):
    _fields_ = [
        ("TopLeftX", ctypes.c_float),
        ("TopLeftY", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
        ("MinDepth", ctypes.c_float),
        ("MaxDepth", ctypes.c_float),
    ]


class D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", ctypes.c_uint),
        ("DepthPitch", ctypes.c_uint),
    ]


class DXGI_ADAPTER_DESC(ctypes.Structure):
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", ctypes.c_uint),
        ("DeviceId", ctypes.c_uint),
        ("SubSysId", ctypes.c_uint),
        ("Revision", ctypes.c_uint),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuidLow", ctypes.c_uint),
        ("AdapterLuidHigh", ctypes.c_long),
    ]


def com_call(ptr, index, restype, argtypes, *args):
    if not ptr:
        raise RenderError("NULL の COM ポインタを呼び出そうとした")
    vtbl = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.c_void_p))[0]
    addr = ctypes.cast(ctypes.c_void_p(vtbl), ctypes.POINTER(ctypes.c_void_p))[index]
    func = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(addr)
    return func(ptr, *args)


def com_release(ptr):
    if ptr:
        com_call(ptr, 2, ctypes.c_ulong, [])


class D3D11:
    def __init__(self):
        self.dll = ctypes.WinDLL("d3d11.dll")
        create = self.dll.D3D11CreateDevice
        create.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_uint),
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        create.restype = ctypes.c_long

        levels = (ctypes.c_uint * 1)(D3D_FEATURE_LEVEL_11_0)
        device = ctypes.c_void_p()
        context = ctypes.c_void_p()
        feature_level = ctypes.c_uint()
        hr = create(
            None,
            D3D11_DRIVER_TYPE_HARDWARE,
            None,
            0,
            levels,
            1,
            D3D11_SDK_VERSION,
            ctypes.byref(device),
            ctypes.byref(feature_level),
            ctypes.byref(context),
        )
        if hr < 0:
            raise RenderError(
                "D3D11CreateDevice (HARDWARE) 失敗: "
                f"HRESULT 0x{hr & 0xFFFFFFFF:08X}"
            )
        self.device = device.value
        self.context = context.value
        self.feature_level = feature_level.value
        self.adapter_name = self._query_adapter_name()
        self.textures = {}
        self.pixel_shaders = {}
        self.pixel_shader_sizes = {}
        self.vertex_shader = 0
        self.sampler = 0
        self.rasterizer = 0
        self.cb = 0
        self.cb_size = 256
        self.staging = {}
        self._create_fixed_state()

    def hr(self, result, what):
        if result < 0:
            raise RenderError(f"{what} 失敗: HRESULT 0x{result & 0xFFFFFFFF:08X}")

    def _query_adapter_name(self):
        try:
            dxgi_device = ctypes.c_void_p()
            guid = GUID(*IID_IDXGIDevice[:3], (ctypes.c_ubyte * 8)(*IID_IDXGIDevice[3]))
            result = com_call(
                self.device,
                0,
                ctypes.c_long,
                [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(guid),
                ctypes.byref(dxgi_device),
            )
            if result < 0:
                return "(取得失敗)"
            adapter = ctypes.c_void_p()
            result = com_call(
                dxgi_device.value,
                7,
                ctypes.c_long,
                [ctypes.POINTER(ctypes.c_void_p)],
                ctypes.byref(adapter),
            )
            if result < 0:
                com_release(dxgi_device.value)
                return "(取得失敗)"
            desc = DXGI_ADAPTER_DESC()
            result = com_call(
                adapter.value,
                8,
                ctypes.c_long,
                [ctypes.POINTER(DXGI_ADAPTER_DESC)],
                ctypes.byref(desc),
            )
            com_release(adapter.value)
            com_release(dxgi_device.value)
            if result < 0:
                return "(取得失敗)"
            return desc.Description
        except RenderError:
            return "(取得失敗)"

    def _create_fixed_state(self):
        sampler_desc = D3D11_SAMPLER_DESC()
        sampler_desc.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR
        sampler_desc.AddressU = D3D11_TEXTURE_ADDRESS_CLAMP
        sampler_desc.AddressV = D3D11_TEXTURE_ADDRESS_CLAMP
        sampler_desc.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP
        sampler_desc.MipLODBias = 0.0
        sampler_desc.MaxAnisotropy = 1
        sampler_desc.ComparisonFunc = D3D11_COMPARISON_NEVER
        sampler_desc.BorderColor = (ctypes.c_float * 4)(0.0, 0.0, 0.0, 0.0)
        sampler_desc.MinLOD = 0.0
        sampler_desc.MaxLOD = 3.4028234663852886e38
        sampler = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_SAMPLER,
            ctypes.c_long,
            [
                ctypes.POINTER(D3D11_SAMPLER_DESC),
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.byref(sampler_desc),
            ctypes.byref(sampler),
        )
        self.hr(result, "CreateSamplerState")
        self.sampler = sampler.value

        ras_desc = D3D11_RASTERIZER_DESC()
        ras_desc.FillMode = D3D11_FILL_SOLID
        ras_desc.CullMode = D3D11_CULL_NONE
        ras_desc.FrontCounterClockwise = 0
        ras_desc.DepthBias = 0
        ras_desc.DepthBiasClamp = 0.0
        ras_desc.SlopeScaledDepthBias = 0.0
        ras_desc.DepthClipEnable = 1
        ras_desc.ScissorEnable = 0
        ras_desc.MultisampleEnable = 0
        ras_desc.AntialiasedLineEnable = 0
        rasterizer = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_RASTERIZER,
            ctypes.c_long,
            [
                ctypes.POINTER(D3D11_RASTERIZER_DESC),
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.byref(ras_desc),
            ctypes.byref(rasterizer),
        )
        self.hr(result, "CreateRasterizerState")
        self.rasterizer = rasterizer.value

        buf_desc = D3D11_BUFFER_DESC()
        buf_desc.ByteWidth = self.cb_size
        buf_desc.Usage = D3D11_USAGE_DYNAMIC
        buf_desc.BindFlags = D3D11_BIND_CONSTANT_BUFFER
        buf_desc.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE
        buf_desc.MiscFlags = 0
        buf_desc.StructureByteStride = 0
        cb = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_BUFFER,
            ctypes.c_long,
            [
                ctypes.POINTER(D3D11_BUFFER_DESC),
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.byref(buf_desc),
            None,
            ctypes.byref(cb),
        )
        self.hr(result, "CreateBuffer")
        self.cb = cb.value

    def create_vertex_shader(self, bytecode):
        buf = (ctypes.c_ubyte * len(bytecode)).from_buffer_copy(bytecode)
        shader = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_VS,
            ctypes.c_long,
            [
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.cast(buf, ctypes.c_void_p),
            len(bytecode),
            None,
            ctypes.byref(shader),
        )
        self.hr(result, "CreateVertexShader")
        self.vertex_shader = shader.value

    def create_pixel_shader(self, name, bytecode):
        buf = (ctypes.c_ubyte * len(bytecode)).from_buffer_copy(bytecode)
        shader = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_PS,
            ctypes.c_long,
            [
                ctypes.c_void_p,
                ctypes.c_size_t,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.cast(buf, ctypes.c_void_p),
            len(bytecode),
            None,
            ctypes.byref(shader),
        )
        self.hr(result, f"CreatePixelShader({name})")
        self.pixel_shaders[name] = shader.value
        self.pixel_shader_sizes[name] = len(bytecode)

    def create_texture(self, name, width, height, initial_bytes=None):
        desc = D3D11_TEXTURE2D_DESC()
        desc.Width = width
        desc.Height = height
        desc.MipLevels = 1
        desc.ArraySize = 1
        desc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT
        desc.SampleCount = 1
        desc.SampleQuality = 0
        desc.Usage = D3D11_USAGE_DEFAULT
        desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET
        desc.CPUAccessFlags = 0
        desc.MiscFlags = 0

        init_ref = None
        keepalive = None
        if initial_bytes is not None:
            pitch = width * 8
            if len(initial_bytes) != pitch * height:
                raise RenderError(
                    f"{name}: 初期データサイズが不正 ({len(initial_bytes)} != {pitch * height})"
                )
            keepalive = (ctypes.c_ubyte * len(initial_bytes)).from_buffer_copy(
                initial_bytes
            )
            sub = D3D11_SUBRESOURCE_DATA()
            sub.pSysMem = ctypes.cast(keepalive, ctypes.c_void_p)
            sub.SysMemPitch = pitch
            sub.SysMemSlicePitch = 0
            init_ref = ctypes.byref(sub)

        tex = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_TEXTURE2D,
            ctypes.c_long,
            [
                ctypes.POINTER(D3D11_TEXTURE2D_DESC),
                ctypes.POINTER(D3D11_SUBRESOURCE_DATA),
                ctypes.POINTER(ctypes.c_void_p),
            ],
            ctypes.byref(desc),
            init_ref,
            ctypes.byref(tex),
        )
        self.hr(result, f"CreateTexture2D({name})")
        del keepalive

        srv = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_SRV,
            ctypes.c_long,
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
            tex.value,
            None,
            ctypes.byref(srv),
        )
        self.hr(result, f"CreateShaderResourceView({name})")

        rtv = ctypes.c_void_p()
        result = com_call(
            self.device,
            DEV_CREATE_RTV,
            ctypes.c_long,
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
            tex.value,
            None,
            ctypes.byref(rtv),
        )
        self.hr(result, f"CreateRenderTargetView({name})")

        self.release_texture(name)
        self.textures[name] = {
            "tex": tex.value,
            "srv": srv.value,
            "rtv": rtv.value,
            "w": width,
            "h": height,
        }

    def release_texture(self, name):
        entry = self.textures.pop(name, None)
        if entry is not None:
            com_release(entry["rtv"])
            com_release(entry["srv"])
            com_release(entry["tex"])

    def ensure_texture(self, name, width, height):
        entry = self.textures.get(name)
        if entry is None or entry["w"] != width or entry["h"] != height:
            self.create_texture(name, width, height)
        return self.textures[name]

    def set_constant_buffer(self, constants):
        if len(constants) * 4 > self.cb_size:
            raise RenderError(
                f"定数バッファが不足 ({len(constants) * 4} > {self.cb_size})"
            )
        data = struct.pack(f"<{len(constants)}f", *constants)
        mapped = D3D11_MAPPED_SUBRESOURCE()
        result = com_call(
            self.context,
            CTX_MAP,
            ctypes.c_long,
            [
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE),
            ],
            self.cb,
            0,
            D3D11_MAP_WRITE_DISCARD,
            0,
            ctypes.byref(mapped),
        )
        self.hr(result, "Map(constant buffer)")
        ctypes.memmove(mapped.pData, data, len(data))
        com_call(
            self.context,
            CTX_UNMAP,
            None,
            [ctypes.c_void_p, ctypes.c_uint],
            self.cb,
            0,
        )

    def unbind_slot(self, target_slot):
        null_rtv = (ctypes.c_void_p * 1)()
        com_call(
            self.context,
            CTX_OMSETRENDERTARGETS,
            None,
            [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p],
            0,
            null_rtv,
            None,
        )
        null_srv = (ctypes.c_void_p * max(1, target_slot))()
        com_call(
            self.context,
            CTX_PSSETSHADERRESOURCES,
            None,
            [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
            0,
            max(1, target_slot),
            null_srv,
        )

    def run_ops(self, ops, input_bytes, width, height):
        self.create_texture("object", width, height, input_bytes)
        self.unbind_slot(3)

        com_call(
            self.context,
            CTX_IASETPRIMITIVETOPOLOGY,
            None,
            [ctypes.c_uint],
            D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST,
        )
        com_call(
            self.context,
            CTX_RSSETSTATE,
            None,
            [ctypes.c_void_p],
            self.rasterizer,
        )
        com_call(
            self.context,
            CTX_VSSETSHADER,
            None,
            [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint],
            self.vertex_shader,
            None,
            0,
        )
        sampler_arr = (ctypes.c_void_p * 1)(self.sampler)
        com_call(
            self.context,
            CTX_PSSETSAMPLERS,
            None,
            [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
            0,
            1,
            sampler_arr,
        )

        for op in ops:
            kind = op[0]
            if kind == "clear":
                _, target, w, h = op
                entry = self.ensure_texture(target, w, h)
                floats = (ctypes.c_float * 4)(0.0, 0.0, 0.0, 0.0)
                com_call(
                    self.context,
                    CTX_CLEARRENDERTARGETVIEW,
                    None,
                    [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)],
                    entry["rtv"],
                    floats,
                )
            elif kind == "copy":
                _, dst, src = op
                src_entry = self.textures.get(src)
                if src_entry is None:
                    raise RenderError(f"copy 元のテクスチャ {src} が存在しない")
                self.ensure_texture(dst, src_entry["w"], src_entry["h"])
                com_call(
                    self.context,
                    CTX_COPYRESOURCE,
                    None,
                    [ctypes.c_void_p, ctypes.c_void_p],
                    self.textures[dst]["tex"],
                    src_entry["tex"],
                )
            elif kind == "ps":
                _, name, target, resources, constants, blend, sampler = op
                if name not in self.pixel_shaders:
                    raise RenderError(f"未コンパイルのシェーダー: {name}")
                if blend != "copy" or sampler != "clamp":
                    raise RenderError(
                        f"{name}: 想定外のブレンド/サンプラー ({blend}, {sampler})"
                    )
                if len(constants) < 4 or len(constants) % 4 != 0:
                    raise RenderError(
                        f"{name}: constants の要素数 {len(constants)} が 4 の倍数でない"
                    )
                src_entries = []
                for res in resources:
                    entry = self.textures.get(res)
                    if entry is None:
                        raise RenderError(
                            f"{name}: 入力テクスチャ {res} が存在しない"
                        )
                    src_entries.append(entry)
                target_entry = self.ensure_texture(target, width, height)

                self.unbind_slot(max(1, len(src_entries)))
                self.set_constant_buffer(constants)

                srvs = (ctypes.c_void_p * len(src_entries))(
                    *[e["srv"] for e in src_entries]
                )
                com_call(
                    self.context,
                    CTX_PSSETSHADERRESOURCES,
                    None,
                    [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                    0,
                    len(src_entries),
                    srvs,
                )
                cb_arr = (ctypes.c_void_p * 1)(self.cb)
                com_call(
                    self.context,
                    CTX_PSSETCONSTANTBUFFERS,
                    None,
                    [ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                    0,
                    1,
                    cb_arr,
                )
                com_call(
                    self.context,
                    CTX_PSSETSHADER,
                    None,
                    [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint],
                    self.pixel_shaders[name],
                    None,
                    0,
                )

                viewport = D3D11_VIEWPORT()
                viewport.TopLeftX = 0.0
                viewport.TopLeftY = 0.0
                viewport.Width = float(width)
                viewport.Height = float(height)
                viewport.MinDepth = 0.0
                viewport.MaxDepth = 1.0
                com_call(
                    self.context,
                    CTX_RSSETVIEWPORTS,
                    None,
                    [ctypes.c_uint, ctypes.POINTER(D3D11_VIEWPORT)],
                    1,
                    ctypes.byref(viewport),
                )

                rtvs = (ctypes.c_void_p * 1)(target_entry["rtv"])
                com_call(
                    self.context,
                    CTX_OMSETRENDERTARGETS,
                    None,
                    [
                        ctypes.c_uint,
                        ctypes.POINTER(ctypes.c_void_p),
                        ctypes.c_void_p,
                    ],
                    1,
                    rtvs,
                    None,
                )
                com_call(
                    self.context,
                    CTX_DRAW,
                    None,
                    [ctypes.c_uint, ctypes.c_uint],
                    3,
                    0,
                )
                self.unbind_slot(max(1, len(src_entries)))
            else:
                raise RenderError(f"不明な操作: {op}")

    def readback(self, name, width, height):
        entry = self.textures.get(name)
        if entry is None:
            raise RenderError(f"読み戻し対象 {name} が存在しない")
        key = (width, height)
        staging = self.staging.get(key)
        if staging is None:
            desc = D3D11_TEXTURE2D_DESC()
            desc.Width = width
            desc.Height = height
            desc.MipLevels = 1
            desc.ArraySize = 1
            desc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT
            desc.SampleCount = 1
            desc.SampleQuality = 0
            desc.Usage = D3D11_USAGE_STAGING
            desc.BindFlags = 0
            desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ
            desc.MiscFlags = 0
            tex = ctypes.c_void_p()
            result = com_call(
                self.device,
                DEV_CREATE_TEXTURE2D,
                ctypes.c_long,
                [
                    ctypes.POINTER(D3D11_TEXTURE2D_DESC),
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_void_p),
                ],
                ctypes.byref(desc),
                None,
                ctypes.byref(tex),
            )
            self.hr(result, "CreateTexture2D(staging)")
            staging = tex.value
            self.staging[key] = staging

        com_call(
            self.context,
            CTX_COPYRESOURCE,
            None,
            [ctypes.c_void_p, ctypes.c_void_p],
            staging,
            entry["tex"],
        )
        mapped = D3D11_MAPPED_SUBRESOURCE()
        result = com_call(
            self.context,
            CTX_MAP,
            ctypes.c_long,
            [
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.POINTER(D3D11_MAPPED_SUBRESOURCE),
            ],
            staging,
            0,
            D3D11_MAP_READ,
            0,
            ctypes.byref(mapped),
        )
        self.hr(result, "Map(staging)")
        try:
            row_bytes = width * 8
            out = bytearray(row_bytes * height)
            base = ctypes.addressof(ctypes.c_char.from_buffer(out))
            for y in range(height):
                ctypes.memmove(
                    base + y * row_bytes,
                    mapped.pData + y * mapped.RowPitch,
                    row_bytes,
                )
        finally:
            com_call(
                self.context,
                CTX_UNMAP,
                None,
                [ctypes.c_void_p, ctypes.c_uint],
                staging,
                0,
            )
        return np.frombuffer(bytes(out), dtype="<f2").reshape(height, width, 4)

    def flush(self):
        com_call(self.context, CTX_FLUSH, None, [])

    def close(self):
        for name in list(self.textures):
            self.release_texture(name)
        for staging in self.staging.values():
            com_release(staging)
        self.staging.clear()
        for shader in self.pixel_shaders.values():
            com_release(shader)
        self.pixel_shaders.clear()
        com_release(self.vertex_shader)
        com_release(self.sampler)
        com_release(self.rasterizer)
        com_release(self.cb)
        com_release(self.context)
        com_release(self.device)
        self.vertex_shader = self.sampler = self.rasterizer = self.cb = 0
        self.context = self.device = 0


def prepare_input():
    img = Image.open(SAMPLE_PATH).convert("RGB")
    width, height = img.size
    rgb = np.asarray(img, dtype=np.float32) / 255.0
    rgba = np.empty((height, width, 4), dtype=np.float16)
    rgba[..., :3] = rgb.astype(np.float16)
    rgba[..., 3] = 1.0
    return width, height, rgba.astype("<f2", copy=False).tobytes()


def premultiplied_to_rgb8(arr):
    rgba = arr.astype(np.float32)
    rgb = rgba[..., :3]
    alpha = rgba[..., 3:4]
    valid = alpha > 1e-4
    straight = np.where(valid, rgb / np.where(valid, alpha, 1.0), 0.0)
    return np.clip(np.rint(straight * 255.0), 0, 255).astype(np.uint8)


def luminance_stats(rgb8):
    rgb = rgb8.astype(np.float32) / 255.0
    lum = 0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]
    return (
        float(lum.min()),
        float(lum.max()),
        float(lum.mean()),
        float(lum.std()),
    )


def save_png(rgb8, path):
    Image.fromarray(rgb8, "RGB").save(path)


def main():
    print(f"[1] スクリプト読み込み: {SCRIPT_PATH}")
    text = SCRIPT_PATH.read_bytes().decode("utf-8")
    sections = split_sections(text)
    check(set(sections) == {"XDoG", "FDoG"}, "セクション XDoG / FDoG を確認")

    shader_bodies = {}
    for sec in ("XDoG", "FDoG"):
        items = extract_shaders(sections[sec])
        check(
            len(items) > 0,
            f"@{sec}: シェーダー {len(items)} 本を抽出 ({', '.join(n for n, _ in items)})",
        )
        for name, body in items:
            if name in shader_bodies:
                raise RenderError(f"シェーダー名 {name} が重複")
            shader_bodies[name] = body

    lua_dll = LUA_DLL
    if not lua_dll.is_file():
        raise RenderError(f"luaJIT.dll が見つからない: {lua_dll}")

    print("[2] fxc コンパイル")
    fxc = find_fxc()
    print(f"  fxc: {fxc}")
    shader_cso = {}
    for name, body in shader_bodies.items():
        shader_cso[name] = compile_hlsl(fxc, name, name, "ps_5_0", body)
    vs_cso = compile_hlsl(fxc, "vs_fullscreen", "vs_fullscreen", "vs_5_0", VS_HLSL)

    width, height, input_bytes = prepare_input()
    print(f"  入力画像: {SAMPLE_PATH.name} {width}x{height}")

    print("[3] Lua 呼び出し列の記録")
    traces = {}
    lua = LuaRuntime(lua_dll)
    try:
        for tag, sec, params in (
            ("xdog", "XDoG", XDOG_EXAMPLE),
            ("fdog", "FDoG", FDOG_EXAMPLE),
            ("fdog_overlay", "FDoG", FDOG_OVERLAY_EXAMPLE),
        ):
            section_text = sections[sec]
            names = parse_param_names(section_text)
            missing = sorted(set(names) - set(params))
            extra = sorted(set(params) - set(names))
            check(
                not missing and not extra,
                f"@{sec} ({tag}): パラメータ {len(params)} 個が UI 定義と一致"
                + (f" (不足={missing}, 余剰={extra})" if missing or extra else ""),
            )
            ops = lua_trace(lua, section_text, params, width, height)
            ps_names = [op[1] for op in ops if op[0] == "ps"]
            check(
                all(n in shader_cso for n in ps_names),
                f"@{sec} ({tag}): 呼び出し列 {len(ops)} 件 / シェーダー {ps_names}",
            )
            traces[tag] = ops
    finally:
        lua.close()

    print("[4] D3D11 実行")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    original_out = OUT_DIR / "example_original.jpg"
    shutil.copyfile(SAMPLE_PATH, original_out)
    outputs = [
        ("example_xdog.png", "xdog"),
        ("example_fdog.png", "fdog"),
        ("example_fdog_overlay.png", "fdog_overlay"),
    ]

    d3d = D3D11()
    try:
        print(
            f"  GPU: {d3d.adapter_name} / feature level 0x{d3d.feature_level:04X}"
        )
        check(
            d3d.feature_level >= D3D_FEATURE_LEVEL_11_0,
            "D3D11 ハードウェアデバイス作成成功 (feature level 11_0 以上)",
        )
        d3d.create_vertex_shader(vs_cso)
        for name, cso in shader_cso.items():
            d3d.create_pixel_shader(name, cso)
        print(
            "  シェーダーをロード: "
            + ", ".join(f"{n}({d3d.pixel_shader_sizes[n]} bytes)" for n in shader_cso)
        )

        results = []
        for filename, tag in outputs:
            ops = traces[tag]
            print(f"[5] 実行: {tag}")
            for op in ops:
                if op[0] == "copy":
                    print(f"  copy  {op[1]} <- {op[2]}")
                elif op[0] == "clear":
                    print(f"  clear {op[1]} ({op[2]}x{op[3]})")
                else:
                    _, name, target, resources, constants, _, _ = op
                    print(
                        f"  {name} -> {target} resources={resources} "
                        f"constants({len(constants)})=[{', '.join(f'{c:g}' for c in constants)}]"
                    )
            d3d.run_ops(ops, input_bytes, width, height)
            d3d.flush()
            arr = d3d.readback("object", width, height)
            rgb8 = premultiplied_to_rgb8(arr)
            path = OUT_DIR / filename
            save_png(rgb8, path)
            results.append((filename, rgb8))
    finally:
        d3d.close()

    print("[6] 生成結果")
    items = [("example_original.jpg", None)] + results
    for filename, rgb8 in items:
        path = OUT_DIR / filename
        size = path.stat().st_size
        with Image.open(path) as im:
            w, h = im.size
            mode = im.mode
            if rgb8 is None:
                rgb8 = np.asarray(im.convert("RGB"), dtype=np.uint8)
        lo, hi, mean, std = luminance_stats(rgb8)
        print(
            f"  {filename}: {w}x{h} {mode} {size} bytes / "
            f"輝度 min={lo:.4f} max={hi:.4f} mean={mean:.4f} std={std:.4f}"
        )
        if filename != "example_original.jpg":
            if std < 0.03 or mean < 0.01 or mean > 0.99:
                raise RenderError(
                    f"{filename}: 画像が単色に近い "
                    f"(mean={mean}, std={std})"
                )

    print("")
    print("PASS: 使用例画像を生成しました")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RenderError as exc:
        print("")
        print(f"FAIL: {exc}")
        sys.exit(1)
